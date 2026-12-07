"""The ledger_* room tools (orch#155, owner room:657815/658008/658110): six compact reads and two versioned writes over the DB
phase ledger. The `phase` tool is unchanged. Reads are open to any seat; every write goes through Room._ledger_writer, the one
OC gate the phase tool uses, reads the ledger version ONCE, makes ONE mutation and, if the ledger moved meanwhile, refuses by
name and writes nothing (no retry). Projections live in ledger_tools.py.
"""
import secrets

from . import ledger, ledger_tools
from .phases import UPDATE_KEYS, PhaseError

PAGE = {"limit": {"type": "integer"}, "after": {"type": "string"}}
WRITE = {"evidence": {"type": "string"}, "authority": {"type": "array", "items": {"type": "string"}},
         "expected_version": {"type": "integer"}}
FIELDS = {"name": {"type": "string"}, "description": {"type": "string"}, "acceptance": {"type": "string"},
          "board_keys": {"type": "array", "items": {"type": "string"}}}
READ_NOTE = "Each page returns the ledger version and cursor; a page sequence is not a snapshot, so restart if the version changed."
SCHEMAS = {
    "ledger_open": {"description": "Every open ledger item across phases (phase, item_id, name, acceptance, board_keys), paged "
                                   "with total/shown/next, plus counts. Names clip at 70 B, acceptance at 160 B; ledger_item has the "
                                   "full text. " + READ_NOTE, "properties": dict(PAGE), "required": []},
    "ledger_phase": {"description": "Every item in one phase, open, deferred and checked, each row showing its state (ledger_open's row shape), "
                                    "paged with total/shown/next (default and max 50), plus that phase's counts and whether it passed. " + READ_NOTE,
                     "properties": dict(PAGE, phase={"type": "integer"}), "required": ["phase"]},
    "ledger_item": {"description": "One item in full: unclipped name, description and acceptance, board keys, state, its live "
                                   "evidence record and its last ten rulings. " + READ_NOTE,
                    "properties": {"item": {"type": "string"}}, "required": ["item"]},
    "ledger_history": {"description": "Ledger rulings oldest first, filtered by item and/or phase, paged by `after` (the last "
                                      "`pos` returned, a positive integer: a ruling's place in the whole history) and `limit` "
                                      "(default 20, max 100). `cursor` is the event id and is not unique. " + READ_NOTE,
                       "properties": {"item": {"type": "string"}, "phase": {"type": "integer"}, "after": {"type": "integer"},
                                      "limit": {"type": "integer"}}, "required": []},
    "ledger_unhomed": {"description": "Advisory gaps, paged by key. kind board (default): every open board row with no ledger "
                                      "item. kind landings: landings since the caller's handoff window (or `since`, a room id) "
                                      "with no ledger home, plus file-only landings. kind pending (a predecessor's reconcile): the window's "
                                      "landings no ledger update has dealt with, homed or not; `blocking` counts the keyed "
                                      "ones, keyless rows are listed and never block. " + READ_NOTE,
                       "properties": dict(PAGE, kind={"type": "string", "enum": ["board", "landings", "pending"]}, since={"type": "integer"}),
                       "required": []},
    "ledger_query": {"description": "Ledger rows filtered on any field: phase_id, item_id and state (one value or a list), board_key, "
                                    "and text (case-insensitive, over `in` = name, description, acceptance, home, trigger). `fields` "
                                    "picks columns (item_id phase_id ordinal name description acceptance board_keys state home trigger "
                                    "row_version revision); `full` unclips name and acceptance. Paged by limit (15, max 50) and `after`; "
                                    "counts cover the whole filtered set by state. " + READ_NOTE,
                     "properties": {"phase_id": {"type": ["integer", "array"], "items": {"type": "integer"}},
                                    "item_id": {"type": ["string", "array"], "items": {"type": "string"}},
                                    "state": {"type": ["string", "array"], "items": {"type": "string"}},
                                    "board_key": {"type": "string"}, "text": {"type": "string"},
                                    "in": {"type": "array", "items": {"type": "string"}}, "fields": {"type": "array", "items": {"type": "string"}},
                                    "full": {"type": "boolean"}, **PAGE}, "required": []},
    "ledger_update": {"description": "Set any of name, description, acceptance, board_keys, phase_id, state (open|checked|deferred), home "
                                     "and trigger on one item, as one unit (the current OC, or its predecessor during an open handoff "
                                     "reconcile). expected_row_version (from ledger_query/ledger_item) is required: a row that moved "
                                     "refuses by name and writes nothing. checked needs this call's evidence and authority; deferred "
                                     "needs home and trigger; open or checked clears them. Changing acceptance or phase_id on a checked "
                                     "or deferred row requires evidence_effect=invalidate (back to open) or keep (state stays, this "
                                     "call's evidence is the new claim). An explicit state wins over evidence_effect.",
                      "properties": {"item": {"type": "string"}, "expected_row_version": {"type": "integer"},
                                     "evidence": {"type": "string"}, "authority": {"type": "array", "items": {"type": "string"}},
                                     "evidence_effect": {"type": "string", "enum": ["invalidate", "keep"]}, "state": {"type": "string"},
                                     "home": {"type": "string"}, "trigger": {"type": "string"}, "phase_id": {"type": "integer"}, **FIELDS},
                      "required": ["item", "expected_row_version", "evidence", "authority"]},
    "ledger_add": {"description": "Add one item to a phase (the current OC, or its predecessor during an open handoff reconcile); "
                                  "the room picks the next item id for the phase. "
                                  "One versioned attempt, evidence and authority required, refused by name if the ledger moved.",
                   "properties": dict(WRITE, phase={"type": "integer"}, **FIELDS),
                   "required": ["phase", "name", "description", "acceptance", "board_keys", "evidence", "authority"]},
}


def call(room, name, who, a):
    service = room.phase_ledger
    if not service.db_enabled:
        raise PhaseError(f"needs the DB ledger; project {service.project} serves its file ({service.error})")
    if name in WRITES:
        return WRITES[name](room, who, service, a)
    return READS[name](room, who, service, a)


def _open(room, who, service, a):
    return ledger_tools.opened(service.read(), a.get("limit"), a.get("after"))


def _phase(room, who, service, a):
    return ledger_tools.phase(service.read(), a.get("phase"), a.get("limit"), a.get("after"))


def _item(room, who, service, a):
    return ledger_tools.item(service.read(), a.get("item"))


def _history(room, who, service, a):
    return ledger_tools.history(service.read(), a.get("item"), a.get("phase"), a.get("after"), a.get("limit"))


def _unhomed(room, who, service, a):
    kind = a.get("kind", "board")
    since = a.get("since")
    window = None
    if kind in ("landings", "pending"):
        if since is not None:
            if type(since) is not int or not 0 <= since <= room.log.head():
                raise PhaseError("since must be a room id between 0 and the log head")
            window = {"since": since, "gen": None, "basis": "caller since"}
        else:
            window = ledger.window_start(room.store, getattr(who, "chair", who), getattr(who, "generation", None))
    elif since is not None:
        raise PhaseError("since belongs to kind landings or pending")
    result = ledger.phase_snapshot(room.store, service.arc, phase_service=service, window=window)
    cutoff = None
    if kind == "pending" and getattr(who, "role", None) == "prev" and since is None:     # a predecessor's window ends at its promotion
        cutoff = room.occupancy.reconcile_cutoff(who.chair, who.generation)
    return ledger_tools.unhomed(result, kind, a.get("after"), a.get("limit"), cutoff)


def _write(room, who, service, a, build, run):
    """The one write shape: gate, read the version once, ONE mutation; a moved ledger refuses by name and writes nothing."""
    with room._ledger_writer(who) as (chair, generation):
        data = service.read()
        version = data["view"]["version"]
        expected = a.get("expected_version", version)
        if type(expected) is not int:
            raise PhaseError("expected_version requires an integer")
        args = dict(build(), request_id="lc-" + secrets.token_hex(8), expected_version=expected,
                    evidence=a.get("evidence"), authority=a.get("authority"))
        try:
            return run(chair, generation, args)
        except PhaseError as error:
            if not str(error).startswith("stale expected_version"):
                raise
            now = service.read()["view"]["version"]
            raise PhaseError(f"the ledger moved: it is at version {now} and you sent {expected}; nothing was written; "
                             "re-read and call again") from None


def _add(room, who, service, a):
    fields = {k: a.get(k) for k in ("name", "description", "acceptance", "board_keys")}
    return _write(room, who, service, a, lambda: {"op": "add_item", "phase_id": a.get("phase"), "fields": fields},
                  lambda chair, generation, args: service.add_next(chair, generation, args))


def _query(room, who, service, a):
    return ledger_tools.query(service.read(), a)


def _update(room, who, service, a):
    item_id = ledger_tools.item_of(a.get("item"))
    change = {k: a[k] for k in UPDATE_KEYS if k in a}
    return dict(_write(room, who, service, a, lambda: {
        "op": "update", "item_id": item_id, "set": change, "evidence_effect": a.get("evidence_effect"),
        "expected_row_version": a.get("expected_row_version")},
        lambda chair, generation, args: service.mutate(chair, generation, args)), item=item_id)


READS = {"ledger_open": _open, "ledger_phase": _phase, "ledger_item": _item, "ledger_history": _history,
         "ledger_unhomed": _unhomed, "ledger_query": _query}
WRITES = {"ledger_add": _add, "ledger_update": _update}
