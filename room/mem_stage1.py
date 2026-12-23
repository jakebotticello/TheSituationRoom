"""mem_stage1.py v1.1: bounded, content-free sizing of explicitly selected daemon data.

Bytes are first-root attribution among these roots only. They overlap Store accounting;
this is neither a coherent heap snapshot nor a reconciliation of an older private reading.
"""
import collections
import datetime
import inspect
import queue
import sys
import threading
import time
import types

from . import activity, adapter, anchor, batches, codeboard_activity, codeboard_index, codeboard_languages, codex, fable, jsonstore, projections, transcript
from .mcp import Room
from .store import Store, _Subscriber

SECONDS, OBJECTS, EDGES, DEPTH, LOCK_SECONDS = 5.0, 250_000, 250_000, 64, 0.010
_READ_LOCK = threading.Lock()
_LOCK_TYPES = (type(_READ_LOCK), type(threading.RLock()))
_MISSING = object()
_CONTAINERS = (dict, collections.OrderedDict, list, tuple, set, frozenset, collections.deque)
_SCALARS = (str, bytes, bytearray, int, float, bool, type(None))
_ROOT_NAMES = (
    "claude_transcripts_files", "claude_transcripts_locks", "codex_transcripts_files", "codex_transcripts_locks",
    "json_cache", "json_update_locks", "lazy_folds", "activity_rings", "activity_tails", "activity_codex",
    "store__cached", "store_roster", "store_board", "store_desk", "store_tests", "store_tests_by_arc",
    "store_usage", "store_reviews", "store_reviews_by_arc", "store_phases", "sse_queues", "fable_queue",
    "fleet_changes", "lsp_replies",
    "codeboard_map_cache", "codeboard_presence", "lsp_slots",
)
_FIELDS = (
    (batches._Claims, ("by_chair", "first")),
    (batches._Bound, ("turn",)),
    (batches._Receipts, ("stages", "seen", "keys")),
    (batches._Newest, ("meta",)),
    (batches._Closed, ("words", "odd")),
    (projections._Settled, ("by_chair",)),
    (projections._Twins, ("names",)),
    (activity._Tail, ("partial", "last_text")),
    (codex.CodexChair, ("_changes", "_dropped")),
    (codeboard_languages._Slot, ("failure", "users", "used", "starting")),
)
_FIELD_OWNERS = (Room, Store, anchor.Anchor, transcript.TranscriptTailer, activity.Activity,
                 codex.Fleet, projections.Fold, fable.Fable, codeboard_languages.LanguageServices,
                 codeboard_index.MapIndex, codeboard_activity.Activity, codeboard_languages.Server, queue.Queue, _Subscriber,
                 *(kind for kind, _ in _FIELDS))


def _exact(value, kinds):
    # Identity comparison also avoids a hostile metaclass's equality/hash hooks.
    return any(type(value) is kind for kind in kinds)


def _field(owner, name):
    """Only fixed, source-named fields; never invoke properties or custom attribute hooks."""
    # inspect.getattr_static itself compares MRO types. Admit only our known classes
    # before entering it, so even that internal comparison cannot call an unknown metaclass.
    if owner is not jsonstore and not _exact(owner, _FIELD_OWNERS):
        return _MISSING
    value = inspect.getattr_static(owner, name, _MISSING)
    if _exact(value, (property, types.MemberDescriptorType, types.GetSetDescriptorType)):
        return _MISSING
    return value


class _Stop(Exception):
    pass


class _Budget:
    def __init__(self):
        self.start = time.monotonic()
        # id -> object, each id in one of the two: walked, or only pinned so far. Holding the object keeps its id unique.
        self.pins, self.walked, self.edges = {}, {}, 0

    def step(self, row, lock_until=None):
        now = time.monotonic()
        flag = ("deadline" if now - self.start >= SECONDS else
                "edge_limit" if self.edges >= EDGES else
                "lock_budget" if lock_until is not None and now >= lock_until else None)
        if flag:
            _flag(row, flag)
            raise _Stop
        self.edges += 1

    def _admit(self, row):
        if len(self.pins) + len(self.walked) >= OBJECTS:
            _flag(row, "object_limit")
            raise _Stop

    def pin(self, value, row):
        identity = id(value)
        if identity in self.pins or identity in self.walked:
            return
        self._admit(row)
        # Keeping the object, not just its id, prevents id reuse while another root is read.
        self.pins[identity] = value

    def walk(self, value, row, lock_until=None, depth=0, shell=False):
        self.step(row, lock_until)
        if value is _MISSING:
            _flag(row, "missing")
            return
        identity = id(value)
        if identity in self.walked:
            return
        if self.pins.pop(identity, _MISSING) is _MISSING:
            self._admit(row)
        self.walked[identity] = value
        row["visited"] += 1
        fields = None
        if _exact(value, (*_CONTAINERS, *_SCALARS)):
            row["unique_bytes"] += sys.getsizeof(value)
        else:
            fields = next((names for kind, names in _FIELDS if type(value) is kind), None)
            if fields is None:
                _flag(row, "opaque")
                return
            row["unique_bytes"] += object.__sizeof__(value)
        if shell or _exact(value, _SCALARS):
            return
        if depth >= DEPTH:
            _flag(row, "depth_limit")
            return
        if _exact(value, (dict, collections.OrderedDict)):
            # OrderedDict permits instance attributes; bypass an instance-shadowed items hook.
            items = dict.items(value) if type(value) is dict else collections.OrderedDict.items(value)
            for key, item in items:
                self.walk(key, row, lock_until, depth + 1)
                self.walk(item, row, lock_until, depth + 1)
        elif _exact(value, _CONTAINERS):
            for item in value:
                self.walk(item, row, lock_until, depth + 1)
        else:
            for name in fields:
                self.step(row, lock_until)
                self.walk(_field(value, name), row, lock_until, depth + 1)


def _flag(row, flag):
    row["complete"] = False
    if flag not in row["flags"]:
        row["flags"].append(flag)


class _Reader:
    def __init__(self, budget):
        self.budget, self.rows = budget, []

    def row(self, name):
        row = {"name": name, "entries": 0, "shallow_bytes": 0, "unique_bytes": 0,
               "visited": 0, "complete": True, "flags": []}
        self.rows.append(row)
        return row

    def locked(self, row, lock, fn):
        self.budget.step(row)
        if lock is _MISSING or lock is None:
            _flag(row, "missing_lock")
            return
        # Only standard locks discovered through the fixed field map are used.
        if not _exact(lock, _LOCK_TYPES):
            _flag(row, "opaque_lock")
            return
        if not lock.acquire(blocking=False):
            _flag(row, "busy")
            return
        try:
            fn(time.monotonic() + LOCK_SECONDS)
        except RuntimeError:
            _flag(row, "changed")
        except _Stop:
            pass
        finally:
            lock.release()

    def value(self, row, value, until, shell=False):
        self.budget.step(row, until)
        if _exact(value, (*_CONTAINERS, *_SCALARS)):
            row["entries"] += len(value) if _exact(value, _CONTAINERS) else 1
            row["shallow_bytes"] += sys.getsizeof(value)
        self.budget.walk(value, row, until, shell=shell)

    def field(self, name, owner, field, lock, shell=False):
        row = self.row(name)
        self.locked(row, lock, lambda until: self.value(row, _field(owner, field), until, shell))

    def queue(self, row, value):
        self.budget.step(row)
        if not _exact(value, (queue.Queue, _Subscriber)):
            _flag(row, "missing" if value is _MISSING else "opaque")
            return
        self.locked(row, _field(value, "mutex"),
                    lambda until: self.value(row, _field(value, "queue"), until))

    def discover(self, row, owner, field, lock):
        """Bounded reference list; release the owner lock before entering any child owner."""
        found = []

        def collect(until):
            items = _field(owner, field)
            if type(items) is not list and type(items) is not dict:
                _flag(row, "missing" if items is _MISSING else "opaque")
                return
            for item in items.values() if type(items) is dict else items:
                self.budget.step(row, until)
                self.budget.pin(item, row)
                found.append(item)
        self.locked(row, lock, collect)
        return found


def read(room, fleet, languages, *, overview=None, presence=None):
    """A single bounded pass. No caller-supplied roots, limits, paths, content or loaders."""
    budget = _Budget()
    reader = _Reader(budget)
    out = {"schema": 1, "boot_id": _field(_field(room, "store"), "boot_id"),
           "sampled_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
           "limits": {"seconds": SECONDS, "objects": OBJECTS, "edges": EDGES,
                      "depth": DEPTH, "owner_lock_ms": int(LOCK_SECONDS * 1000)},
           "lower_bound": True, "coherent_snapshot": False,
           "attribution": "first root among selected roots only",
           "shared_with_store_unknown": True, "historical_residual_reconciled": False,
           "named_instance_dict_shells_excluded": True, "expected_roots": len(_ROOT_NAMES),
           "json_values_excluded": True, "roots": reader.rows,
           "fleet": {"started_count": 0, "terminal_count": 0, "patch_items": 0,
                     "counts_complete": False}}
    if type(out["boot_id"]) is not str:
        out["boot_id"] = None
    if not _READ_LOCK.acquire(blocking=False):
        row = reader.row("probe")
        _flag(row, "busy")
        out.update(complete=False, elapsed_ms=0, traversed=0)
        return out
    try:
        store = _field(room, "store")
        store_lock = _field(store, "lock")
        for name, tailer in (("claude_transcripts", adapter.ClaudeAdapter.TAILER),
                             ("codex_transcripts", codex.CodexAdapter.TAILER)):
            for field in ("_files", "_locks"):
                reader.field(name + field, tailer, field, _field(tailer, "_guard"))
        for field in ("_cache", "_update_locks"):
            # Shell and len ONLY: never enter even one cached key/value or auth registry.
            row = reader.row("json" + field)
            reader.locked(row, jsonstore._lock,
                          lambda until, field=field, row=row:
                          reader.value(row, _field(jsonstore, field), until, shell=True))
        row = reader.row("lazy_folds")
        def folds(until):
            values = _field(store, "folds")
            if type(values) is not dict:
                _flag(row, "missing")
                return
            row["entries"] = len(values)
            for fold in values.values():
                budget.step(row, until)
                if type(fold) is projections.Fold:
                    reader.value(row, _field(fold, "state"), until)
                else:
                    _flag(row, "opaque")
        reader.locked(row, store_lock, folds)
        act = _field(_field(room, "anchor_service"), "activity")
        for field in ("_rings", "_tails", "_codex"):
            reader.field("activity" + field, act, field, _field(act, "_lock"))
        for field in ("_cached", "roster", "board", "desk", "tests", "tests_by_arc",
                      "usage", "reviews", "reviews_by_arc", "phases"):
            reader.field("store_" + field, store, field, store_lock)
        row = reader.row("sse_queues")
        for subscriber in reader.discover(row, store, "_subs", store_lock):
            reader.queue(row, subscriber)
        row = reader.row("fable_queue")
        reader.queue(row, _field(_field(room, "fable"), "work"))
        row = reader.row("fleet_changes")
        selected = []
        def chairs(until):
            started = _field(fleet, "started")
            if type(started) is not list:
                _flag(row, "missing")
                return
            out["fleet"]["started_count"] = len(started)
            for chair in started:
                budget.step(row, until)
                budget.pin(chair, row)
                if type(chair) is not codex.CodexChair:
                    _flag(row, "opaque")
                    continue
                state = _field(chair, "state")
                if type(state) is str and state in ("gone", "failed"):
                    out["fleet"]["terminal_count"] += 1
                changes = _field(chair, "_changes")
                if type(changes) is dict:
                    out["fleet"]["patch_items"] += len(changes)
                selected.append(chair)
            out["fleet"]["counts_complete"] = row["complete"]
        reader.locked(row, _field(fleet, "_lock"), chairs)
        # Count the small held-state fields before sizing patches; patch writers do not
        # share Fleet's lock, so their traversal is explicitly non-atomic either way.
        for chair in selected:
            try:
                reader.value(row, chair, None)
            except RuntimeError:        # its dicts were resized under the walk; the other chairs and roots are still read
                _flag(row, "changed")
        row = reader.row("lsp_replies")
        for slot in reader.discover(row, languages, "_slots", _field(languages, "_lock")):
            budget.step(row)
            server = _field(slot, "server")
            if server is not None and server is not _MISSING:
                reader.queue(row, _field(server, "_replies"))
        # Appended after every existing root: earlier first-root attribution stays in the same order.
        reader.field("codeboard_map_cache", overview, "_cache", _field(overview, "_lock"))
        reader.field("codeboard_presence", presence, "_present", _field(presence, "_lock"))
        reader.field("lsp_slots", languages, "_slots", _field(languages, "_lock"))
    except _Stop:
        pass
    except RuntimeError:
        _flag(reader.rows[-1], "changed")
    finally:
        out["traversed"] = budget.edges
        out["attempted_roots"] = len(reader.rows)
        reached = {row["name"] for row in reader.rows}
        for name in _ROOT_NAMES:
            if name not in reached:
                _flag(reader.row(name), "not_reached")
        out["complete"] = all(row["complete"] for row in reader.rows)
        budget.pins.clear()
        budget.walked.clear()
        _READ_LOCK.release()
        out["elapsed_ms"] = round((time.monotonic() - budget.start) * 1000, 3)
    return out
