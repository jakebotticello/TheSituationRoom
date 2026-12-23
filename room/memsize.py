"""Where the daemon's RAM goes (G98). On demand only (status mem=true), read-only, aggregates only: counts and byte totals,
never an event body, id or meta value. It never starts tracemalloc; it reports whether something else did.

Sizes are `sys.getsizeof` summed over everything an object reaches, each object once (a string shared by two events is
counted once, under whichever is walked first). Two views of the same hot events, so a cap decision is not skewed by MAIL
absorbing another kind's bytes: BY_KEY attributes to the first index key that reaches an event (keys walked largest first),
BY_KIND sums those same per-event sizes by the event's own meta.event (else its kind). The grouping is the event's own, but
the event credited with a string that events share is the one the BY_KEY walk reaches first (largest key first), so BY_KIND's
bytes depend on the index that far; an event under no key is walked last, on its own. Every printed event or key
name comes from KNOWN_EVENTS or a fixed word; anything else is summed as `other` (no metadata value reaches the answer). The live events table's own shell is counted as
`structures.events_table_shell`; the compact copy `dict(store.events)` made for the walk is scratch and is not. Whatever is not counted here
is `unattributed`: this process's private bytes minus the counted parts. It is not proven non-hot, and the gc census beside it
(containers only; str and bytes are not gc-tracked) is the only break-out of it.
"""
import gc
import os
import re
import sys
import tempfile
import threading
import tracemalloc
import types

from .relay import RelayRow
from .store import Store

TOP = 25
EVICTABLE = "evictable"          # the guard word for an event `Store.evict_guard` lets go: none failed
# The only event names the output may print (the room's own lifecycle vocabulary); any other meta.event or event key is
# summed under OTHER, so no metadata value from a row can reach the answer. A new event name shows as `other` until added.
KNOWN_EVENTS = frozenset("""
abort_replay anchor_due anchor_missed anchor_served approval approval_dismissed approval_interrupted approval_over_cap
approval_overrule approval_overrule_consumed approval_overrule_expired approval_pending awaiting_proof batch batch_acked
batch_bound batch_claim batch_receipt batch_sent batch_settled board boot boot_ack_refused boot_resume_failed
boot_vendor_error booted cap_flap cap_unknown capped carry_over carry_over_consumed carry_over_late carry_read change
change_landed changelog_baseline changelog_rendered claude_turn close cmds codex_ledger_closed codex_orphan_stop_failed
codex_orphan_stopped codex_thread_archive config_applied death_told declined delivered desk_lease detached directive
directive_jake exited fable fable_due failed final_response frame_action guest_added guest_claimed guest_invited
guest_revoked guest_wake guest_wake_capped guest_wake_failed guest_wake_gave_up guest_wake_set guest_wake_stalled guest_wake_unarmed
handoff_exchange_incomplete
handoff_exchange_prompt handoff_failed handoff_lease_closed handoff_lease_granted handoff_manifest handoff_reconcile_open
handoff_recovery handoff_refused handoff_reviewed handoff_reviewed_late handoff_reviewing handoff_unreconciled ignition
ignition_enter_retry ignition_not_submitted inbox_confirmed inbox_response inject inject_done interrupted item key
launch lease_denied letter_not_queued lifecycle list list_done list_mark mediated memory migration_aborted
migration_refused migration_started mode native_hello native_restore not_going note note_missing oc_target_cleared
oc_target_order oc_target_pending oc_turn_unknown occupant_activated occupant_candidate occupant_candidate_failed
occupant_credential_revoked occupant_held occupant_retired occupant_spawn_abandoned occupant_stop_failed
occupant_stopped occupant_stopping occupant_vacated page page_failed page_sent page_skipped past_hard phase_check_notice
phase_export phase_import phase_rule progress push_broker push_refused ran recovery relay_mirror_skipped replied
request_ack_timeout request_acked request_activated request_cancelled request_conflict request_failed request_filed
request_pending request_recovering request_refused request_starting request_wrapped resume_failed_told retention_checkpoint
retention_shadow retrying review role_limits runner_result runner_submit seam_run_result seat_added seat_mail seat_mods
seat_models seat_permission seat_remote_control seat_removed seat_roles seat_stream secret_read silence_pending
silence_summary spawn spawn_accepted spawn_result stale_codex_events stale_occupant_refused steer_refused steered
steward_action steward_call steward_emit steward_intent steward_override steward_read steward_say stream_receipt
telegram_config_bad telegram_down telegram_dropped telegram_migrated telegram_send_failed telegram_up title trash_move
trash_prune transport_epoch turn usage_receipt usage_receipt_failed val_absent vendor_batch_ready vendor_error
vendor_gen_ready vendor_moving vendor_preflight vendor_probe vendor_prompt vendor_started vendor_stopped wake_enter_failed
wake_enter_retry wake_held wake_not_submitted wake_started wake_unconfirmed woke
""".split())
KINDS = frozenset(("say", "report", "ask", "answer", "system"))
OTHER = "other"
STRUCTS = ("_spine", "_seq_of", "_first_of", "_other_ids", "_other_index", "_other_seq", "_other_first", "_other_pos",
           "_index", "_candidates", "_tail", "_epoch", "_key_version", "_evicted_keys", "_holds", "_hold_checks")


CHANGED = "changed during read: RuntimeError"        # fixed text: an exception's own message could carry data from the object walked
LARGE = 512            # CPython's small-object limit: an object bigger than this is allocated by malloc, not in a pymalloc arena


def deep(obj, seen, large=None, plain=False):
    """Bytes of `obj` and what it reaches that `seen` has not counted. Modules, types and callables are not followed. `large`
    (a one-slot list) gets the bytes of the objects over LARGE, which live outside the pymalloc arenas. `plain` follows only
    dicts, lists, tuples and sets: an object's own attributes are not entered (the object counts as its shell)."""
    total, stack = 0, [obj]
    while stack:
        o = stack.pop()
        if id(o) in seen:
            continue
        seen.add(id(o))
        size = sys.getsizeof(o)
        total += size
        if large is not None and size > LARGE:
            large[0] += size
        if isinstance(o, dict):
            stack.extend(o.keys())
            # A relay row's own values() answers a decoded copy; what it STORES is what memory holds.
            stack.extend(dict.values(o) if isinstance(o, RelayRow) else o.values())
        elif isinstance(o, (list, tuple, set, frozenset)):
            stack.extend(o)
        elif not plain and hasattr(o, "__dict__") and not isinstance(o, (type, types.ModuleType)) and not callable(o):
            stack.append(vars(o))
    return total


# Named data containers of the running room, each a dotted attribute path from the Room and its own printed label. Each is a
# chair-keyed or id-keyed dict or set of bookkeeping (timestamps, counters, transcript items, cursors; assignments read in
# occupancy.py, activity.py, requests.py, guests.py, receipts.py). The walk is plain=True and reads only getsizeof: no value is
# opened, printed or kept, and no object's attributes are entered, so a service, adapter, client or config reached from a value
# counts as its shell only. Deliberately NOT here: any whole service object (seats, phone, vendor_service, ...), approvals,
# push and frame clients, and the containers whose values are batches or (token, cfg) pairs (occupancy._bridge_seen,
# _steer_open, _steer_pending) and activity._codex (its values carry transcript text). What these paths do not cover stays `unattributed`.
ROOT_PATHS = (
    "occupancy._refs", "occupancy._active", "occupancy._bridge_gate", "occupancy._held_next", "occupancy._reconcile_seen",
    "anchor_service.activity._rings", "anchor_service.activity._tails", "anchor_service.activity._last",
    "anchor_service.activity._newest",
    "requests._cursor", "requests._handoff_closed", "guests._tries", "guests.last_seen", "receipts._files")


def _resolve(room, path):
    obj = room
    for part in path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def roots_bytes(room, seen):
    """-> {path: bytes not already in `seen`, CHANGED, or "absent"} for each ROOT_PATHS entry on `room`. Plain containers only."""
    out = {}
    for path in ROOT_PATHS:
        obj = _resolve(room, path)
        if obj is None:
            out[path] = "absent"
            continue
        try:
            out[path] = deep(obj, seen, plain=True)
        except RuntimeError:                                        # a live container changed size while walked
            out[path] = CHANGED
    return out


def _label(key):
    """A printable label for an index key: a known event name, a fixed word, or `other`. Arc names and every other value
    in a key never reach the output."""
    head = key[0] if key else None
    if head == "event":
        return "event:" + (key[1] if len(key) > 1 and key[1] in KNOWN_EVENTS else OTHER)
    if head in ("mail", "desk"):
        return head
    return f"{head}:*" if head in ("relay", "huddle") else OTHER


def _kind_of(ev):
    meta = ev.get("meta")
    name = meta.get("event") if isinstance(meta, dict) else None
    if name:
        return name if name in KNOWN_EVENTS else OTHER
    return "kind:" + (ev.get("kind") if ev.get("kind") in KINDS else OTHER)


def _add(rows, name, n, b):
    old = rows.get(name, (0, 0))
    rows[name] = (old[0] + n, old[1] + b)


def _ranked(rows, top):
    ranked = sorted(rows.items(), key=lambda kv: -kv[1][1])[:top]
    return [{"name": name, "rows": n, "bytes": b, "per_row": b // max(n, 1)} for name, (n, b) in ranked]


def _set_rebuilt(n):
    """getsizeof of `set(s)` for an s holding n members: CPython sizes the copy's table at the first power of two above 2n."""
    slots = 8
    while slots <= 2 * n:
        slots <<= 1
    return 216 if slots == 8 else 216 + 16 * slots


def _owner(obj, mine, depth=4):
    """Where `obj` hangs: `Class.attr` or `module.name` (code identifiers only), `[*]` for each container between. A key of a
    data dict is never printed: only an attribute of an instance or module."""
    path = ""
    for _ in range(depth):
        refs = [r for r in gc.get_referrers(obj) if id(r) not in mine and not isinstance(r, (types.FrameType, types.CellType))]
        if not refs:
            return "unowned" + path
        r = refs[0]
        if isinstance(r, (dict, list, tuple, set, frozenset)):
            if isinstance(r, dict):
                for h in gc.get_referrers(r):
                    if id(h) not in mine and (vars(h) is r if hasattr(h, "__dict__") and not isinstance(h, type) else False):
                        attr = next((k for k, v in r.items() if v is obj and isinstance(k, str) and k.isidentifier()), "?")
                        return f"{h.__name__ if isinstance(h, types.ModuleType) else type(h).__name__}.{attr}{path}"
            obj, path = r, path + "[*]"
        else:                                              # an instance whose attributes live inline (3.13) or in slots
            attr = next((k for k, v in getattr(r, "__dict__", {}).items() if v is obj and k.isidentifier()), "?")
            return f"{type(r).__name__}.{attr}{path}"
    return "deep" + path


def container_census(top=10):
    """Every gc set and dict: totals, and the `top` biggest of each with len, bytes, what a rebuild of a set would cost, and its
    owner. Dead capacity (Python never shrinks a set or dict after removals) shows as bytes far above a rebuild."""
    rows = {set: [], dict: []}
    for o in gc.get_objects():
        kind = set if isinstance(o, set) else dict if isinstance(o, dict) else None          # subclasses too (OrderedDict)
        if kind:
            rows[kind].append((sys.getsizeof(o), o))
    mine = {id(rows), *map(id, rows.values())}
    out = {}
    for kind, name in ((set, "sets"), (dict, "dicts")):
        found = sorted(rows[kind], key=lambda r: -r[0])
        mine.add(id(found))
        big = []
        for size, o in found[:top]:
            row = {"len": len(o), "bytes": size}
            if kind is set:
                row["rebuilt_bytes"] = _set_rebuilt(len(o))
            big.append(row)
        mine.update(id(r) for r in found[:top])
        for row, (_, o) in zip(big, found[:top]):
            try:
                row["owner"] = _owner(o, mine)
            except RuntimeError:                                     # a live dict changed size while the walk iterated it
                row["owner"] = CHANGED
        out[name] = {"count": len(found), "bytes": sum(r[0] for r in found), "members": sum(len(r[1]) for r in found),
                     "top": big}
    return out


MALLOC_LABELS = ("arenas allocated total", "arenas reclaimed", "arenas highwater mark", "arenas allocated current",
                 "bytes in allocated blocks", "bytes in available blocks", "bytes lost to pool headers",
                 "bytes lost to quantization", "bytes lost to arena alignment", "bytes in allocated arenas", "bytes in unused pools")


def parse_malloc_stats(text):
    """-> {fixed label: int} from _debugmallocstats text. Stderr is shared, so only these labels ever become a key: any other
    line, whatever it says, is dropped."""
    out = {}
    for line in text.splitlines():                  # "# bytes in allocated blocks        =            1,481,840"
        m = re.fullmatch(r"\s*(?:# )?(.*?)\s*=\s*(\d[\d,]*)\s*", line)          # a digit first, so `x = ,` is no number
        if not m:
            continue
        label, value = m.group(1), int(m.group(2).replace(",", ""))
        if re.fullmatch(r"\d+ arenas \* \d+ bytes/arena", label):
            label = "bytes in allocated arenas"
        elif re.fullmatch(r"\d+ unused pools \* \d+ bytes", label):
            label = "bytes in unused pools"
        if label in MALLOC_LABELS:
            out.setdefault(label, value)              # the first of a repeated label is the pool summary
    return out


_BORROW = threading.Lock()      # one borrow of fd 2 at a time: a second would save the first's tempfile as "the original"


def allocator_stats():
    """The pymalloc summary lines of sys._debugmallocstats (C writes them to fd 2): numbers only, by fixed label. -> a dict, or
    {"error": ...} when stderr cannot be borrowed."""
    with _BORROW:
        try:
            saved = os.dup(2)
        except OSError as e:
            return {"error": f"stderr not borrowed: {e.__class__.__name__}"}
        try:
            with tempfile.TemporaryFile() as tmp:
                sys.stderr.flush()
                os.dup2(tmp.fileno(), 2)
                try:
                    sys._debugmallocstats()
                finally:
                    os.dup2(saved, 2)
                tmp.seek(0)
                text = tmp.read().decode("ascii", "replace")
        finally:
            os.close(saved)
    return {"allocated_blocks": sys.getallocatedblocks(), **parse_malloc_stats(text)}


def read(store, private_bytes=None, top=TOP, room=None):
    """-> the measurement dict. The lock is held only to copy containers; the walk runs outside it.
    The allocator summary, the set and dict census and the gc census are taken FIRST, before the walk's `seen` sets (millions of
    ids, hundreds of MB) and copies exist; `probe_scratch` says how big that scratch grows. The hot events are walked once:
    `by_kind_meta_event` sums each event's first-visit bytes from the by_key walk (see the module docstring). The census still builds its own lists
    and tuples while it runs, so an owner label may name that bookkeeping (a row owned by `unowned` or `deep` is not proof of
    anything). `split` divides this process's private bytes into the pymalloc arenas, the event objects over 512 B (malloc), and
    the rest; the parts are measured at different moments (private first), so read them as sizes, not an identity.
    `room`'s ROOT_PATHS containers are walked last with the same `seen` as the Store, so a byte is counted once. If a walk
    raises mid-root, `seen` keeps its partial ids, so later roots can undercount (the same caveat as the folds).
    `evict_guards` splits each capped key's hot events by the first SHAPE guard `Store.evict_guard` says they fail (`evictable`:
    none). Its bytes are the by_key walk's first-visit bytes, so one shared event's bytes land under one key only; they are not
    an exclusive owner's size. A hold, a witness or a cap keeps an event hot beside its guard and is not shown here."""
    try:
        from . import shim
        process = shim.process_memory()
    except Exception as e:                                           # noqa: BLE001 - not Windows, or the call failed: say which
        process = {"error": type(e).__name__}
    allocator = allocator_stats()
    containers = container_census()
    census = {}
    for o in gc.get_objects():
        name = type(o).__name__
        n, b = census.get(name, (0, 0))
        census[name] = (n + 1, b + sys.getsizeof(o))
    with store.lock:
        events = dict(store.events)
        keys = {k: list(ids) for k, ids in store._index.items()}
        parts = {name: getattr(store, name) for name in STRUCTS if hasattr(store, name)}
        folds = {name: state for name, (_, state) in store._eager.items()}
        copies = {name: (dict(v) if isinstance(v, dict) else v) for name, v in parts.items()}
        capped, paired = frozenset(store._evict), frozenset(store._paired)
        shell = sys.getsizeof(store.events)                          # the LIVE table: `events` above is a compact probe copy
    seen = {id(store), id(store.cold), id(store.lock), id(events)}
    by_key, by_kind, total, large = {}, {}, 0, [0]
    guards = {}                                                      # capped key label -> {first failing shape guard: (rows, bytes)}
    sizes = {}                                                       # event id -> the bytes its first visit counted
    for key, ids in sorted(keys.items(), key=lambda kv: -len(kv[1])):
        n = 0
        for i in ids:
            if i not in events:
                continue
            b = deep(events[i], seen, large)
            sizes.setdefault(i, b)                                   # a later key's visit of the same event counts 0
            n += b
            if key in capped:                                        # the same classifier `Store._evictable` uses
                _add(guards.setdefault(_label(key), {}), Store.evict_guard(events[i], key, paired) or EVICTABLE, 1, b)
        _add(by_key, _label(key), len(ids), n)
        total += n
    structures, folded = {"events_table_shell": shell}, {}
    for name, value in copies.items():
        try:
            structures[name] = deep(value, seen)
        except RuntimeError:                                        # an inner dict changed size while walked
            structures[name] = CHANGED
    for name, state in folds.items():
        try:
            folded[name] = deep(state, seen)
        except RuntimeError:                                        # a fold changed while walked: say so, count nothing
            folded[name] = CHANGED
    runtime = roots_bytes(room, seen) if room is not None else {}
    counted = total + sum(v for v in (*structures.values(), *folded.values(), *runtime.values()) if isinstance(v, int))
    for i, ev in events.items():                # after `counted`: an event under no key is walked only now, and never counted
        _add(by_kind, _kind_of(ev), 1, sizes[i] if i in sizes else deep(ev, seen))
    arenas = allocator.get("bytes in allocated arenas")
    out = {"hot_events": len(events), "events_bytes": total, "events_large_object_bytes": large[0],
           "probe_scratch": {"seen_members": len(seen)},
           "by_key_first_key_attribution": _ranked(by_key, top),
           "by_kind_meta_event": _ranked(by_kind, top),
           "evict_guards": {label: _ranked(rows, top) for label, rows in guards.items()},
           "structures": structures, "folds": folded, "runtime_roots": runtime,
           "counted_bytes": counted,
           "gc_containers_by_type": _ranked(census, top), "threads": threading.active_count(),
           "tracemalloc": ({"tracing": True, "current": tracemalloc.get_traced_memory()[0],
                            "peak": tracemalloc.get_traced_memory()[1], "partial": "only allocations since tracing began"}
                           if tracemalloc.is_tracing() else {"tracing": False}),
           "private_bytes": private_bytes, "containers": containers, "allocator": allocator, "process": process}
    if isinstance(private_bytes, int):
        out["unattributed_bytes"] = private_bytes - counted
        if isinstance(arenas, int):
            out["split"] = {"private": private_bytes, "pymalloc_arenas": arenas, "event_objects_over_512": large[0],
                            "rest": private_bytes - arenas - large[0]}
    return out
