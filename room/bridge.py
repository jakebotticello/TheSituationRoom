r"""The file bridge (p6 §9, slice 4): a room chair and the relay seats talk without either knowing.

    OUT      a chair's say/ask to a relay address -> <arc>\inbox\from_<chair>_to_<addr>_<n>.md,
             numbered per author by the same exclusive-create loop as the owner's writes.
    ENQUEUE  relay mail that arrives AFTER the chair's mail floor (`mail_floor`: its occupant's arrival, or the vacate of
             the empty chair it replaced) becomes ONE room event, then the file gets the chair's own read protocol:
             directed -> read\, broadcast -> .read marker. Mail older than the floor is marked read and NEVER delivered:
             it is history, not an instruction.
    WAKE     unread mail for an IDLE chair whose pane is up is announced by typing one line into the pane
             (shim.inject). Idle is the caller's word: `seating.witness` asks the vendor (`claude agents`),
             never our reading of a transcript. The wake ends in Enter, and Enter into a dialog (the trust
             prompt, a permission prompt, any y/n) would answer it on the owner's behalf.

    NUDGE    mail addressed to a BUSY chair, by name or by a role it holds, comes back on its next PostToolUse
             as additionalContext (hook_posttooluse.py -> POST /api/chair/posttool -> Room.posttool).

Both the wake's mail and the nudge's travel as BATCHES (room/batches.py: whole messages, an ack from the hook that
printed them, at-least-once). The one kind of ack is still a `delivered` system event; a batch's is via "batch", and
any read via counts, so a chair that has read an order is never handed it again.

🔴 NOTHING HERE TOUCHES THE RELAY TREE unless the caller passes `relay_root` explicitly, and then
only paths that resolve UNDER it. The store can hold relay events with live paths (a replayed log, a
scanner on another root), so the guard is on every file operation, not on what fills the store.
"""
import functools
import os
import pathlib
import re
import threading
import time
from datetime import datetime, timezone

from . import config, db, projections, roles, roomconfig, second_read, writes
from .desk import answer_relay_files, delivered_elsewhere
from .relay import FILE_RE
from .spawn import chair_of                  # the chair an address names has one owner

RELAY_KIND = {"say": "report", "report": "report", "ask": "ask"}      # room kind -> relay-kind, going out
FIRST_KINDS = ("order", "correction")      # named first in a nudge line, and served first by the inbox
ROOM_KIND = {"priority": "order", "correction": "correction"}          # relay-kind -> room kind, coming in (else say)


def role_arc(role, arc):
    return roles.role_scope(role, arc)


class BridgeError(Exception):
    """A bridge write the room refuses. The message is what the seat reads."""


def relay_addresses(to, room_chairs):
    """The recipients that live on the relay: not the room, not one of the room's own chairs."""
    return [a for a in to if a not in ("room", roomconfig.PHONE, roomconfig.DESKTOP) and a not in room_chairs]


def relay_out(relay_root, arc, chair, recipients, kind, body, session=""):
    """Write one relay file per recipient. Returns the filenames. Every ADDRESS is checked before the
    first file is claimed. A publish failure on a later recipient can still leave the earlier ones
    delivered: there is no rollback (a delivered relay file may already be read), so the refusal
    names the files that did land and the stream can say exactly what happened."""
    if not config.BRIDGE_ENABLED:
        return []                                      # the bridge is off: nothing crosses to the relay
    if kind not in RELAY_KIND:
        raise BridgeError(f"kind {kind!r} does not cross to the relay; it takes {sorted(RELAY_KIND)}")
    # The arc is room config today, never chair input, but a `..` or an absolute arc would write outside
    # the relay tree, so the folder gets the same containment check as every other file operation here.
    d = str(_inside(relay_root, os.path.join(str(relay_root), arc)))
    if not os.path.isdir(os.path.join(d, "inbox")):
        raise BridgeError(f"arc {arc} has no inbox to write to")
    bad = [r for r in recipients if not writes.TOKEN_RE.match(r)]
    if bad:
        raise BridgeError(f"not a relay address: {bad}")
    names = []
    for r in recipients:
        text = ("---\n"
                f"relay-origin: {chair}\n"
                f"relay-session: {chair}, a room chair{f' [{session}]' if session else ''}\n"
                f"relay-written-at: {writes.stamp()}\n"
                f"relay-kind: {RELAY_KIND[kind]}\n"
                "---\n\n" + body.strip() + "\n")
        try:
            path, _ = writes.publish(d, r, text.encode("utf-8"), author=chair)
        except writes.RoomError as e:
            landed = f"; already delivered: {names}" if names else ""
            raise BridgeError(f"to {r}: {e.detail}{landed}") from e
        names.append(os.path.basename(path))
    return names


def _same(a, b):
    """Whether two chair names are one chair: equal, or the Steward room's `oc` and its `stew` (roomconfig.canonical_chair). Only
    the log-derived floors, senders and carry records ask it; a live gate compares exactly."""
    return roomconfig.canonical_chair(a) == roomconfig.canonical_chair(b)


def _is_unread_for(ev, chair, arc):
    """Claude_Relay.md §2's 'yours': `_to_<chair>_` or `_to_all_`, not your own, no marker of yours."""
    src = ev.get("source") or {}
    if src.get("type") != "relay_file" or ev.get("arc") != arc:
        return False
    if ev.get("from") == chair or chair in (ev.get("read_by") or []):
        return False
    to = ev.get("to") or []
    return (to == [chair] and src.get("folder") == "inbox") or to == ["all"]


def unread_relay(store, chair, arc):
    evs = [e for e in store.bucket(("relay", arc)) if _is_unread_for(e, chair, arc)]
    return sorted(evs, key=lambda e: e.get("seq") or 0)


def _inside(relay_root, path):
    """`path`, resolved, if it lies under `relay_root`; otherwise a named refusal."""
    root = pathlib.Path(relay_root).resolve()
    p = pathlib.Path(path).resolve()
    if root not in p.parents:
        raise BridgeError(f"refused to touch {path}: it is not under the relay root {root}")
    return p


def mark_read(ev, chair, relay_root):
    """The seat's read protocol, done for the chair: directed moves to read\\, a broadcast gets
    <name>.<chair>.read beside it and never moves. Idempotent: already done is not an error.
    Only inside `relay_root`: anything else is refused by name, and nothing moves. The bridge off: nothing moves."""
    if not config.BRIDGE_ENABLED:
        return "bridge off"
    path = _inside(relay_root, (ev.get("source") or {}).get("path") or "")
    if ev.get("to") == ["all"]:
        try:
            os.close(os.open(path.with_name(path.name + f".{chair}.read"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            return "already marked"            # not ours: a migration's abort must never remove it
        return "marked"
    if path.parent.name != "inbox":
        return "already read"
    dest = _inside(relay_root, path.parent.parent / "read" / path.name)
    dest.parent.mkdir(exist_ok=True)
    try:
        os.replace(path, dest)
    except FileNotFoundError:
        return "already read"
    return "moved"


@functools.lru_cache(maxsize=8192)
def _epoch_of_ts(ts):
    try:
        text = ts or ""
        # fromisoformat is far cheaper than strptime but reads more than the room's stamp (ISO weeks, offsets, a naive
        # time as local), so only the canonical shape takes it; hour 24 stays strptime's to refuse.
        if len(text) == 20 and text[4::3] == "--T::Z" and text[11:13] != "24":
            try:
                return datetime.fromisoformat(text).timestamp()
            except ValueError:
                pass                                        # strptime has the last word: it reads non-ASCII digits too
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def epoch_of(ev):
    """An event's own time as a UTC epoch, or None when it has none we can read. Stamps are whole seconds and repeat across
    a pass's events, so the parse is cached by the string (oc#175: strptime was the cost of a mail scan)."""
    ts = ev.get("ts")
    return _epoch_of_ts(ts) if ts is None or isinstance(ts, str) else None


def _source_file(ev):
    return f"{ev.get('arc')}/{os.path.basename((ev.get('source') or {}).get('path') or '')}"


def enqueue(store, log, chair, arc, relay_root, seated_at=None, occupant_at=None):
    """Contract §1: each unread relay file that arrived AFTER `seated_at` (the chair's mail floor) becomes ONE room event, then
    is read. Returns the events made. A file already enqueued for this chair (meta.source_file) is only
    re-marked, because the scanner can lag the read by a pass and must not turn one file into two events.

    🔴 `seated_at` (a UTC epoch, the chair's seating time) is what keeps the arc's history out of a new
    chair's inbox. On the walk, a chair four seconds old was handed days of backlog as live messages,
    four of them `order`, including a STOP WORK from two days earlier. Older mail is marked read for the
    chair and never delivered; the chair can still READ history with the `log` tool, which is where
    history belongs. **No seating time: nothing is delivered and nothing is touched** — an unseated chair
    has no inbox to fill.

    No `relay_root`: nothing happens at all. A file outside the root is neither enqueued nor touched,
    and every such file is named in one BridgeError after the others are done.

    A broadcast is live only for an occupant already seated when it was sent. `occupant_at` is that occupant's
    arrival; it may be later than the mail floor when the chair was vacant before the spawn. The accepted send
    time is the later of its stamp and disk mtime, as for a carry. A sealed unread broadcast explicitly owned
    by a proven carry lifetime still reaches its successor, including a delayed scan after consumption.

    A CARRY-OVER (the chair's migration from a relay seat, `seal`): a file at or after its `carry_from` is mail,
    whatever the seating time, and one scanned only after the seal joins the set as `carry_over_late`. Every file
    this reads for the chair while the carry is open is recorded (`carry_read`), so an abort undoes exactly those."""
    if not config.BRIDGE_ENABLED or not relay_root or not seated_at:
        return []
    if occupant_at is None:
        occupant_at = seated_at
    carry_evs = _carry_events(store)
    if _unsealed(carry_evs, chair):
        return []
    done, fresh = projections.source_files(store, chair), set()      # fresh: what this pass makes, for the dedupe
    # A cockpit answer's relay copy: the chair already has the answer events, so the file is read, not sent.
    answered, twins = projections.answered_files(store), projections.twins(store)
    last, carry = _last_seal(carry_evs, chair), carry_of(store, chair)
    occupants = [e for e in carry_evs if _is_room(e) and _same(_chair_of(e), chair)
                 and _m(e).get("event") in ("spawn", "occupant_activated") and _num(e) is not None]
    generation = _m(max(occupants, key=_num)).get("generation") if occupants else None
    last, carry = _applies(last, generation), _applies(carry, generation)
    owned = (last["ids"] | last["late"]) if last else set()
    named = named_since(store, chair, seated_at)
    floor = broadcast_floor(carry_evs, chair, arc, (last or {}).get("lifetime"))
    diagnostic = f"bridge_lifetime:{chair}"
    if last and floor is None:
        store.set_error(diagnostic, f"{chair}: carry {last['migration_id']} has no proven broadcast lifetime; broadcasts excluded")
    else:
        store.set_error(diagnostic, None)
    made, refused, late, moves = [], [], [], {"moved": [], "marked": []}
    for ev in unread_relay(store, chair, arc):
        try:
            _inside(relay_root, (ev.get("source") or {}).get("path") or "")
        except BridgeError as e:
            refused.append(str(e))
            continue
        name = _base((ev.get("source") or {}).get("path"))
        origin = twins.get(name, name)
        t = _carry_time(ev)
        eligible = broadcast_eligible(ev, floor)
        carried = last is not None and t is not None and t >= last["carry_from"] and eligible
        mine = is_mail_for(ev, chair, seated_at, named)
        old_broadcast = ev.get("to") == ["all"] and (t is None or t < occupant_at) \
            and not carried
        if not eligible or not (mine or carried) or old_broadcast \
                or ev.get("from") == "doorbell" or _source_file(ev) in answered \
                or _twin_serves(store.events.get(origin) if origin != name else None, chair):
            # History, a file whose own time we cannot read, a cockpit answer's relay copy (the answer events
            # already reached the chair), the relay doorbell's own notices (relay apparatus, and a false "stuck
            # knock" alarm woke c1 five times on 9-23), or a room event's mirror when that event itself reaches the
            # chair (it is served that event, once): read it for the chair, deliver nothing.
            _note(moves, mark_read(ev, chair, relay_root), ev, chair, relay_root, carry)
            continue
        if (ev.get("from") or "").lower() == "jake" and origin == name:
            # Only a file that would have been delivered gets here: history was read above without a word. No room event
            # stands behind this file, so its author is only its filename: not the owner's order or words (R1).
            refused.append(f"ignored {name}: a from_jake relay file the room did not write is not the owner's; the owner speaks in the cockpit")
            _note(moves, mark_read(ev, chair, relay_root), ev, chair, relay_root, carry)
            continue
        sf = _source_file(ev)
        if sf not in done and sf not in fresh:
            if carried and not mine and origin not in owned:
                late.append(origin)            # delivered either way; recorded so the set's accounting is whole
            kind = ROOM_KIND.get((ev.get("relay_kind") or "").lower(), "say")
            made.append(db.record(log, store, frm=ev.get("from"), to=[chair], kind=kind, arc=arc,
                                  subject=ev.get("subject") or "", body=ev.get("body") or "", refs=[],
                                  meta={"source_file": sf}))
            fresh.add(sf)
        _note(moves, mark_read(ev, chair, relay_root), ev, chair, relay_root, carry)
    if late:
        db.record(log, store, frm="room", to=[chair], kind="system", arc=arc, body=f"{len(late)} late for {chair}'s carry-over",
                  meta={"event": "carry_over_late", "chair": chair, "migration_id": last["migration_id"], "ids": sorted(set(late))})
    if carry:
        _carry_pass(store, log, chair, arc, carry, moves)
    if refused:
        raise BridgeError("; ".join(refused))
    return made


def address_holds(cfg, chair, address, arc):
    """Whether `address` is a role `chair` holds on `arc`, or `@team_<id>` for the chair's own team on `arc`. The one place a
    group address is read, so the inbox, the nudge, the Waker and the mail projection cannot disagree about who it reaches."""
    if roomconfig.ROLE_ADDRESS.fullmatch(address):
        return chair in cfg.holders(address[1:], role_arc(address[1:], arc))
    team = roomconfig.TEAM_ADDRESS.fullmatch(address)
    return bool(team) and chair in cfg.team_holders(team["id"], arc)


def _addressed_to(ev, chair, names=None):
    """True when a room event is mail to `chair`: its `to` names the chair, or names a role (`@DESK`) the chair
    holds, or the chair's team (`@team_<id>`). The one predicate the inbox, the nudge and the Waker ask, so no reader can
    serve what another won't wake.

    Roles and teams resolve HERE, when the mail is read, from the config frozen at boot (`roomconfig.current()`), never
    when it was sent: a role is the room's authority, not the sender's claim. So a seat that joins a team reads mail sent to
    it only as its mail floor allows, one that leaves stops reading it, and a successor on the same chair reads it.

    `names`: roomconfig.address_names(chair), for a caller scanning many events, so it is computed once per scan and not
    once per address (oc#175). Left out, it is computed here."""
    to = ev.get("to") or []
    if chair in to:
        return True
    names = roomconfig.address_names(chair) if names is None else names
    if any(isinstance(a, str) and a in names for a in to):      # a seat label names its chair (oc#185, oc#200)
        return True
    cfg = roomconfig.current()
    arc = ev.get("arc") or config.ROOM_ARC
    return any(isinstance(a, str) and address_holds(cfg, chair, a, arc) for a in to)


def _wakes(ev, chair, names):
    """Mail the Waker announces: addressed to the chair, or the owner's room-wide word (their broadcast, `to: room`; G102).
    A chair's own room-wide say stays served-not-woken."""
    return _addressed_to(ev, chair, names) or (ev.get("from") == "jake" and "room" in (ev.get("to") or []))


def mail_addresses(chair, cfg, include_room=False):
    """Literal, live-label and currently held role addresses (with a role's old spellings, @QC for @QCA); the relay
    bridge also watches room-wide mail. Both wake gates key their skip token on these, so an address missing here
    never wakes an idle chair."""
    roles, team = cfg.roles_of(chair), cfg.chairs[chair].team if chair in cfg.chairs else None
    return (chair, *(("room",) if include_room else ()), *roomconfig.labels_of(chair),
            *roomconfig.qualified_names(chair),
            *(f"@{r}" for role in roles for r in (role, *(a for a, k in roomconfig.ROLE_ALIASES.items()
                                                        if k == role and a != role))),
            *((f"@team_{team}",) if team else ()))


def _delivered(store, chair, vias=None, generation=None):
    """Every id already delivered to `chair`: by ANY `via` (contract v2 §3), or only by the `vias` named. Membership only
    (the projection's view, read from the log once and then by appended events).

    🔴 With a `generation`, an ack counts only when the same generation wrote it or it carries no `reader_generation`
    (an ack from before the stamp, or an unwired caller). One occupant's read or nudge never spends mail another
    occupant of the chair was not handed."""
    return projections.delivered(store, chair, vias, generation)


# What takes mail OUT of a chair's inbox: served in full, or settled as history. A "batch" counts only once ACKED (the
# batch carried whole bodies and the hook that printed them was seen to land). A bare "nudge" never counts: it was a
# one-line summary, and counting it took an order out of the inbox before its body was ever served (row 6's first order).
READ_VIAS = ("inbox", "pre-seating", "batch")
# A wake with mail carries its batch in the same, shim-safe prompt; bare wakes use the hook/inbox fallback.
# Edit together with web/panels/chair.js isRoomInboxWake: the web hides bare wakes only.
WAKE_LINE = "#room: {n} new, below. (Nothing below? Call mcp__room__inbox.)"
WAKE_HEAD_RE = re.compile(r"^#room: ([1-9]\d*) new, below\. \(Nothing below\? Call mcp__room__inbox\.\)")
WAKE_MAX_CHARS = 9_000


def wake_text(n, body=None):
    """Render one submitted line. A batch too long with its header takes the hook/inbox path."""
    line = WAKE_LINE.format(n=n)
    if body:
        shown = body.replace("\r\n", "↵").replace("\r", "↵").replace("\n", "↵")
        if len(line) + 1 + len(shown) <= WAKE_MAX_CHARS:
            return f"{line} {shown}"
    return line


def unconfirmed(store, chair):
    """{id: sent_at} for mail a native batch was submitted with (`batch_settled`) that no read has confirmed: DELIVERY
    UNKNOWN. It is not read, so the chair's own inbox still lists it (flagged), but the room never makes it into another
    batch. Read from the log, so it survives a restart and a successor; any generation's read clears it."""
    with store.lock:
        sent = projections.settled(store, chair)
        read = projections.delivered(store, chair, READ_VIAS)
        return {i: sent_at for i, sent_at in sent.items() if i not in read}


def confirm_inbox(store, log, chair, arc, response_id, generation=None):
    """A PostToolUse for the inbox call whose response carried `response_id` was seen: the ids that response listed as
    delivery unknown are now read. -> the ids newly marked. A response id this chair was never given, or a repeat, marks
    nothing; a response with no PostToolUse (aborted, failed, truncated) leaves its ids unconfirmed."""
    resp = next((e for e in store.bucket(("event", "inbox_response")) if e["id"] == response_id and _same(_m(e).get("chair"), chair)), None)
    if resp is None or any(_m(c).get("response_id") == response_id for c in store.bucket(("event", "inbox_confirmed"))):
        return []
    db.record(log, store, frm="room", to=[chair], kind="system", arc=arc, refs=[response_id],
              body=f"inbox_confirmed {chair}", meta={"event": "inbox_confirmed", "chair": chair, "response_id": response_id})
    return deliver(store, log, chair, arc, _m(resp).get("ids") or [], "inbox", generation=generation)


def _mail_for(store, chair, names, keep=None):
    """The room mail that can be addressed to `chair`, in log order: what the (address, arc) groups of the mail projection
    name as the chair, one of its labels, `room`, or a role it holds. A superset the caller's own predicate narrows, so a
    pass reads the chair's mail and not the whole log's (oc#175). `keep`: which evicted ones to read (mail_where)."""
    cfg = roomconfig.current()

    def pick(address, arc):
        if _same(address, chair) or address == "room" or address in names:
            return True
        return address_holds(cfg, chair, address, arc or config.ROOM_ARC)
    return projections.mail_where(store, pick, keep)


def unread(store, chair, since, generation=None, waiting=False):
    """The chair's mail it has not been handed yet, oldest first: every non-system room event to it, from
    `since` on (its mail floor: the occupant's arrival, or the vacate it replaced; see `mail_floor`), with no `delivered` event of any via. `waiting=True` also
    drops `unconfirmed` mail: what the room may still make into a batch or wake the chair for.

    🔴 Keyed by event ID, never by seq. A seq is per boot, and a restart replays the room log at seqs
    below any cursor a chair already holds, so a seq window can hide mail a wake has named. The wake
    counts THIS and the inbox serves THIS, so the two cannot disagree about what is waiting.

    Mail to `room` (everyone) is included, as the inbox always served it; the Waker narrows to mail
    addressed to the chair, by name or by a role it holds (`_addressed_to`), because whether a room-wide
    message spends a turn is the owner's call (p7 §14.3, the `wake` field). Served-but-not-woken is safe;
    woken-but-not-served is the failure.

    A carry-over's set is served to the generation it was sealed to (`generation`; None, an unwired caller, gets it
    too: late over lost), before the occupant's arrival as well. A message and its relay twin are one: `enqueue`
    reads the twin for the chair and never makes it a second event."""
    done = _delivered(store, chair, (*READ_VIAS, "removed"), generation)
    carry = _applies(carry_of(store, chair), generation)
    owned = (carry["ids"] | carry["late"]) if carry else set()
    twins = projections.twins(store) if carry else {}
    named, names = named_since(store, chair, since), roomconfig.address_names(chair)
    # An open carry holds the mail trim (eviction), so none of its mail is cold: reading every evicted row is the safe superset.
    keep = None if carry else _keep_for(chair, since, named, done)
    evs = [e for e in _mail_for(store, chair, names, keep)          # room events that are not system lines
           if not _same(e.get("from"), chair) and e["id"] not in done
           and (is_mail_for(e, chair, since, named) or (carry and logical_origin(e, twins=twins) in owned))
           and (_addressed_to(e, chair, names) or "room" in (e.get("to") or [])) and not delivered_elsewhere(e)]   # cheap tests first
    # oc#111 item 3: a boot ack that released its fence (occupancy.boot_ack's `booted` event names it) is the room's
    # record, not anyone's mail. It stays in the log, and a refused ack has no `booted` event, so it still goes out.
    # That bucket grows with every boot, so it is read only when an ack is actually waiting here.
    acks = {e["id"] for e in evs if e.get("to") == ["room"] and (e.get("body") or "").strip().startswith("booted ")}
    if acks:
        hidden = acks & {_m(e).get("ack") for e in store.bucket(("event", "booted")) if _is_room(e)}
        evs = [e for e in evs if e["id"] not in hidden]
    if waiting:
        held = unconfirmed(store, chair)
        evs = [e for e in evs if e["id"] not in held]
    # P23-6A: a Steward reviewer mid-read is handed its read's wake and nothing else. The rest stays unread, not acked, and is
    # served as ever once the read closes. The wake is matched by the room's own event id, never by meta a sender could write.
    wake = second_read.withheld(chair)
    if wake is not None:
        evs = [e for e in evs if e["id"] == wake and e.get("from") == "room" and _m(e).get("event") == "second_read_wake"]
    # Orders and corrections first, then the rest, each oldest-first: a chair pages with a small `limit`
    # (10, 6, 3 on the walk), and oldest-first alone put a new order behind old says.
    return sorted(evs, key=lambda e: (e.get("kind") not in FIRST_KINDS, e.get("seq") or 0))


class UnreadCounts:
    """`len(unread(...))` per chair for the roster tick, recomputed only when something that count reads has changed (P37-17:
    the tick re-walked every chair's mail every 5 s). The runtime owns the one instance. The token is sampled BEFORE the
    scan, so mail landing mid-scan moves the next token and is counted then. It is the Waker's gate token plus what a count
    reads and a wake does not: room-wide mail (`include_room`), this chair's delivered acks (their count, which only grows),
    the booted acks, the carry's activation and a vacate. A miss on any of them, a new `since` or generation, a new config or a second-read fence recomputes through the
    same `unread`; this never decides what is unread.

    Residual, named: `_mail_for` counts mail to the chair or `room` in ANY arc, and the store does not force an event's arc, but
    the token watches `mail_to` for the chair's own arc only (a chair holding a room-scope role also watches all mail). So a
    cross-arc or arc-less message to such a chair is not seen by the token; the backstop recounts a cached count older than BACKSTOP_S on the first roster tick after it expires (a display
    count, so the delay is the expiry plus tick scheduling, not a delivery guarantee)."""

    BACKSTOP_S = 30

    def __init__(self, clock=time.monotonic):
        self._seen = {}
        self._clock = clock
        self._lock = threading.Lock()

    def __call__(self, store, chair, arc, since, generation=None):
        cfg = roomconfig.current()
        addresses = mail_addresses(chair, cfg, include_room=True)
        token = (arc, since, generation, second_read.withheld(chair),
                 store.key_revision(*(("mail_to", arc, address) for address in addresses)),
                 store.key_revision(("mail",)) if any(roomconfig.ROLE_ADDRESS.fullmatch(a) and role_arc(a[1:], arc) == "*"
                                                    for a in addresses) else 0,
                 store.key_revision(*CARRY_KEYS, ("event", "abort_replay"), ("event", "occupant_activated"),
                                    ("event", "occupant_vacated")),
                 store.key_revision(*SEAT_KEYS, ("event", "spawn"), ("event", "seat_roles")),
                 store.key_revision(("event", "booted")),
                 sum(map(len, _delivered(store, chair, (*READ_VIAS, "removed"), generation).sets)))     # this chair's acks only; they only grow
        with self._lock:
            prior = self._seen.get(chair)
        now = self._clock()
        if prior and prior[0] == token and prior[1] is cfg and now - prior[3] < self.BACKSTOP_S:
            return prior[2]
        count = len(unread(store, chair, since, generation))
        with self._lock:
            self._seen[chair] = (token, cfg, count, now)
        return count


def deliver(store, log, chair, arc, ids, via, generation=None):
    """The ack: ONE `delivered` system event naming every id. Ids already acked are dropped, so a repeat call adds
    nothing: a READ via (READ_VIAS) against any read, any other via against an ack of any via. Returns the ids it newly delivered.

    🔴 A read dedupes against reads, never against nudges. Deduping every via against every other meant an
    order the nudge had acked could never get its `inbox` read record, so under READ_VIAS it was served on
    every inbox call, forever, at the head of the page (c1, 9-23 11:33: room:70/93/110 re-served).

    An item of an open carry-over is keyed {migration_id, origin, generation} on its ack, so a restart finds it and a
    later generation never inherits it; the read that completes the set records `carry_over_consumed`."""
    vias = (*READ_VIAS, "removed") if via == "removed" else READ_VIAS if via in READ_VIAS else None
    new = [i for i in ids if i not in _delivered(store, chair, vias, generation)]
    if new:
        meta = {"event": "delivered", "chair": chair, "via": via,
                **({"reader_generation": generation} if generation is not None else {})}
        carry = _applies(carry_of(store, chair), generation)
        if carry:
            evs = _events(store)
            twins, by_id = _twins(evs), {e["id"]: e for e in evs}
            origins = {logical_origin(by_id[i], twins=twins) for i in new if i in by_id} & (carry["ids"] | carry["late"])
            if origins:
                meta.update(migration_id=carry["migration_id"], origins=sorted(origins),
                            generation=carry["generation"] if generation is None else generation)
        db.record(log, store, frm="room", to=[chair], kind="system", arc=arc, refs=new,
                  body=f"delivered {len(new)} to {chair} via {via}", meta=meta)
        if carry and via in READ_VIAS:
            _consume(store, log, chair, arc)
    return new


def directed_unread(store, chair):
    """The ids of the unread mail addressed to this chair by its id or label; shared role mail is not counted."""
    names = {chair, *roomconfig.address_names(chair)}
    return [event["id"] for event in unread(store, chair, NO_CUTOFF) if names.intersection(event.get("to") or ())]


def close_directed(store, log, chair, arc):
    """Dispose of this removed chair's directed unread mail; shared role mail remains owed to its holders."""
    return deliver(store, log, chair, arc, directed_unread(store, chair), "removed")


def occupant_since(store, chair, seated):
    """When this chair's CURRENT OCCUPANT arrived, as a UTC epoch: the room's first `spawn` event for the
    seating's session, else the seating's own `recorded` time. None when the chair is not seated.

    🔴 This, never `seated["recorded"]` alone, is the cutoff for a chair's mail. A resume is the SAME
    occupant, and seating rewrites `recorded` on every resume. Cut at the resume and every order sent
    while the chair was dead is history: acked `pre-seating`, never nudged, never in its inbox."""
    if not seated:
        return None
    sid = seated.get("session_id")
    spawns = [epoch_of(e) for e in store.bucket(("event", "spawn"))
              if (e.get("source") or {}).get("type") == "room" and sid
              and _same((e.get("meta") or {}).get("chair"), chair)
              and (e.get("meta") or {}).get("session_id") == sid]
    spawns = [t for t in spawns if t is not None]
    return min(spawns) if spawns else seated.get("recorded")


def _num(ev):
    """A room event's durable order: the number in its `room:N` id (a seq restarts every boot, a timestamp is whole seconds)."""
    try:
        return int(str(ev["id"]).rsplit(":", 1)[1])
    except (KeyError, IndexError, ValueError):
        return None


class Floor(float):
    """A mail floor that is also a place in the log: `after` is the numeric id of the `occupant_vacated` it starts at. A
    plain number everywhere else; `is_since` reads `after` to settle the whole second the floor and the mail share."""
    after = None


GAP_MAX_S = 6 * 3600       # the longest vacancy whose mail the next occupant still inherits (mail_floor); a policy bound, not a measurement


def mail_floor(store, chair, seated):
    """Where this chair's mail starts for the occupant `seated`: `occupant_since` (its arrival), or earlier when the chair
    was EMPTY just before it. P is the chair's newest proven `occupant_vacated` before this session's first spawn, and
    it counts only when no other spawn of the chair lies between P and that spawn: then mail sent while the chair was down
    reaches the next occupant instead of being swept as history (oc#221, D3). A handoff successor spawns while its
    predecessor lives, so an earlier occupant's vacate has a spawn after it and the floor stays the arrival. Mail the
    previous occupant left unread BEFORE its stop stays history (a named residual). `detached` proves no stop, so it never counts.
    A vacate from before the seat's latest add never counts either: a re-added seat starts at its add (`named_since`), not at
    an old vacate. A vacate more than GAP_MAX_S before the arrival never counts: after a longer vacancy ALL pre-arrival mail is
    history, recent mail included, since a role's mail since a days-old stop buried the live asks. Active work then comes by handoff or OC."""
    since, sid = occupant_since(store, chair, seated), (seated or {}).get("session_id")
    if not since or not sid:
        return since
    spawns = [e for e in store.bucket(("event", "spawn")) if _is_room(e) and _same(_m(e).get("chair"), chair) and _num(e) is not None]
    mine = [_num(e) for e in spawns if _m(e).get("session_id") == sid]
    first = min(mine) if mine else None
    vacates = [e for e in store.bucket(("event", "occupant_vacated")) if _same(_m(e).get("chair"), chair) and _num(e) is not None
               and first is not None and _num(e) < first]
    if not vacates:
        return since
    p = max(vacates, key=_num)
    when, added = epoch_of(p), open_seats(store).get(chair)
    if (when is None or when > since or since - when > GAP_MAX_S or (added is not None and when < added)
            or any(_num(p) < _num(e) < first for e in spawns)):
        return since
    floor = Floor(when)
    floor.after = _num(p)
    return floor


# EVERY readable event counts: for a Room with no `since_of` wired (tests only; __main__ always wires
# one). It is truthy on purpose, so `is_since` treats it as a real cutoff that nothing predates.
NO_CUTOFF = float("-inf")


def is_since(ev, since):
    """True when a room event belongs to the occupant whose mail floor is `since`. The one predicate the
    enqueue, the settle, the wake and the inbox all ask (through `is_mail_for`).

    `since` None or 0 (not seated): False, so an unseated chair is handed nothing. `NO_CUTOFF`: True for
    every event with a readable time. An event with no readable time: always False.

    A `Floor` (mail_floor) names the vacate it starts at: mail in that same whole second is judged by the log's order, so
    only what the room recorded AFTER the vacate is live, not the history beside it. A relay file keeps the time rule."""
    return _since_at(epoch_of(ev), _num(ev), since)


def _since_at(when, num, since):
    """`is_since` on an event's epoch and `room:N` number alone: what mail_where's `keep` can test without the dict."""
    if not since or when is None:
        return False
    after = getattr(since, "after", None)
    if after is not None and when == since and num is not None:
        return num > after
    return when >= since


SEAT_KEYS = (("event", "seat_added"), ("event", "seat_removed"))


def open_seats(store):
    """{chair: its seat epoch}: every seat whose latest registry event is `seat_added`, at that event's time. While a
    seat is open the ROOM owns its mail, spawned or not (cxc2 room:33141, oc g50 room:33155): no relay copy
    (mcp._relay_out), and its first occupant is handed what named it since the add (`named_since`). A room.toml-seeded
    chair has no epoch and keeps the relay copy and the spawn cutoff."""
    state = {}
    for e in store.bucket(*SEAT_KEYS):
        m = _m(e)
        state[m.get("seat")] = epoch_of(e) if m.get("event") == "seat_added" else None
    return {seat: t for seat, t in state.items() if seat and t is not None}


def named_since(store, chair, since):
    """Where the pre-spawn window opens for the occupant who arrived at `since`: its seat epoch, when that occupant is
    the epoch's FIRST (no spawn of the chair in the epoch before `since`). None otherwise: later generations, a
    seeded chair, an unseated one. The window is bounded by the add, so no backlog from before the seat existed (the
    9-23 STOP WORK) can reach it."""
    start = open_seats(store).get(chair)
    if not since or start is None or start >= since:
        return None
    earlier = [t for t in (epoch_of(e) for e in store.bucket(("event", "spawn")) if _is_room(e) and _same(_m(e).get("chair"), chair))
               if t is not None and start <= t < since]
    return None if earlier else start


def is_mail_for(ev, chair, since, named_from):
    """`is_since`, plus the window from `named_from` for mail whose STORED `to` names the chair. Never a role or `room`:
    a role is stored as sent (`@ENG`) and resolved at read, so the window is directed mail only (oc g50 room:33195)."""
    return _mail_for_at(epoch_of(ev), _num(ev), lambda: any(_same(a, chair) for a in (ev.get("to") or [])), since, named_from)


def _mail_for_at(when, num, direct, since, named_from):
    """`is_mail_for` on an event's epoch, number and `direct()`: whether its STORED `to` holds the bare chair."""
    return _since_at(when, num, since) or (named_from is not None and direct() and _since_at(when, num, named_from))


def _keep_for(chair, since, named, done, below=False):
    """mail_where's pre-filter for an evicted (address, id, ts): not delivered, and inside (or, `below`, outside) the floor
    window `is_mail_for` applies. A group's address is a literal stored `to` entry, so the named window is the bare chair's
    group only, never a role's or `room`'s."""
    def keep(address, eid, ts):
        if eid in done:
            return False
        inside = _mail_for_at(_epoch_of_ts(ts) if ts is None or isinstance(ts, str) else None, _num({"id": eid}),
                              lambda: _same(address, chair), since, named)
        return inside != below
    return keep


def settle(store, log, chair, arc, seated_at):
    """Ack the chair's nudgeable mail that was already in the log from BEFORE its mail floor (`seated_at`, `mail_floor`), as
    `pre-seating`. Returns the ids settled.

    The nudge no longer depends on this (it reads the inbox's cutoff, oc#67); what it keeps is the record: history
    acked for the chair, so a later carry-over's `_owed` does not count it as mail."""
    stale = _stale(store, chair, seated_at)
    return deliver(store, log, chair, arc, stale, "pre-seating") if stale else []


def _stale(store, chair, seated_at):
    """The ids `settle` acks: the chair's addressed mail from before its floor, undelivered, not a carry's. Reads only."""
    if not seated_at or _unsealed(_carry_events(store), chair):
        return []
    carry = carry_of(store, chair)
    owned = (carry["ids"] | carry["late"]) if carry else set()
    twins = projections.twins(store) if carry else {}
    done = _delivered(store, chair)
    named, names = named_since(store, chair, seated_at), roomconfig.address_names(chair)
    # A carry-over's orders are the successor's to act on: never history (C1, surface 9).
    keep = None if carry else _keep_for(chair, seated_at, named, done, below=True)
    return [e["id"] for e in _mail_for(store, chair, names, keep)
            if _addressed_to(e, chair, names) and not _same(e.get("from"), chair) and e["id"] not in done and not delivered_elsewhere(e)
            and not is_mail_for(e, chair, seated_at, named) and logical_origin(e, twins=twins) not in owned]


# ---------------- THE CARRY-OVER: a relay seat's mail survives its move into its chair (C1/C2, oc `_396`) ----------------
#
#   carry_floor(store, X)                      -> the floor for `carry_from`: X's oldest unread mail, relay or room
#   seal(store, X, carry_from, sealed_at)      -> the logical ids X's first occupant owes: cc1 records them as `carry_over`
#   carry_of(store, X)                         -> the open carry-over {migration_id, generation, carry_from, ids, late}
#   abort(store, log, X, migration_id, root)   -> the carry-over undone on the relay side, once per migration
#
# Everything is read back from the log (carry_over, carry_over_late, carry_read, delivered, carry_over_consumed,
# migration_aborted, abort_replay), so a restart serves, counts and undoes exactly what it did before.
MIRROR_KIND = {"say": "report", "report": "report", "ask": "ask", "order": "spec", "correction": "correction"}
ENDED = ("carry_over_consumed", "migration_aborted")


def _events(store):
    """Every event (the rare paths: a seal, an abort, a carry's ack). Cached by the store until its next upsert."""
    return store.all_events()


# The kinds a carry-over reader asks for, and the events that can name a relay twin (a chair's mirror or a cockpit
# answer's copy is mail; an abort's replay is its own kind): the store's index serves each from its keys (store.py).
CARRY_KEYS = tuple(("event", k) for k in ("migration_started", "carry_over", "carry_over_late", "carry_over_consumed",
                                          "migration_aborted"))


def _carry_events(store):
    return store.bucket(*CARRY_KEYS, *SEAT_KEYS, ("event", "spawn"), ("event", "occupant_activated"))


def _twin_events(store):
    return store.bucket(("mail",), ("event", "abort_replay"))


def _m(e):
    return (e or {}).get("meta") or {}


def _is_room(e):
    return (e.get("source") or {}).get("type") == "room"


_base = projections.base_name


def _order(e):
    """Log order: `room:<rowid>` survives a restart; a seq does not."""
    n = (e.get("id") or "").partition("room:")[2]
    return int(n) if n.isdigit() else -1


def _chair_of(e):
    return _m(e).get("chair") or ((e.get("to") or [None])[0])


def _twins(events):
    """relay filename -> the room event it stands for: a chair's mirror (`relay_files`), a cockpit answer's copy
    (`relay_file`), an abort's replay (`mirrored`)."""
    idx = {}
    for e in events:
        if not _is_room(e):
            continue
        m = _m(e)
        for f in m.get("relay_files") or []:
            idx.setdefault(_base(f), e["id"])
        if m.get("relay_file"):
            idx.setdefault(_base(m["relay_file"]), e["id"])
        for f, origin in (m.get("mirrored") or {}).items():
            idx.setdefault(f, origin)
    return idx


def logical_origin(ev, store=None, twins=None):
    """One id for one message across its twins: a room event's own id (or, enqueued from a file, `meta.source_file`,
    that file's origin); a relay file that stands for a room event, that event's id; any other relay file, its name."""
    if twins is None:
        twins = projections.twins(store) if store is not None else {}
    if _is_room(ev):
        if not _m(ev).get("source_file"):
            return ev["id"]
        name = _base(_m(ev)["source_file"])
    else:
        name = _base((ev.get("source") or {}).get("path") or ev.get("id"))
    return twins.get(name, name)


def _times(ev):
    """A relay file's stamp and its disk mtime (Claude_Relay §3: mtime wins when they disagree); a room event's own."""
    got = [epoch_of(ev)] + ([] if _is_room(ev) else [epoch_of({"ts": (ev.get("source") or {}).get("mtime")})])
    return [t for t in got if t is not None]


def _carry_time(ev):
    """For `>= carry_from`: the LATER of stamp and mtime. A seat reads the clock, then writes, so a stamp can precede a
    `carry_from` its file follows; taking the later can only widen the carry."""
    t = _times(ev)
    return max(t) if t else None


def _reaches(ev, chair):
    return ev is not None and _is_room(ev) and not _same(ev.get("from"), chair) and _addressed_to(ev, chair)


def _twin_serves(ev, chair):
    """`_reaches`, or a room-wide event (`to: room`, a cockpit broadcast): served to every room chair, so its relay twin
    file is read for the chair and not delivered a second time."""
    return _reaches(ev, chair) or (ev is not None and _is_room(ev) and not _same(ev.get("from"), chair)
                                   and "room" in (ev.get("to") or []))


def _relay_read(events, chair):
    return {_base((e.get("source") or {}).get("path")) for e in events
            if (e.get("source") or {}).get("type") == "relay_file" and chair in (e.get("read_by") or [])}


def _boundary(events, chair):
    rows = [e for e in events if _is_room(e) and _m(e).get("event") in ("seat_added", "seat_removed")
            and _m(e).get("seat") == chair and _num(e) is not None]
    return max(rows, key=_num) if rows else None


def relay_lifetime(store, chair, arc, declaration, now):
    """Pin the selected incumbent's tenure, independent of the oldest owed directed mail."""
    since = _epoch_of_ts(declaration.get("declared_utc"))
    events = _events(store)
    boundary = _boundary(events, chair)
    removals = [epoch_of(e) for e in events if _is_room(e) and _m(e).get("event") == "seat_removed"
                and _m(e).get("seat") == chair]
    if not declaration.get("harness_id") or declaration.get("instance") != chair or declaration.get("arc") != arc:
        raise BridgeError("selected relay declaration must name harness_id, instance and arc")
    if since is None or since > now:
        raise BridgeError("selected relay declaration needs readable declared_utc no later than migration start")
    if (boundary and _m(boundary).get("event") == "seat_removed") or any(t is not None and since <= t for t in removals):
        raise BridgeError("selected relay declaration belongs to a removed chair lifetime")
    return {"since": since, "chair": chair, "arc": arc, "incarnation": boundary["id"] if boundary else None,
            "source": "relay_declaration", "harness_id": declaration["harness_id"], "declared_utc": declaration["declared_utc"]}


def broadcast_floor(events, chair, arc, lifetime=None):
    """The current registry incarnation's proven tenure, never its add or carry_from."""
    boundary = _boundary(events, chair)
    if boundary and _m(boundary).get("event") == "seat_removed":
        return None
    incarnation = boundary["id"] if boundary else None
    if lifetime and lifetime.get("chair") == chair and lifetime.get("arc") == arc \
            and lifetime.get("incarnation") == incarnation:
        since = lifetime.get("since")
        if isinstance(since, (int, float)) and lifetime.get("source") == "relay_declaration" \
                and lifetime.get("harness_id") and _epoch_of_ts(lifetime.get("declared_utc")) == since:
            return since
    spawns = [e for e in events if _is_room(e) and _m(e).get("event") == "spawn" and _m(e).get("chair") == chair
              and _num(e) is not None and (boundary is None or _num(e) > _num(boundary))]
    return epoch_of(min(spawns, key=_num)) if spawns else None


def broadcast_eligible(ev, floor):
    """Directed mail is unchanged; a relay broadcast must belong to proven recipient tenure."""
    return ev.get("to") != ["all"] or (floor is not None and _carry_time(ev) is not None and _carry_time(ev) >= floor)


def _owed(events, chair, arc, lifetime=None, done=None):
    """X's mail the bridge would hand it, from either side, not yet handed. Relay: unread files to X or to all, less the
    doorbell's notices and cockpit answers' copies (as `enqueue`). Room: events to X by name or role, less imported
    answers and any whose relay twin X has read. Room-WIDE mail is not X's: a vacant chair was addressed by nobody in
    particular, and its successor reads the room as it is (oc `_402` (b); trigger in the build report).
    `done`: the ids already delivered to X, by any via. A caller with a Store passes the registered `delivered` fold (an
    evicted ack is still in it); with none, the acks in `events` are read, as they always were."""
    floor = broadcast_floor(events, chair, arc, lifetime)
    answered, read = answer_relay_files(events), _relay_read(events, chair)
    if done is None:
        done = set()
        for e in events:
            if _m(e).get("event") == "delivered" and _m(e).get("chair") == chair:
                done.update(e.get("refs") or [])
    for e in events:
        if _is_room(e):
            m = _m(e)
            twins = {_base(f) for f in (m.get("relay_files") or [])} | ({_base(m["relay_file"])} if m.get("relay_file") else set())
            if e.get("kind") != "system" and _reaches(e, chair) and e["id"] not in done and not delivered_elsewhere(e) \
                    and not (twins & read):
                yield e
        elif _is_unread_for(e, chair, arc) and broadcast_eligible(e, floor) \
                and e.get("from") != "doorbell" and _source_file(e) not in answered:
            yield e


def carry_floor(store, chair, arc=None, lifetime=None):
    """The oldest mail X has not been handed, relay or room (oc `_402` (b): a floor from relay files alone leaves the owner's
    `/api/say` to a vacant X below it). -> epoch, or None. cc1's `start`: carry_from = min(now, this)."""
    owed = _owed(_events(store), chair, arc or config.ROOM_ARC, lifetime, done=_delivered(store, chair))
    ts = [min(_times(e)) for e in owed if _times(e)]
    return min(ts) if ts else None


def seal(store, chair, carry_from, sealed_at, arc=None, lifetime=None):
    """The migration-owned set at THIS instant: X's owed mail at or after `carry_from`, by logical origin. The relay
    cursor is what the scanner has put in the store, not a stamp: a file scanned after this is `carry_over_late`, so
    every file at or after `carry_from` is sealed, late or normal, never none (cxc S4). Store only, no I/O: cc1 calls
    it under the chair's lock in the commit that makes the occupant current. `sealed_at` is his record, not a filter."""
    events = _events(store)
    twins = _twins(events)
    owed = _owed(events, chair, arc or config.ROOM_ARC, lifetime, done=_delivered(store, chair))
    return sorted({logical_origin(e, twins=twins) for e in owed if (_carry_time(e) or float("-inf")) >= carry_from})


def _seals(events, chair):
    boundary = _boundary(events, chair)
    return sorted((e for e in events if _m(e).get("event") == "carry_over" and _same(_chair_of(e), chair)
                   and (boundary is None or (_m(boundary).get("event") == "seat_added" and _num(e) is not None
                                             and _num(e) > _num(boundary)))), key=_order)


def _carry(events, s):
    mid = s.get("migration_id")
    late = {i for e in events if _m(e).get("event") == "carry_over_late" and _m(e).get("migration_id") == mid
            for i in _m(e).get("ids") or []}
    return {"migration_id": mid, "generation": s.get("generation"), "carry_from": s.get("carry_from"),
            "ids": set(s.get("ids") or []), "late": late, "lifetime": s.get("lifetime")}


def _ended(events, mid, kinds=ENDED):
    return any(_m(e).get("event") in kinds and _m(e).get("migration_id") == mid for e in events)


def carry_of(store, chair):
    """The chair's OPEN carry-over, or None: its newest seal, until `carry_over_consumed` or `migration_aborted`."""
    events = _carry_events(store)
    s = _seals(events, chair)
    if not s or _ended(events, _m(s[-1]).get("migration_id")):
        return None
    return _carry(events, _m(s[-1]))


def _unsealed(events, chair):
    """A migration started for `chair` and not yet sealed or aborted. Its mail belongs to the carry, and until the seal
    names it, `enqueue` and `settle` leave it alone. The bridge pass takes no chair lock, and between `migration_started`
    and the seal a chair can look seated (an earlier occupant's row), so a pass there cut at that row's time and read
    the gap files unrecorded, as history or as fresh mail (rehearsals 324e9b90 and d34a5e49, cc2 _163/_167)."""
    boundary = _boundary(events, chair)
    started = [e for e in events if _m(e).get("event") == "migration_started" and _same(_chair_of(e), chair)
               and (boundary is None or (_m(boundary).get("event") == "seat_added" and _num(e) is not None
                                         and _num(e) > _num(boundary)))]
    if not started:
        return False
    mid = _m(max(started, key=_order)).get("migration_id")
    return not _ended(events, mid, ("carry_over", "migration_aborted"))


def _last_seal(events, chair):
    """The newest carry-over not aborted, open or consumed: a file stamped before its seal and scanned after is mail
    either way (late, or plain once the set is consumed), never history."""
    s = [x for x in _seals(events, chair) if not _ended(events, _m(x).get("migration_id"), ("migration_aborted",))]
    return _carry(events, _m(s[-1])) if s else None


def _applies(carry, generation):
    """A carry-over is served to the generation it was sealed to, never a later one (`target_generation`)."""
    return carry if carry and (generation is None or carry["generation"] in (None, generation)) else None


def _note(moves, result, ev, chair, relay_root, carry):
    """What `mark_read` did for an open carry-over, relative to the relay root: the abort's list, and nothing else."""
    if not carry or result not in ("moved", "marked"):
        return
    path = pathlib.Path((ev.get("source") or {}).get("path"))
    if result == "moved":
        moves["moved"].append(os.path.relpath(path.parent.parent / "read" / path.name, relay_root))
    else:
        moves["marked"].append(os.path.relpath(path.with_name(path.name + f".{chair}.read"), relay_root))


def _carry_pass(store, log, chair, arc, carry, moves):
    mid = carry["migration_id"]
    if moves["moved"] or moves["marked"]:
        db.record(log, store, frm="room", to=[chair], kind="system", arc=arc,
                  body=f"read {len(moves['moved']) + len(moves['marked'])} relay files for {chair} under its carry-over",
                  meta={"event": "carry_read", "chair": chair, "migration_id": mid, **moves})
    _consume(store, log, chair, arc)


def _handed(store, chair, mid, generation, vias=None):
    """origin -> how each item of the carry-over reached `generation`: the vias of its keyed acks. Read from the `delivered`
    fold, which holds the carry-over's acks whether or not their events are still in memory."""
    got = {}
    for gen, via, origins in projections.handed(store, chair, mid):
        if gen == generation and (vias is None or via in vias):
            for o in origins:
                got.setdefault(o, set()).add(via)
    return got


def _consume(store, log, chair, arc):
    """`carry_over_consumed` once every sealed and late item has an inbox read by the generation it was sealed to."""
    carry = carry_of(store, chair)
    if not carry:
        return None
    owned, read = carry["ids"] | carry["late"], _handed(store, chair, carry["migration_id"], carry["generation"], READ_VIAS)
    if not owned <= set(read):
        return None
    return db.record(log, store, frm="room", to=[chair], kind="system", arc=arc,
                     body=f"{chair}'s carry-over consumed: {len(owned)} item(s) read by generation {carry['generation']}",
                     meta={"event": "carry_over_consumed", "chair": chair, "migration_id": carry["migration_id"],
                           "generation": carry["generation"], "count": len(owned)})


def _mirror(relay_root, arc, chair, ev, origin):
    """Write one room-native item back to X's relay inbox, carrying its origin id so a later carry dedupes it."""
    d = _inside(relay_root, os.path.join(str(relay_root), arc))
    inbox = pathlib.Path(d) / "inbox"
    author = chair_of(str(ev.get("from") or "room"))
    for p in inbox.glob(f"from_{author}_to_{chair}_*.md"):          # an abort re-run after a crash: already written
        if f"relay-origin-id: {origin}\n" in p.read_text(encoding="utf-8", errors="replace"):
            return p.name
    text = ("---\n"
            f"relay-origin: {author}\n"
            f"relay-session: the room, replaying {origin} after {chair}'s migration was aborted\n"
            f"relay-written-at: {writes.stamp()}\n"
            f"relay-kind: {MIRROR_KIND.get(ev.get('kind'), 'report')}\n"
            f"relay-origin-id: {origin}\n"
            "---\n\n" + (ev.get("body") or "").strip() + "\n")
    path, _ = writes.publish(str(d), chair, text.encode("utf-8"), author=author)
    return os.path.basename(path)


def abort(store, log, chair, migration_id, relay_root, arc=None):
    """Undo a carry-over on the relay side (cxc S5), once per `migration_id`: a second call returns the first result.

    The sealed and late set is PARTITIONED first (cxc S5, oc `_402` (a)): an item the failed generation was handed is
    `delivered_to_failed_successor`, {origin, why} with why `delivered_not_acked` (read) or `nudged_not_read`, listed and
    never replayed; the rest is `undelivered` and goes back on the old surface: the directed files this carry-over moved
    go back to inbox\\, the broadcast markers it created are removed (never a marker it found), and a room-native item
    with no relay twin is mirrored out under its origin id. Nothing the carry-over did not record is touched."""
    arc = arc or config.ROOM_ARC
    events = _events(store)
    for e in events:
        if _m(e).get("event") == "abort_replay" and _m(e).get("migration_id") == migration_id:
            return dict({k: _m(e).get(k) for k in ("undelivered", "delivered_to_failed_successor", "moved_back",
                                                   "markers_removed", "mirrored")}, again=True)
    s = next((_m(e) for e in events if _m(e).get("event") == "carry_over" and _m(e).get("migration_id") == migration_id), None)
    if s is None:
        raise BridgeError(f"no carry-over was sealed under migration {migration_id}")
    carry = _carry(events, s)
    owned, handed = carry["ids"] | carry["late"], _handed(store, chair, migration_id, carry["generation"])
    failed = [{"origin": o, "why": "delivered_not_acked" if handed[o] & set(READ_VIAS) else "nudged_not_read"}
              for o in sorted(owned & set(handed))]
    undelivered = sorted(owned - set(handed))
    twins, by_id = _twins(events), {e["id"]: e for e in events}
    moved_back, markers, mirrored = [], [], {}
    if config.BRIDGE_ENABLED and relay_root:
        keep = {f["origin"] for f in failed}
        for e in events:
            m = _m(e)
            if m.get("event") != "carry_read" or m.get("migration_id") != migration_id:
                continue
            for rel in m.get("moved") or []:
                src = _inside(relay_root, os.path.join(str(relay_root), rel))
                dest = _inside(relay_root, src.parent.parent / "inbox" / src.name)
                if twins.get(src.name, src.name) not in keep and src.exists() and not dest.exists():
                    os.replace(src, dest)
                    moved_back.append(os.path.relpath(dest, relay_root))
            for rel in m.get("marked") or []:
                marker = _inside(relay_root, os.path.join(str(relay_root), rel))
                name = marker.name.rsplit(".", 2)[0]                      # <file>.md.<chair>.read -> <file>.md
                if twins.get(name, name) not in keep and marker.exists():
                    marker.unlink()
                    markers.append(rel)
        # A room event whose relay twin is addressed to X went back as that file (or never left); only one with none
        # is written out, so the old seat reads each message once.
        linked = {o for f, o in twins.items() if (FILE_RE.match(f) or [None, None, None])[2] == chair}
        for o in undelivered:
            ev = by_id.get(o)
            if ev is not None and _is_room(ev) and o not in linked:
                mirrored[_mirror(relay_root, arc, chair, ev, o)] = o
    out = {"undelivered": undelivered, "delivered_to_failed_successor": failed, "moved_back": moved_back,
           "markers_removed": markers, "mirrored": mirrored}
    db.record(log, store, frm="room", to=[chair], kind="system", arc=arc,
              body=f"{chair}'s carry-over undone: {len(undelivered)} back on the relay side, {len(failed)} to reconcile",
              meta=dict({"event": "abort_replay", "chair": chair, "migration_id": migration_id}, **out))
    return dict(out, again=False)


WAKE_FYI_HOLD_S = 30                       # FYI-only mail waits until its oldest item is this old (oc note room:130691)
URGENT_KINDS = ("ask", "answer", "order", "correction")   # these, and anything from jake, wake an idle chair at once


def urgent(ev):
    return ev.get("kind") in URGENT_KINDS or ev.get("from") == "jake"


def waiting_mail(store, chair, since, generation, mode):
    """{id: event} of the mail a wake could announce to `chair`: its unread, still-unconfirmed mail addressed to it by name or
    held role. Dormant: a chair's mail waits for Live, so only the owner's counts. Read-only, for the wake_held instrument; it
    restates the Waker's own scan (Waker.pass_ stays untouched, orch 581630), so a change to one is a change to the other."""
    names = roomconfig.address_names(chair)
    return {e["id"]: e for e in unread(store, chair, since, generation, waiting=True) if _wakes(e, chair, names)
            and (mode != "dormant" or e.get("from") == "jake")}


class Waker:
    """One wake per batch of new mail per chair, typed into its pane. What it announced is remembered in
    the room log (each `woke` event's refs), so a daemon restart never announces the same mail twice.

    Bundled (owner room:130514): urgent mail wakes an idle chair on the next pass and the wake counts everything new. FYI
    mail alone is held until its oldest item is WAKE_FYI_HOLD_S old, so one wake covers the FYIs of that window."""

    def __init__(self, inject, clock=time.time, payload=None, sent=None, mode=None):
        self.inject = inject
        self.clock = clock
        self.mode = mode or (lambda: "live")      # the room's mode (mode.py): Dormant wakes only for the owner's mail
        # Both vendors get the batch in the typed wake; only Codex records the turn it rode in via sent(...).
        self.payload, self.sent = payload, sent
        self._announced = {}
        self._checked = {}
        self.outcome = {}         # chair -> why the last pass typed nothing (or "typed"); read-only evidence for the prev wake row
        self._lock = threading.Lock()

    def pass_(self, store, log, chair, arc, idle, since, generation=None, session=None):
        """Announce new mail to `chair` if `idle`. A busy chair is skipped WITHOUT remembering the mail,
        so it is announced the first pass the chair is idle.

        It counts `unread()`: mail from the chair's mail floor on that the chair has not been handed, so a
        wake never announces the arc's backlog from before the chair was spawned, nor mail it has already
        read. `since` is required so no caller can leave the cutoff off by accident."""
        if not idle:
            self._checked.pop(chair, None)
            self.outcome[chair] = "not_idle"
            return None
        cfg = roomconfig.current()
        addresses = mail_addresses(chair, cfg, include_room=True)
        mode = self.mode()
        # Sample before unread: mail arriving during the scan changes the next pass's token.
        token = (arc, since, generation, mode,
                 store.key_revision(*(("mail_to", arc, address) for address in addresses)),
                 store.key_revision(("mail",)) if any(roomconfig.ROLE_ADDRESS.fullmatch(a) and role_arc(a[1:], arc) == "*"
                                                    for a in addresses) else 0,
                 store.key_revision(*CARRY_KEYS, ("event", "abort_replay")),
                 store.key_revision(*SEAT_KEYS, ("event", "spawn"), ("event", "seat_roles")))
        # An unchanged token skips the scan, until held FYI mail comes due.
        prior = self._checked.get(chair)
        if prior and prior[0] == token and prior[1] is cfg and (prior[2] is None or self.clock() < prior[2]):
            self.outcome[chair] = "unchanged_token"
            return None
        # unread() already drops what was READ (READ_VIAS), and a batch's mail only once its ack came, so mail whose
        # batch never landed still wakes the chair once it is idle (oc g33 room:21325, on the owner's word).
        names = roomconfig.address_names(chair)
        mail = {e["id"]: e for e in unread(store, chair, since, generation, waiting=True) if _wakes(e, chair, names)
                and (mode != "dormant" or e.get("from") == "jake")}      # Dormant: a chair's mail waits for Live
        # What earlier wakes announced, read back from their own `woke` events, so a daemon restart
        # never announces the same mail twice.
        woken = projections.woken(store, chair)
        with self._lock:
            new = set(mail) - self._announced.setdefault(chair, set()) - woken
            if not new:
                self._checked[chair] = (token, cfg, None)
                self.outcome[chair] = "no_new_mail"
                return None
            # Held mail is not remembered as announced, so a restart or a busy spell loses none of it. An event with no
            # readable ts counts as already due.
            if not any(urgent(mail[i]) for i in new):
                due = min(epoch_of(mail[i]) or 0 for i in new) + WAKE_FYI_HOLD_S
                if self.clock() < due:
                    self._checked[chair] = (token, cfg, due)
                    self.outcome[chair] = "fyi_held"
                    return None
            batch = self.payload(store, log, chair, arc, since, generation, session) if self.payload else None
            wake = wake_text(len(new), batch["text"] if batch else None)
            echo = self.inject(chair, wake)
            if batch and batch["turn_ack"] and wake != WAKE_LINE.format(n=len(new)) and self.sent:
                self.sent(store, log, chair, arc, generation, session, batch["batch_id"], echo)
            self._announced[chair] |= new
        self.outcome[chair] = "typed"
        # `woke`, never `delivered`: `delivered` is the contract's ack (cc1's), and a wake typed into a
        # busy chair only queues until the turn ends, so it must not count as the order reaching it.
        inj = echo.get("inj") if isinstance(echo, dict) else None       # the typed line's inject event (oc#96 slice 2)
        db.record(log, store, frm="room", to=[chair], kind="system", arc=arc, refs=sorted(new),
                  body=f"woke {chair} for {len(new)} new",
                  meta={"event": "woke", "chair": chair, **({"inj": inj} if inj else {})})
        self._checked[chair] = (token, cfg, None)
        return echo
