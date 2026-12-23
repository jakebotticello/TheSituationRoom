"""Event-backed phase definitions, rulings and compatible generated exports.

SQL rows are disposable projections. An import keeps its original source and each
later ruling keeps the exact attributed record; historical reads replay both.
"""
import copy
import hashlib
import json
import pathlib
import re
import secrets
import sqlite3
import subprocess
import threading

from . import db
from .store import utc_now

IMPORT_COMMIT = "a878df90056b120f42c4805b5ed24154847b016a"
MD_CAP = 20480
PHASE_NUM = r"(?:0|[1-9][0-9]*)"
ITEM_ID = re.compile(r"P" + PHASE_NUM + r"-[1-9][0-9]*(?:[a-z])?")
DB_AUTHORITY_LINE = "Generated from this room's database ledger. Change it only through the phase tool; never hand-edit this file."
BOARD_KEY = re.compile(r"[a-z][a-z0-9_]*#[1-9][0-9]*")
CLOSE_SUFFIX = "#close"
SQLITE_ROWID_MAX = 2**63 - 1             # a larger ref cannot be bound to the rowid lookup
DERIVED_SUFFIX = re.compile(r"#derived[0-9]+$")
UNCUT = ("this ledger has not had its cutover; run the cutover first: phase op=cutover with dispositions ([] when no phase's "
         "status changes) before any other write")
CUTOVER_PHASE = -1                       # the cutover ruling's phase_id column: marker metadata, never a selectable phase
VIEW_ONLY = ("version", "cursor", "export", "held", "cutover")       # the view's keys that are not the compatible phases.json
OPS = ("show", "history", "import", "add_phase", "remove_phase", "renumber", "add_item", "update", "hold", "cutover", "render",
       "add_milestone", "close_milestone")
# P53-1 (owner room:1457413): a milestone is a contiguous run of phases, from its `from_phase` up to the next milestone's. The list lives in the
# checkpoint state (not a table) and the view carries `milestones` only once one is stored; a room with none has the implicit open M1 below.
MILESTONE_OPS = ("add_milestone", "close_milestone")
IMPLICIT_M1 = {"id": 1, "name": "Milestone 1", "from_phase": 0, "closed": False}
# The six item and phase rulings the ledger no longer takes: their history still folds, and the refusal says where each went.
_ITEM_OP = "set the item's state, wording, home or trigger with update (ledger_update)"
RETIRED = {op: _ITEM_OP for op in ("amend", "check", "defer", "undefer")}
RETIRED.update({op: "a phase passes by itself when every row is checked or deferred and it is not held; hold (phase_id, held) keeps one open"
                for op in ("pass", "reopen")})
UPDATE_KEYS = frozenset({"name", "description", "acceptance", "board_keys", "phase_id", "state", "home", "trigger"})


class PhaseError(ValueError):
    """The ledger refuses this operation, by name."""

    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _state(query, arc):
    rows = query("SELECT version,last_rowid,state_json FROM projection_checkpoints WHERE name=?", ("phase:" + arc,))
    if not rows:
        raise PhaseError("phase import is absent; current OC must import the reviewed source")
    version, cursor, state = rows[0]
    return version, cursor, json.loads(state)


def _ruling(c, arc, rowid, ordinal, kind, phase, item, revision, record):
    c.execute("INSERT INTO phase_rulings VALUES (?,?,?,?,?,?,?,?)",
              (arc, rowid, ordinal, kind, phase, item, revision, encoded(record)))


def fold_sql(c, ev, rowid):
    """One event's projection, called only inside Log's transaction or a historical replay."""
    meta, arc = ev["meta"], ev["arc"]
    kind = meta["event"]
    if kind == "phase_import":
        payload = meta["payload"]
        source = payload["ledger"]
        state = {"base": {k: v for k, v in source.items() if k not in ("phases", "observed", "passed", "milestones")},
                 "source": payload["source"], "export": {"status": "pending"}}
        state["base"].update(payload.get("wording", {}))
        if "milestones" in source:        # an exported ledger carries its milestones back in; they live beside holds and cutover, not in base
            state["milestones"] = source["milestones"]
        mapped = {(m["phase"], m["ordinal"]): m for m in payload["mapping"]}
        acceptance_ids = {}
        for ordinal, phase in enumerate(source["phases"]):
            c.execute("INSERT INTO phase_defs VALUES (?,?,?,?)", (arc, phase["id"], ordinal,
                      encoded({k: v for k, v in phase.items() if k != "observations"})))
            for i, item in enumerate(phase["observations"]):
                m = mapped[(phase["id"], i)]
                c.execute("INSERT INTO phase_items VALUES (?,?,?,?,?,?,?,?)",
                          (arc, m["item_id"], phase["id"], i, 1, encoded(item), encoded(m["board_keys"]), m["spec_part"]))
                acceptance_ids[(phase["id"], item["acceptance"])] = m["item_id"]
        i = 0
        for rule_kind, field in (("pass", "passed"), ("check", "observed")):
            for record in source[field]:
                item = acceptance_ids.get((record["phase"], record.get("observation"))) if field == "observed" else None
                _ruling(c, arc, rowid, i, "defer" if record.get("deferred") else rule_kind,
                        record["phase"], item, 1 if item else None, record)
                i += 1
        c.execute("INSERT INTO projection_checkpoints VALUES (?,?,?,?)", ("phase:" + arc, 1, rowid, encoded(state)))
        return
    version, _, state = _state(lambda sql, args: c.execute(sql, args).fetchall(), arc)
    if kind == "phase_export":
        state["export"] = meta["export"]
    else:
        payload, op = meta["payload"], meta["op"]
        record = payload["record"]
        item, phase_id = payload.get("item_id"), payload["phase_id"]
        revision = payload.get("revision")
        if op == "add_phase":
            c.execute("UPDATE phase_defs SET ordinal=ordinal+1 WHERE arc=? AND ordinal>=?", (arc, payload["ordinal"]))      # a no-op for an append, which is every event before the backfill
            c.execute("INSERT INTO phase_defs VALUES (?,?,?,?)", (arc, phase_id, payload["ordinal"], encoded(payload["fields"])))
        elif op in ("remove_phase", "renumber"):
            row = c.execute("SELECT ordinal,definition_json FROM phase_defs WHERE arc=? AND phase_id=?", (arc, phase_id)).fetchone()
            c.execute("DELETE FROM phase_defs WHERE arc=? AND phase_id=?", (arc, phase_id))
            c.execute("UPDATE phase_defs SET ordinal=ordinal-1 WHERE arc=? AND ordinal>?", (arc, row[0]))      # no gap: add_phase appends at the count
            if op == "renumber":       # back in numeric place, add_phase's rule: before the first higher id, else last
                new = payload["new_phase_id"]
                higher = c.execute("SELECT MIN(ordinal) FROM phase_defs WHERE arc=? AND phase_id>?", (arc, new)).fetchone()[0]
                ordinal = c.execute("SELECT COUNT(*) FROM phase_defs WHERE arc=?", (arc,)).fetchone()[0] if higher is None else higher
                c.execute("UPDATE phase_defs SET ordinal=ordinal+1 WHERE arc=? AND ordinal>=?", (arc, ordinal))
                c.execute("INSERT INTO phase_defs VALUES (?,?,?,?)", (arc, new, ordinal, encoded(dict(json.loads(row[1]), id=new))))
        elif op == "add_item":
            c.execute("INSERT INTO phase_items VALUES (?,?,?,?,?,?,?,?)",
                      (arc, item, phase_id, payload["ordinal"], revision, encoded(payload["fields"]),
                       encoded(payload["board_keys"]), None))
        elif op in ("amend", "update"):
            c.execute("UPDATE phase_items SET phase_id=?,ordinal=?,revision=?,fields_json=?,board_keys_json=? WHERE arc=? AND item_id=?",
                      (phase_id, payload["ordinal"], revision, encoded(payload["fields"]), encoded(payload["board_keys"]), arc, item))
        elif op == "hold":
            holds = state.setdefault("holds", {})
            if payload["held"]:
                holds[str(phase_id)] = record
            else:
                holds.pop(str(phase_id), None)
        elif op == "cutover":
            state["cutover"] = record
            for d in payload["dispositions"]:
                if d["action"] == "hold":
                    state.setdefault("holds", {})[str(d["phase_id"])] = record
        elif op in MILESTONE_OPS:
            state["milestones"] = payload["milestones"]       # the event carries the whole resulting list, so a replay needs no constant
        _ruling(c, arc, rowid, 0, op, phase_id, item, revision, record)
        version += 1
        state["export"] = dict(state["export"], status="pending")
    c.execute("UPDATE projection_checkpoints SET version=?,last_rowid=?,state_json=? WHERE name=?",
              (version, rowid, encoded(state), "phase:" + arc))


def fold_state(c, ev, rowid):
    """One event's per-item row state (open|checked|deferred, home, trigger, row version): the phase_state projection, the same
    answer the rulings fold gives (_snapshot), kept as a queryable row. An item's row only takes an event newer than the last one
    it took, so a catch-up that refiles an event is harmless."""
    meta, arc = ev["meta"], ev["arc"]
    if meta["event"] == "phase_import":
        payload = meta["payload"]
        source, mapped = payload["ledger"], {(m["phase"], m["ordinal"]): m["item_id"] for m in payload["mapping"]}
        rows = {}
        for phase in source["phases"]:
            for i, item in enumerate(phase["observations"]):
                rows[(phase["id"], item["acceptance"])] = [mapped[(phase["id"], i)], "open", None, None]
        for record in source["observed"]:
            row = rows.get((record["phase"], record.get("observation")))
            if row:
                row[1:] = ["deferred", record.get("home"), record.get("trigger")] if record.get("deferred") else ["checked", None, None]
        for item, state, home, trigger in rows.values():
            c.execute("INSERT OR REPLACE INTO phase_item_state VALUES (?,?,?,?,?,?,?,?)", (arc, item, 1, state, home, trigger, 1, rowid))
        return
    payload, op = meta["payload"], meta["op"]
    item = payload.get("item_id")
    if item is None:
        return
    if op == "add_item":
        c.execute("INSERT OR IGNORE INTO phase_item_state VALUES (?,?,?,?,?,?,?,?)", (arc, item, payload["revision"], "open", None, None, 1, rowid))
        return
    row = c.execute("SELECT revision,event_rowid FROM phase_item_state WHERE arc=? AND item_id=?", (arc, item)).fetchone()
    if row is None or row[1] >= rowid:
        return
    record = payload["record"]
    if op == "amend":     # a new requirement or phase drops the old evidence, as the rulings fold's revision fence does
        state = ("open", None, None) if payload["revision"] != row[0] else None
    elif op == "update":
        state = (payload["state"], payload.get("home"), payload.get("trigger"))
    else:
        state = {"check": ("checked", None, None), "undefer": ("open", None, None),
                 "defer": ("deferred", record.get("home"), record.get("trigger"))}[op]
    keep = "state=state,home=home,trigger_text=trigger_text" if state is None else "state=?,home=?,trigger_text=?"
    c.execute(f"UPDATE phase_item_state SET revision=?,{keep},row_version=row_version+1,event_rowid=? WHERE arc=? AND item_id=?",
              (payload.get("revision", row[0]), *(state or ()), rowid, arc, item))


def _history(query, arc):
    return [{"cursor": row, "ordinal": ordinal, "kind": kind, "phase_id": phase,
             "item_id": item, "revision": revision, "record": json.loads(raw)}
            for row, ordinal, kind, phase, item, revision, raw in query(
                "SELECT event_rowid,import_ordinal,kind,phase_id,item_id,revision,original_record_json"
                " FROM phase_rulings WHERE arc=? ORDER BY event_rowid,import_ordinal", (arc,))]


def _live(rule, revisions, current_acceptances):
    """Whether a check/defer ruling still describes its item: the item's revision, or an unmatched record's acceptance, still stands."""
    pid, item = rule["phase_id"], rule["item_id"]
    return ((item is None and (pid, rule["record"]["observation"]) not in current_acceptances)
            or revisions.get(item) == (pid, rule["revision"]))


def _snapshot(query, arc, include_board_keys=False):
    version, cursor, state = _state(query, arc)
    result = copy.deepcopy(state["base"])
    phases = query("SELECT phase_id,definition_json FROM phase_defs WHERE arc=? ORDER BY ordinal", (arc,))
    items = query("SELECT item_id,phase_id,revision,fields_json,board_keys_json FROM phase_items WHERE arc=? ORDER BY phase_id,ordinal", (arc,))
    phase_map = {pid: dict(json.loads(raw), observations=[]) for pid, raw in phases}
    revisions = {}
    current_acceptances = set()
    for item_id, pid, revision, raw, keys in items:
        item = json.loads(raw)
        if include_board_keys:
            item.update(item_id=item_id, revision=revision, board_keys=json.loads(keys))
        phase_map[pid]["observations"].append(item)
        revisions[item_id] = (pid, revision)
        current_acceptances.add((pid, item["acceptance"]))
    history = _history(query, arc)
    passed = {}
    observed = []
    for rule in history:
        kind, pid, record = rule["kind"], rule["phase_id"], rule["record"]
        if kind == "pass":
            passed[pid] = record
        elif kind == "reopen":
            passed.pop(pid, None)
        elif kind in ("check", "defer") and _live(rule, revisions, current_acceptances):
            observed.append(record)
        elif kind == "undefer" and _live(rule, revisions, current_acceptances):
            observed = _undone(observed, record)
        elif kind == "update" and _live(rule, revisions, current_acceptances):
            observed = _after_update(observed, record)
    result.update(phases=list(phase_map.values()), observed=observed, passed=list(passed.values()),
                  version=version, cursor=cursor, export=state["export"],
                  held=sorted(int(k) for k in state.get("holds", {})), cutover=state.get("cutover"))
    if "milestones" in state:         # absent until a milestone is stored, so another room's view and phases.json stay byte for byte
        result["milestones"] = copy.deepcopy(state["milestones"])
    return result


def _undone(observed, record):
    """The observed records less the one an undefer reopens (its phase and observation)."""
    return [r for r in observed if (r["phase"], r["observation"]) != (record["phase"], record["observation"])]


def _after_update(observed, record):
    """The observed records after a live update (see _prepare_update's `live`): replace and keep put this call's record in the
    place of the old one; terms rewrites only the deferral's home and trigger on the standing record; stand changes nothing."""
    if record["live"] in ("replace", "keep"):
        observed = _undone(observed, record)
        return observed + [record] if record["state"] != "open" else observed
    if record["live"] == "terms":
        return [dict(r, home=record["home"], trigger=record["trigger"]) if (r["phase"], r["observation"]) == (record["phase"], record["observation"])
                else r for r in observed]
    return observed


def _selected(view, history, phase_id, item_id):
    """One phase, or one item, of a folded view with board keys: its definition and its evidence, never the whole ledger.

    The selectors are checked against this view, so an as-of read refuses what did not exist then. Observed records carry
    no item_id, so an item's evidence joins through the history rows."""
    if phase_id is not None and (type(phase_id) is not int or phase_id < 0):
        raise PhaseError("phase_id requires a non-negative integer")
    if item_id is not None and (not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id)):
        raise PhaseError("item_id requires an item id such as P19-104")
    items = [(p["id"], i) for p in view["phases"] for i in p["observations"]]
    if item_id is not None:
        found = [(pid, i) for pid, i in items if i["item_id"] == item_id]
        if not found:
            raise PhaseError(f"unknown item_id {item_id}")
        if phase_id is not None and phase_id != found[0][0]:
            raise PhaseError(f"item_id {item_id} is in phase {found[0][0]}, not phase_id {phase_id}")
        phase_id = found[0][0]
    elif phase_id not in [p["id"] for p in view["phases"]]:
        raise PhaseError(f"unknown phase_id {phase_id}")
    revisions = {i["item_id"]: (pid, i["revision"]) for pid, i in items}
    acceptances = {(pid, i["acceptance"]) for pid, i in items}
    phase = next(dict(p, observations=[i for i in p["observations"] if item_id in (None, i["item_id"])])
                 for p in view["phases"] if p["id"] == phase_id)
    observed = []
    for r in history:
        if (r["kind"] in ("check", "defer", "undefer", "update") and r["phase_id"] == phase_id
                and item_id in (None, r["item_id"]) and _live(r, revisions, acceptances)):
            if r["kind"] == "update":
                observed = _after_update(observed, r["record"])
            elif r["kind"] == "undefer":
                observed = _undone(observed, r["record"])
            else:
                observed.append(r["record"])
    return {"selected": {"phase_id": phase_id, "item_id": item_id}, "phases": [phase],
            "observed": observed,
            "passed": [p for p in view["passed"] if p["phase"] == phase_id],
            "history": [r for r in history if r["phase_id"] == phase_id
                        and (item_id is None or r["item_id"] == item_id or r["kind"] in ("pass", "reopen"))],
            "version": view["version"], "cursor": view["cursor"], "export": view["export"]}


def _required_string(value, name, hint=""):
    if not isinstance(value, str) or not value.strip():
        raise PhaseError(f"{name} requires a nonempty string{hint}")
    return value


def _authority_refs(value):
    """The authority list, or a refusal that shows the shape to send."""
    if not isinstance(value, list) or not value or not all(
            isinstance(s, str) and re.fullmatch(r"room:[1-9][0-9]*", s) and int(s[5:]) <= SQLITE_ROWID_MAX for s in value):
        raise PhaseError("authority requires room refs to the owner's words or a note on this arc: a list like [\"room:1054435\"] "
                         "(mcp__room__note returns the id of a note)")
    return value


def _refused_ref(ref, rows, arc):
    """Why `ref` (its event rows: frm, arc, kind, meta) is not authority on `arc`, or None when it is the owner's message, a note, or a goals or
    orders directive event of this arc: the room's own stamp (frm room, kind system, meta.by), written only for the owner or the arc's OC.
    A directive_jake notification and a plain say are none of these."""
    if not rows:
        return f"{ref} is not a message in the log"
    frm, ref_arc, kind, raw = rows[0]
    if ref_arc != arc:
        return f"{ref} is on another arc"
    meta = json.loads(raw)
    event = meta.get("event") if isinstance(meta, dict) else None
    if frm == "jake" or event == "note":
        return None
    if event == "directive" and (frm, kind) == ("room", "system") and meta.get("board") in ("goals", "orders") and isinstance(meta.get("by"), str):
        return None
    return f"{ref} is neither the owner's message, a note nor a directive event"


def _lift_phase_id(args, fields):
    """(args, fields) with a phase_id given inside `fields` read as the top-level one; two that differ are refused."""
    if "phase_id" not in fields:
        return args, fields
    inner, top = fields["phase_id"], args.get("phase_id")
    if top not in (None, inner):
        raise PhaseError(f"phase_id is given twice and differs: {top} at the top, {inner} in fields")
    return dict(args, phase_id=inner), {k: v for k, v in fields.items() if k != "phase_id"}


def _phase_id(value):
    if type(value) is not int or value < 0:
        raise PhaseError("phase_id requires a non-negative integer")
    return value


def next_item_id(query, arc, phase_id):
    """The next stable item id of a phase: the highest N over every item_id P<phase>-N[a-z] ever stored, plus one."""
    pid = _phase_id(phase_id)
    taken = re.compile(r"P" + str(pid) + r"-([1-9][0-9]*)[a-z]?")
    found = [int(m.group(1)) for (item,) in query("SELECT item_id FROM phase_items WHERE arc=? AND item_id LIKE ?",
                                                  (arc, f"P{pid}-%")) if (m := taken.fullmatch(item))]
    return f"P{pid}-{max(found, default=0) + 1}"


def _keys(value):
    if not isinstance(value, list) or not all(isinstance(k, str) and BOARD_KEY.fullmatch(k) for k in value):
        raise PhaseError("board_keys requires explicit board keys like orch#380 (a lowercase name, #, a number), as a list; "
                         "a goal key such as G12 is not a board key")
    if len(set(value)) != len(value):
        raise PhaseError("duplicate board_keys")
    return value


def _milestones_ok(value):
    """The milestone list, or a refusal by name. Ids run 1..n in order, the first starts at phase 0 and each later start is greater than the
    one before, every name is a unique nonempty string and `closed` a bool, with no other key. Checks a writer's RESULT and an import alike."""
    if not isinstance(value, list) or not value:
        raise PhaseError("milestones requires a nonempty list")
    names, last = set(), -1
    for place, m in enumerate(value, 1):
        if not isinstance(m, dict) or set(m) != {"id", "name", "from_phase", "closed"}:
            raise PhaseError("each milestone is exactly {id, name, from_phase, closed}")
        if type(m["id"]) is not int or m["id"] != place:
            raise PhaseError(f"milestone ids run 1..n in order; got {m['id']!r} in place {place}")
        start = m["from_phase"]
        if type(start) is not int or (start != 0 if place == 1 else start <= last):
            raise PhaseError("milestone from_phase requires integers that start at 0 and strictly increase")
        _required_string(m["name"], "milestone name")
        if m["name"] in names:
            raise PhaseError(f"duplicate milestone name {m['name']!r}")
        if type(m["closed"]) is not bool:
            raise PhaseError("milestone closed requires true or false")
        names.add(m["name"])
        last = start
    return value


def validate_import(source, mapping):
    if not isinstance(source, dict) or not all(isinstance(source.get(k), list) for k in ("phases", "observed", "passed")):
        raise PhaseError("import requires phases, observed and passed arrays")
    if "milestones" in source:
        _milestones_ok(source["milestones"])
    if not isinstance(mapping, list):
        raise PhaseError("import requires explicit ID mapping")
    phases, slots, ids, accepts = set(), set(), set(), set()
    for phase in source["phases"]:
        pid = _phase_id(phase.get("id"))
        if pid in phases:
            raise PhaseError("duplicate phase ID")
        phases.add(pid)
        _required_string(phase.get("name"), "phase name")
        if not isinstance(phase.get("observations"), list):
            raise PhaseError("phase observations requires an array")
        for i, item in enumerate(phase["observations"]):
            if not isinstance(item, dict):
                raise PhaseError("import item must be an object")
            for field in ("name", "description", "acceptance"):
                _required_string(item.get(field), field)
            acceptance = (pid, item["acceptance"])
            if acceptance in accepts:
                raise PhaseError("duplicate acceptance in phase")
            accepts.add(acceptance)
            slots.add((pid, i))
    mapped = set()
    for m in mapping:
        item_id = m.get("item_id")
        slot = (m.get("phase"), m.get("ordinal"))
        if not isinstance(item_id, str) or not ITEM_ID.fullmatch(item_id) or item_id in ids or slot in mapped or slot not in slots:
            raise PhaseError("import mapping has duplicate/invalid ID or slot")
        if not item_id.startswith("P" + str(m["phase"]) + "-"):
            raise PhaseError("import item_id must retain its pinned phase identity")
        _keys(m.get("board_keys"))
        _required_string(m.get("spec_part"), "spec_part")
        ids.add(item_id)
        mapped.add(slot)
    if mapped != slots:
        raise PhaseError("import mapping must cover every item")
    for key in ("observed", "passed"):
        for record in source[key]:
            if not isinstance(record, dict) or record.get("phase") not in phases:
                raise PhaseError("import ruling names an unknown phase")
            if key == "observed":
                _required_string(record.get("observation"), "observation")


def atomic_write(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".phase-tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)


def _safe(repo, relative):
    path = pathlib.Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts or ":" in relative or "\\" in relative:
        raise PhaseError("ledger path must be relative to the repository")
    full = (repo / path).resolve()
    if not full.is_relative_to(repo.resolve()):
        raise PhaseError("ledger path escapes the repository")
    return full


def generated_outputs(view, ids):
    """Pure render of one frozen version: index, phase files and compatible JSON."""
    compatible = {k: v for k, v in view.items() if k not in VIEW_ONLY}
    outputs = {"canon/phases.json": (json.dumps(compatible, ensure_ascii=False, indent=2) + "\n").encode()}
    base = "canon/build-specs/The_Room_p6_Ledger"
    stamp = f"DB version {view['version']} · cursor room:{view['cursor']}. Generated; OC rules through the phase tool.\n\n"
    audit_pointer = "Full check/pass/reopen event references, immutable history and pass exceptions live in the DB phase history/audit. The JSON export carries effective observations and current passes with their record fields.\n\n"
    index = "# Generated phase ledger\n\n" + stamp + audit_pointer
    passed = {r["phase"] for r in view["passed"]}
    seen = {(r["phase"], r["observation"]): r for r in view["observed"]}
    def cell(value):
        return str(value).replace("|", "&#124;").replace("\n", "<br>")
    for phase in view["phases"]:
        pid = phase["id"]
        header = f"# Phase {pid} — {phase['name']}\n\n" + stamp
        header += audit_pointer
        header += "Current ruling: " + ("passed" if pid in passed else "unpassed") + ".\n\n"
        header += "| ID | Item | Description | Acceptance | Evidence |\n|---|---|---|---|---|\n"
        rows = []
        for ordinal, item in enumerate(phase["observations"]):
            item_id = ids[(pid, ordinal)]
            rule = seen.get((pid, item["acceptance"]))
            evidence = ("Deferred: " if rule.get("deferred") else "Observed: ") + str(rule.get("evidence", "")) if rule else "Unchecked"
            row = "| " + " | ".join(cell(v) for v in [item_id, item["name"], item["description"], item["acceptance"], evidence]) + " |\n"
            rows.append((item_id, row))
        for ordinal, row in enumerate(phase.get("gated", [])):
            rows.append(("gated-" + str(ordinal + 1), "\nGated (outside the walk): " + cell(encoded(row)) + "\n\n"))
        parts, chunk, lo, hi = [], header, None, None
        for item_id, row in rows:
            if len((header + row).encode()) > MD_CAP:
                raise PhaseError("single item exceeds MD cap: " + item_id)
            if len((chunk + row).encode()) > MD_CAP:
                parts.append((lo, hi, chunk))
                chunk, lo = header, None
            lo = item_id if lo is None else lo
            hi = item_id
            chunk += row
        parts.append((lo, hi, chunk))
        for lo, hi, text in parts:
            suffix = "" if len(parts) == 1 else "-" + str(lo) + "-" + str(hi)
            name = base + f"/Phase-{pid}{suffix}.md"
            outputs[name] = text.encode()
            label = f"Phase {pid} — {phase['name']}" + (f" ({lo}–{hi})" if suffix else "")
            index += f"· [{label}](The_Room_p6_Ledger/{pathlib.PurePosixPath(name).name})\n\n"
    if len(index.encode()) > MD_CAP:
        raise PhaseError("generated index exceeds MD cap; OC must review a new index layout")
    outputs[base + ".md"] = index.encode()
    return outputs


class AdoptError(PhaseError):
    """A room's own phases file can't become its DB ledger. The room keeps serving the file and shows this."""


def service_for(log, store, arc, repo, project, legacy_path, dev_room):
    """The DB ledger. The dev room's comes from its reviewed import; every other room, a Create-made one named tsar included,
    adopts its own file once, and until it can it serves the file with the reason. `dev_room` is config.dev_room()'s answer,
    decided by the caller: the project name alone cannot tell the two apart. A room that already has an import never reads the file again."""
    ledger = Ledger(log, store, arc, repo, project)
    if dev_room or ledger.imported():
        return ledger
    try:
        ledger.adopt_file(legacy_path)
    except AdoptError as error:
        return FileLedger(store, arc, repo, project, legacy_path, error="migration failed: " + str(error))
    return ledger


def _adoption_source(document):
    """The file's content as an import source: an observed record keyed by `acceptance` also gets `observation`; two
    different values for one record are refused, never reconciled."""
    if not isinstance(document, dict):
        raise AdoptError("phases file must be a JSON object")
    source = copy.deepcopy(document)
    observed = source.get("observed")
    for record in observed if isinstance(observed, list) else []:
        if not isinstance(record, dict):
            raise AdoptError("observed record must be an object")
        seen, accepted = record.get("observation"), record.get("acceptance")
        if seen is None and isinstance(accepted, str) and accepted.strip():
            record["observation"] = accepted
        elif seen is not None and accepted is not None and seen != accepted:
            raise AdoptError("observed record names two different acceptances")
    return source


def _adoption_wording(source):
    """The DB-authority line replaces a first README line that calls the DB ledger tsar-only, else leads the README."""
    lines = source.get("_README", [])
    if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
        raise AdoptError("_README must be a list of strings")
    return {"_README": [DB_AUTHORITY_LINE, *(lines[1:] if lines and "tsar-only" in lines[0] else lines)]}


def _adoption_mapping(source):
    return [{"phase": phase["id"], "ordinal": i, "item_id": f"P{phase['id']}-{i + 1}", "board_keys": [],
             "spec_part": "canon/phases.json"} for phase in source["phases"] for i in range(len(phase["observations"]))]


def _verify_adoption(arc, source, mapping, wording):
    """Fold the would-be import in memory and compare it with the source, record by record and in order. Returns the counts."""
    c = sqlite3.connect(":memory:")
    try:
        c.execute("CREATE TABLE projection_checkpoints(name TEXT PRIMARY KEY,version INTEGER,last_rowid INTEGER,state_json TEXT)")
        for statement in db.MIGRATION_6:
            c.execute(statement)
        payload = {"ledger": source, "mapping": mapping, "source": {}, "wording": wording}
        fold_sql(c, {"arc": arc, "meta": {"event": "phase_import", "payload": payload}}, 1)
        view = _snapshot(lambda sql, args: c.execute(sql, args).fetchall(), arc)
    finally:
        c.close()
    core = ("phases", "observed", "passed")
    expected = {k: v for k, v in source.items() if k not in core}
    expected.update(wording, **{k: source[k] for k in core})
    got = {k: v for k, v in view.items() if k not in VIEW_ONLY}
    if got != expected:
        raise AdoptError("the import does not reproduce the file; differs in "
                         + ", ".join(sorted(k for k in expected.keys() | got.keys() if expected.get(k) != got.get(k))))
    return {"phases": len(source["phases"]), "items": len(mapping), "observed": len(source["observed"]),
            "passed": len(source["passed"]), "gated": sum(len(p.get("gated", [])) for p in source["phases"])}


class FileLedger:
    """A room that hasn't adopted its file into the DB keeps its project-local file API and content-hash poll, and
    shows `error`, the reason it hasn't."""
    db_enabled = False

    def __init__(self, store, arc, repo, project, path, error=None):
        self.store, self.arc, self.repo, self.project, self.path = store, arc, pathlib.Path(repo), project, pathlib.Path(path)
        self.error = error

    def api_bytes(self):
        try:
            raw = self.path.read_bytes()
        except OSError as error:
            raise PhaseError(f"phases file unreadable: {self.path} ({type(error).__name__})") from None
        try:
            json.loads(raw)
        except ValueError as error:
            raise PhaseError(f"phases file is not valid JSON: {self.path}: {error}", 500) from None
        return raw

    def snapshot(self, cursor=None, phase_id=None, item_id=None):
        if cursor is not None:
            raise PhaseError("file phase service has no DB cursor")
        if phase_id is not None or item_id is not None:
            raise PhaseError("file phase service has no phase_id or item_id filter")
        return json.loads(self.api_bytes())

    def history(self, cursor=None):
        view = self.snapshot(cursor)
        return {key: view.get(key, []) for key in ("observed", "passed")}

    def poll(self):
        from .jsonstore import file_sha256
        self.store.set_phases(file_sha256(str(self.path)))
        if self.error:
            self.store.set_error("phases", self.error)

    def import_manifest(self, *args):
        raise PhaseError(f"phase writes need the DB ledger; project {self.project} serves its file ({self.error})")


class Ledger:
    db_enabled = True

    def __init__(self, log, store, arc, repo, project="tsar"):
        self.log, self.store, self.arc, self.repo, self.project = log, store, arc, pathlib.Path(repo), project
        self.render_lock = threading.RLock()
        self._poll_lock = threading.Lock()
        self._poll_token = None

    def imported(self):
        return bool(self.log.transact(lambda tx: tx.query("SELECT 1 FROM projection_checkpoints WHERE name=?", ("phase:" + self.arc,))))

    def adopt_file(self, path):
        """Import the room's own phases file as its DB ledger, once. A missing file seeds an empty ledger; an unreadable
        or malformed one, or an import that doesn't reproduce it, is refused before anything is committed. Returns the counts."""
        path = pathlib.Path(path)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raw = None
        except OSError as error:
            raise AdoptError(f"phases file unreadable: {path} ({type(error).__name__})") from None
        try:
            document = json.loads(raw.decode("utf-8")) if raw is not None else {"phases": [], "observed": [], "passed": []}
        except ValueError as error:
            raise AdoptError(f"phases file is not valid JSON: {path}: {error}") from None
        source = _adoption_source(document)
        wording = _adoption_wording(source)
        try:
            mapping = _adoption_mapping(source)
            validate_import(source, mapping)
            counts = _verify_adoption(self.arc, source, mapping, wording)
        except PhaseError as error:
            raise AdoptError(str(error)) from None
        except (KeyError, TypeError, AttributeError):
            raise AdoptError("phases file is malformed: phases need an id and an observations array, and gated must be countable") from None
        own = raw is not None and path.resolve() == (self.repo / "canon" / "phases.json").resolve()
        provenance = {"path": str(path), "sha256": sha(raw) if raw is not None else None,
                      "source_text": raw.decode("utf-8") if raw is not None else None, "counts": counts,
                      "conversion": "observation added from acceptance where absent; README leads with the DB-authority line",
                      "initial_targets": {"canon/phases.json": sha(raw)} if own else {}}
        self.import_data(source, mapping, provenance, "room", 0, wording)
        return counts

    def _historical(self, cursor, reader):
        if type(cursor) is not int or cursor < 0 or cursor > self.log.head():
            raise PhaseError("invalid as-of cursor")
        rows = self.log.phase_read("SELECT rowid,meta_json FROM events WHERE arc=? AND rowid<=?"
                                   " AND json_extract(meta_json,'$.event') IN ('phase_import','phase_rule','phase_export') ORDER BY rowid",
                                   (self.arc, cursor))
        c = sqlite3.connect(":memory:")
        try:
            c.execute("CREATE TABLE projection_checkpoints(name TEXT PRIMARY KEY,version INTEGER,last_rowid INTEGER,state_json TEXT)")
            for statement in db.MIGRATION_6:
                c.execute(statement)
            for rowid, raw in rows:
                fold_sql(c, {"arc": self.arc, "meta": json.loads(raw)}, rowid)
            return reader(lambda sql, args: c.execute(sql, args).fetchall(), self.arc)
        finally:
            c.close()

    def snapshot(self, cursor=None, include_board_keys=False, phase_id=None, item_id=None):
        selecting = phase_id is not None or item_id is not None

        def reader(query, arc):
            view = _snapshot(query, arc, include_board_keys=include_board_keys or selecting)
            return _selected(view, _history(query, arc), phase_id, item_id) if selecting else view
        if cursor is not None:
            return self._historical(cursor, reader)
        return self.log.transact(lambda tx: reader(tx.query, self.arc))

    def api_bytes(self):
        return json.dumps(self.snapshot(), ensure_ascii=False).encode()

    def history(self, cursor=None):
        if cursor is not None:
            return self._historical(cursor, _history)
        return self.log.transact(lambda tx: _history(tx.query, self.arc))

    def poll(self):
        with self._poll_lock:
            try:
                rows = self.log.phase_read("SELECT version,last_rowid FROM projection_checkpoints WHERE name=?",
                                           ("phase:" + self.arc,))
                if rows and rows[0] == self._poll_token:
                    return
                view = self.snapshot()
                self.store.set_phases({k: view[k] for k in ("version", "cursor", "export")})
                error = view["export"].get("error") if view["export"]["status"] == "error" else None
                self.store.set_error("phase_export", error)
                self.store.set_error("phases", None)
                self._poll_token = (view["version"], view["cursor"])
            except PhaseError as error:
                self._poll_token = None
                self.store.set_error("phases", str(error))

    def _publish(self, ev):
        db.publish(self.log, self.store, ev)
        self.poll()

    def import_data(self, source, mapping, provenance, actor, generation, wording=None):
        validate_import(source, mapping)
        payload = {"ledger": source, "mapping": mapping, "source": provenance, "wording": wording or {}}
        fingerprint = sha(encoded(payload).encode())
        def work(tx):
            rows = tx.query("SELECT state_json FROM projection_checkpoints WHERE name=?", ("phase:" + self.arc,))
            if rows:
                original = tx.query("SELECT rowid,meta_json FROM events WHERE arc=? AND json_extract(meta_json,'$.event')='phase_import'", (self.arc,))[0]
                if json.loads(original[1])["fingerprint"] != fingerprint:
                    raise PhaseError("different source after import refused")
                return None, {"id": "room:" + str(original[0]), "version": 1, "cursor": original[0]}
            ev = tx.event(frm=actor, to=["room"], kind="system", arc=self.arc,
                          body="phase ledger imported", meta={"event": "phase_import", "payload": payload,
                                                               "fingerprint": fingerprint, "generation": generation})
            return ev, {"id": ev["id"], "version": 1, "cursor": ev["source"]["rowid"]}
        ev, result = self.log.transact(work)
        if ev:
            self._publish(ev)
        return result

    def import_manifest(self, relative, expected_sha, actor, generation):
        if self.project != "tsar":
            raise PhaseError("the pinned manifest import is tsar's; another room adopts its own phases file at boot")
        path = _safe(self.repo, relative)
        if not relative.startswith("_scratch/"):
            raise PhaseError("reviewed import manifest must live in _scratch")
        raw = path.read_bytes()
        if sha(raw) != expected_sha:
            raise PhaseError("import manifest hash differs from reviewed hash")
        manifest = json.loads(raw)
        if manifest["commit"] != IMPORT_COMMIT:
            raise PhaseError("import source must be the reviewed pinned commit")
        source_raw = None
        for name, expected in manifest["sources"].items():
            _safe(self.repo, name)
            if name != "canon/phases.json" and not (name.startswith("canon/build-specs/The_Room_p6") and name.endswith(".md")):
                raise PhaseError("unapproved import source path")
            blob = subprocess.run(["git", "-C", str(self.repo), "show", IMPORT_COMMIT + ":" + name],
                                  capture_output=True, check=True).stdout
            if sha(blob) != expected:
                raise PhaseError("pinned source hash mismatch: " + name)
            if name == "canon/phases.json":
                source_raw = blob
        if source_raw is None or len(manifest["sources"]) != 13:
            raise PhaseError("import requires JSON and twelve companion source hashes")
        source = json.loads(source_raw)
        validate_import(source, manifest["mapping"])
        by_phase = {p["id"]: p for p in source["phases"]}
        for m in manifest["mapping"]:
            item = by_phase[m["phase"]]["observations"][m["ordinal"]]
            if m["name"] != item["name"] or m["acceptance_sha256"] != sha(item["acceptance"].encode()):
                raise PhaseError("mapped item content does not match pinned JSON")
        passed = {r["phase"] for r in source["passed"]}
        current = min(p["id"] for p in source["phases"] if p["id"] not in passed)
        phase = next(p for p in source["phases"] if p["id"] == current)
        seen = {r["observation"] for r in source["observed"] if r["phase"] == current and not r.get("deferred")}
        done = sum(i["acceptance"] in seen for i in phase["observations"])
        counts = (len(source["phases"]), len(passed), sum(len(p["observations"]) for p in source["phases"]),
                  len(source["observed"]), sum(len(p.get("gated", [])) for p in source["phases"]), current, done, len(phase["observations"]))
        if counts != (21, 16, 263, 197, 33, 16, 4, 8):
            raise PhaseError("pinned import does not reproduce reviewed denominators: " + str(counts))
        wording = manifest["wording"]
        if set(wording) != {"_README", "spec"} or not isinstance(wording["_README"], list) or not all(isinstance(s, str) for s in wording["_README"]):
            raise PhaseError("import requires reviewed README/spec wording")
        _required_string(wording["spec"], "spec")
        for name, expected in manifest["initial_targets"].items():
            path = _safe(self.repo, name)
            if (sha(path.read_bytes()) if path.exists() else None) != expected:
                raise PhaseError("initial export target differs from reviewed hash: " + name)
        return self.import_data(source, manifest["mapping"], {"commit": IMPORT_COMMIT, "manifest_sha256": expected_sha,
                               "sources": manifest["sources"], "initial_targets": manifest["initial_targets"]}, actor, generation, wording)

    def mutate(self, actor, generation, args, assign=None):
        """One versioned ruling. `assign(query, args)` -> item_id is called INSIDE the transaction, after the stale check
        (ledger_add's id pick). Every change that moves a phase between passed and not appends that phase's system pass or
        reopen in the same transaction (_settle): all the events or none. A derived row cites the initiating call's own
        validated authority and nothing else, so its record is true in any room."""
        op = args.get("op")
        if op in RETIRED:
            raise PhaseError(f"{op} has ended; {RETIRED[op]}")
        if op not in ("add_phase", "remove_phase", "renumber", "add_item", "update", "hold", "cutover", *MILESTONE_OPS):
            raise PhaseError("unsupported phase mutation")
        generated = args.get("request_id") is None       # a call with none gets one from the room (echoed), and a given one still dedupes a retry
        request = "ph-" + secrets.token_hex(8) if generated else _required_string(args.get("request_id"), "request_id")
        if request.endswith(CLOSE_SUFFIX) or DERIVED_SUFFIX.search(request):
            raise PhaseError(f"request_id may not end in {CLOSE_SUFFIX} or #derived<N>; the room gives those suffixes to an old auto-close and to derived passes")
        authority = _authority_refs(args.get("authority"))
        evidence = _required_string(args.get("evidence"), "evidence", ": say what you checked or saw")
        fingerprint = sha(encoded(dict(args, request_id=request)).encode())       # of the effective id, so a retry with an echoed generated one dedupes
        def work(tx):
            prior = tx.query("SELECT rowid,meta_json FROM events WHERE arc=? AND json_extract(meta_json,'$.event')='phase_rule'"
                             " AND json_extract(meta_json,'$.request_id')=?", (self.arc, request))
            if prior:
                rowid, raw = prior[0]
                old = json.loads(raw)
                if old["fingerprint"] != fingerprint or old["actor"] != actor:
                    raise PhaseError("request_id already used for a different payload/actor")
                result = {"id": "room:" + str(rowid), "version": old["version"], "cursor": rowid, **(old.get("echo") or {})}
                derived = tx.query("SELECT rowid,meta_json FROM events WHERE arc=? AND json_extract(meta_json,'$.event')='phase_rule'"
                                   " AND json_extract(meta_json,'$.derived_from')=? ORDER BY rowid", (self.arc, request))
                if derived:      # the same, for the pass and reopen rows this call derived: the LAST one's version and cursor, every phase named
                    metas = [json.loads(raw) for _, raw in derived]
                    result.update(version=metas[-1]["version"], cursor=derived[-1][0],
                                  derived=[{"phase_id": m["payload"]["phase_id"], "op": m["op"]} for m in metas])
                return [], result
            for ref in authority:
                why = _refused_ref(ref, tx.query("SELECT frm,arc,kind,meta_json FROM events WHERE rowid=?", (int(ref[5:]),)), self.arc)
                if why:
                    raise PhaseError(f"authority ref refused: {why}; cite the owner's message, a note on this arc (mcp__room__note returns its id) "
                                     "or a goals or orders directive")
            view = _snapshot(tx.query, self.arc)
            implicit = op != "cutover" and not view["cutover"] and self._empty(tx.query, view)
            if op != "cutover" and not view["cutover"] and not implicit:
                raise PhaseError(UNCUT)
            if op != "update":                                  # an update is fenced by its row's version instead
                sent = args.get("expected_version")
                if type(sent) is not int:
                    raise PhaseError(f"expected_version requires an integer; the ledger is at version {view['version']}")
                if view["version"] != sent:
                    raise PhaseError(f"stale expected_version (the ledger is at version {view['version']}); you sent {sent}; "
                                     "nothing was written; re-read and call again")
            if op == "cutover" and view["cutover"]:
                raise PhaseError("the cutover is already done")
            use = dict(args, item_id=assign(tx.query, args)) if assign else args
            before = tx.query("SELECT phase_id FROM phase_items WHERE arc=? AND item_id=?", (self.arc, use.get("item_id")))
            payload = self._prepare(tx.query, view, op, use)
            ignored = payload.pop("ignored_effect", None)       # told to the caller below, never stored: the record is what applied
            record = {"phase": payload["phase_id"], "by": actor, "generation": generation,
                      "at": utc_now(), "evidence": evidence, "authority": authority}
            if op == "update":
                record.update(observation=payload.pop("acceptance"), state=payload["state"], changed=payload["changed"], live=payload["live"])
                if payload["original"]:
                    record["original"] = payload["original"]
                if payload["state"] == "deferred":
                    record.update(deferred=True, home=payload["home"], trigger=payload["trigger"])
                if payload["evidence_effect"]:
                    record["evidence_effect"] = payload["evidence_effect"]
            if op == "renumber":
                record["renumbered_to"] = payload["new_phase_id"]
            payload["record"] = record

            def write(rule, body, number, request_id, **extra):
                return tx.event(frm=actor, to=["room"], kind="system", arc=self.arc, refs=authority, body="phase " + rule,
                                meta={"event": "phase_rule", "op": rule, "payload": body, "request_id": request_id, "fingerprint": fingerprint,
                                      "version": number, "actor": actor, "generation": generation, **extra})
            version, first = view["version"] + 1, []
            if implicit:         # the requested op has prepared, so a refusal above wrote nothing; this and the op below commit together
                cut = {"phase_id": CUTOVER_PHASE, "dispositions": [], "legacy_passed": [],
                       "record": dict(record, phase=CUTOVER_PHASE, evidence=f"implicit cutover of an empty ledger: {evidence}")}
                first.append(write("cutover", cut, version, request + "#cutover"))
                version += 1
            echo = {**({"request_id": request} if generated else {}), **({"cutover": "implicit"} if implicit else {}),
                    **({"milestones": payload["milestones"]} if op in MILESTONE_OPS else {}),
                    **({"evidence_effect": f"{ignored} not applied: it applies only when acceptance or phase_id changes on a checked or deferred row"}
                       if ignored else {})}
            ev = write(op, payload, version, request, **({"echo": echo} if echo else {}))      # kept on the event, so a replay answers the same fields
            result = {"id": ev["id"], "version": version, "cursor": ev["source"]["rowid"], **echo}
            touched = {d["phase_id"] for d in payload["dispositions"]} if op == "cutover" else (
                {payload["phase_id"]} | {pid for (pid,) in before}) if op != "add_phase" and op not in MILESTONE_OPS else set()
            events, moves = self._settle(tx, ev, version, sorted(touched), request, actor, generation, evidence, authority, fingerprint)
            if moves:
                result.update(version=version + len(moves), cursor=events[-1]["source"]["rowid"], derived=moves)
            return first + events, result
        with self.render_lock:
            events, result = self.log.transact(work)
        for ev in events:
            self._publish(ev)
        return result

    def _empty(self, query, view):
        """An imported ledger with nothing in it: no phase and no ruling, so there is no legacy status for a cutover to dispose of."""
        return not view["phases"] and not _history(query, self.arc)

    def _derived(self, query, pid, held=()):
        """Whether a phase is passed by its rows: it has some, every one is checked or deferred, and it is not held."""
        states = [state for (state,) in query(
            "SELECT COALESCE(s.state,'open') FROM phase_items i LEFT JOIN phase_item_state s ON s.arc=i.arc AND s.item_id=i.item_id"
            " WHERE i.arc=? AND i.phase_id=?", (self.arc, pid))]
        return bool(states) and pid not in held and "open" not in states

    def _settle(self, tx, ev, version, phases, request, actor, generation, evidence, authority, fingerprint):
        """One system pass or reopen ruling for each of `phases` whose derived status differs from the newest
        pass/reopen ruling, in the initiating call's transaction, inheriting its actor, evidence and authority. A phase that
        didn't change gets no row, so a replay or a read never writes. -> (the events, the moves)."""
        held = {int(k) for k in _state(tx.query, self.arc)[2].get("holds", {})}
        events, moves = [ev], []
        for pid in phases:
            last = tx.query("SELECT kind FROM phase_rulings WHERE arc=? AND phase_id=? AND kind IN ('pass','reopen')"
                            " ORDER BY event_rowid DESC, import_ordinal DESC LIMIT 1", (self.arc, pid))
            derived = self._derived(tx.query, pid, held)
            if derived == bool(last and last[0][0] == "pass"):
                continue
            op, version = "pass" if derived else "reopen", version + 1
            record = {"phase": pid, "by": actor, "generation": generation, "at": utc_now(), "authority": authority, "derived": True,
                      "evidence": f"derived: {evidence}"}
            events.append(tx.event(frm=actor, to=["room"], kind="system", arc=self.arc, refs=authority, body="phase " + op,
                                   meta={"event": "phase_rule", "op": op, "payload": {"phase_id": pid, "record": record},
                                         "request_id": f"{request}#derived{pid}", "derived_from": request, "fingerprint": fingerprint,
                                         "version": version, "actor": actor, "generation": generation}))
            moves.append({"phase_id": pid, "op": op})
        return events, moves

    def add_next(self, actor, generation, args):
        """add_item with its id picked inside the transaction: the highest numeric P<phase>-N over every item that ever
        carried the phase's prefix (a moved item keeps its id), plus one. A concurrent add fails stale, never re-picks."""
        picked = []

        def assign(query, a):
            picked.append(next_item_id(query, self.arc, a.get("phase_id")))
            return picked[-1]
        return dict(self.mutate(actor, generation, args, assign=assign), item_id=picked[-1] if picked else None)

    def read(self):
        """One transaction for the ledger tools: the folded view with board keys, every ruling row, and each item's
        (phase, stored ordinal), so the pages and the version they report agree."""
        def work(tx):
            ordinals = {item: (pid, ordinal) for item, pid, ordinal in
                        tx.query("SELECT item_id,phase_id,ordinal FROM phase_items WHERE arc=?", (self.arc,))}
            columns = {item: {"state": state, "home": home, "trigger": trigger, "row_version": version} for item, state, home, trigger, version in
                       tx.query("SELECT item_id,state,home,trigger_text,row_version FROM phase_item_state WHERE arc=?", (self.arc,))}
            return {"view": _snapshot(tx.query, self.arc, include_board_keys=True), "history": _history(tx.query, self.arc),
                    "ordinals": ordinals, "columns": columns}
        return self.log.transact(work)

    def _prepare_update(self, query, view, args, payload, current, board):
        """The generic row update: `set` is applied as one unit and the RESULT is validated, so no key order bypasses a rule.
        The row's own version fences it (a stale or duplicate-with-changes edit writes nothing); the global ledger version does not."""
        item, change, effect = payload["item_id"], args.get("set"), args.get("evidence_effect")
        if not isinstance(change, dict) or not change or set(change) - UPDATE_KEYS:
            raise PhaseError("update requires a non-empty set of only: " + ", ".join(sorted(UPDATE_KEYS)))
        if effect not in (None, "invalidate", "keep"):
            raise PhaseError("evidence_effect must be invalidate or keep")
        rows = query("SELECT state,home,trigger_text,row_version FROM phase_item_state WHERE arc=? AND item_id=?", (self.arc, item))
        if not rows:
            raise PhaseError(f"the row state projection has no {item}; nothing was written")
        state, home, trigger, version = rows[0]
        expected = args.get("expected_row_version")
        if type(expected) is not int:
            raise PhaseError(f"update requires an integer expected_row_version ({item} is at row version {version})")
        if expected != version:
            raise PhaseError(f"row moved ({item} is at row version {version}, not {expected}); nothing was written; re-read and call again")
        pid = payload["phase_id"]
        fields = dict(current, **{k: change[k] for k in ("name", "description", "acceptance") if k in change})
        for k in ("name", "description", "acceptance"):
            _required_string(fields[k], k)
        target = _phase_id(change.get("phase_id", pid))
        if target not in {p["id"] for p in view["phases"]}:
            raise PhaseError("target phase absent")
        moved = target != pid
        reworded = fields["acceptance"] != current["acceptance"] or moved
        if reworded and state != "open" and effect is None:
            raise PhaseError(f"changing acceptance or phase_id on a {state} row requires evidence_effect=invalidate|keep")
        ignored = effect if effect and not (reworded and state != "open") else None      # nothing to invalidate or keep: dropped, and the caller is told
        if ignored:
            effect = None
        result = change.get("state", "open" if reworded and effect == "invalidate" else state)
        if result not in ("open", "checked", "deferred"):
            raise PhaseError("state must be open, checked or deferred")
        if result == "deferred":
            hold = state == "deferred"       # an already-deferred row keeps its home and trigger unless this call changes them
            new_home, new_trigger = (_required_string(change.get(k, old if hold else None), k, ": a deferred row needs home (where it is built) and "
                                                      "trigger (the event that promotes it)") for k, old in (("home", home), ("trigger", trigger)))
        elif "home" in change or "trigger" in change:
            raise PhaseError("home and trigger belong to a deferred row: set state=deferred with them, or leave them out")
        else:
            new_home = new_trigger = None
        board_after = _keys(change["board_keys"]) if "board_keys" in change else board
        changed = [k for k, was, now in (("name", current["name"], fields["name"]), ("description", current["description"], fields["description"]),
                                         ("acceptance", current["acceptance"], fields["acceptance"]), ("board_keys", board, board_after),
                                         ("phase_id", pid, target), ("state", state, result), ("home", home, new_home),
                                         ("trigger", trigger, new_trigger)) if was != now]
        if not changed:
            raise PhaseError(f"{item} already holds those values; nothing was written")
        # What becomes of the live observation: a changed state or requirement is a new claim (replace); `keep` carries the old
        # attribution beside this call's; a home/trigger edit changes the deferral's terms and nothing else (terms); a name,
        # description or board-key edit leaves the proof and who gave it alone (stand). The call's own evidence is in history.
        live = ("keep" if effect == "keep" else "replace") if reworded or result != state else (
            "terms" if (new_home, new_trigger) != (home, trigger) else "stand")
        original = None
        if live == "keep":
            was = [r for r in view["observed"] if r["phase"] == pid and r["observation"] == current["acceptance"]][-1:]
            original = {k: was[0].get(k) for k in ("by", "at", "evidence", "authority")} if was else None
        ordinal = payload["ordinal"]
        if moved:
            ordinal = query("SELECT COALESCE(MAX(ordinal),-1)+1 FROM phase_items WHERE arc=? AND phase_id=?", (self.arc, target))[0][0]
        if reworded:
            self._unique_acceptance(query, target, fields["acceptance"], item)
        return dict(payload, phase_id=target, ordinal=ordinal, revision=payload["revision"] + reworded, acceptance=fields["acceptance"],
                    fields=fields, board_keys=board_after, state=result, home=new_home, trigger=new_trigger, changed=changed,
                    evidence_effect=effect, live=live, original=original, ignored_effect=ignored)

    def _prepare(self, query, view, op, args):
        definitions = {p["id"]: p for p in view["phases"]}
        if op == "cutover":
            return self._prepare_cutover(query, view, args)
        fields = args.get("fields", {})
        if not isinstance(fields, dict):
            raise PhaseError("fields requires an object")
        item = args.get("item_id")
        payload = {}
        if op == "update":
            rows = query("SELECT phase_id,ordinal,revision,fields_json,board_keys_json FROM phase_items WHERE arc=? AND item_id=?", (self.arc, item))
            if not rows:
                raise PhaseError("unknown item_id")
            pid, ordinal, revision, raw, keys = rows[0]
            payload = {"phase_id": pid, "ordinal": ordinal, "revision": revision, "item_id": item}
            return self._prepare_update(query, view, args, payload, json.loads(raw), json.loads(keys))
        if op in MILESTONE_OPS:
            return self._prepare_milestone(view, op, args, fields)
        if op in ("add_phase", "add_item"):
            args, fields = _lift_phase_id(args, fields)
        pid = _phase_id(args.get("phase_id"))
        payload["phase_id"] = pid
        if op == "add_phase":
            if pid in definitions or set(fields) - {"name", "description"}:
                raise PhaseError("phase already exists or unknown phase field")
            _required_string(fields.get("name"), "name")
            # A phase below the highest id takes the place of the first stored def with a higher id (fold_sql shifts the later ones up); above all of them it appends.
            higher = query("SELECT MIN(ordinal) FROM phase_defs WHERE arc=? AND phase_id>?", (self.arc, pid))[0][0]
            payload.update(ordinal=len(definitions) if higher is None else higher, fields=dict(fields, id=pid))
            return payload
        if pid not in definitions:
            raise PhaseError("unknown phase_id")
        if op in ("remove_phase", "renumber"):
            count = query("SELECT COUNT(*) FROM phase_items WHERE arc=? AND phase_id=?", (self.arc, pid))[0][0]
            if count:
                raise PhaseError(f"phase {pid} has {count} item(s); only an empty phase can be {'removed' if op == 'remove_phase' else 'renumbered'}: "
                                 "move its items out with update first")
            if pid in view["held"]:
                raise PhaseError(f"phase {pid} is held; release the hold first")
            if op == "renumber":
                new = _phase_id(args.get("new_phase_id"))
                if new == pid:
                    raise PhaseError("new_phase_id is the phase's own number")
                if new in definitions:
                    raise PhaseError(f"phase {new} already exists")
                payload["new_phase_id"] = new
            return payload
        if op == "hold":
            held = args.get("held")
            if type(held) is not bool:
                raise PhaseError("hold requires held true or false")
            if held == (pid in view["held"]):
                raise PhaseError(f"phase {pid} is already {'held' if held else 'not held'}; nothing was written")
            return dict(payload, held=held)
        if not isinstance(item, str) or not ITEM_ID.fullmatch(item) or not item.startswith("P" + str(pid) + "-"):
            raise PhaseError("add_item requires stable item_id in its original phase")
        if query("SELECT 1 FROM phase_items WHERE arc=? AND item_id=?", (self.arc, item)):
            raise PhaseError("item_id already exists")
        if set(fields) != {"name", "description", "acceptance", "board_keys"}:
            raise PhaseError("add_item fields must name name/description/acceptance/board_keys")
        for k in ("name", "description", "acceptance"):
            _required_string(fields[k], k)
        self._unique_acceptance(query, pid, fields["acceptance"])
        ordinal = query("SELECT COALESCE(MAX(ordinal),-1)+1 FROM phase_items WHERE arc=? AND phase_id=?", (self.arc, pid))[0][0]
        payload.update(item_id=item, ordinal=ordinal, revision=1, board_keys=_keys(fields["board_keys"]),
                       fields={k: v for k, v in fields.items() if k != "board_keys"})
        return payload

    def _prepare_milestone(self, view, op, args, fields):
        """add_milestone (phase_id, the start, and fields {name}) appends a milestone after the newest; close_milestone (milestone, closed) flips one's
        flag. Either starts from the stored list, or the implicit open M1 when none is stored, and the payload carries the WHOLE resulting list. Its
        phase_id is the milestone's start, so the ruling row and the record have a phase; no phase's status moves."""
        milestones = copy.deepcopy(view.get("milestones") or [IMPLICIT_M1])
        if op == "add_milestone":
            args, fields = _lift_phase_id(args, fields)
            start = _phase_id(args.get("phase_id"))
            if set(fields) != {"name"}:
                raise PhaseError("add_milestone fields must be exactly {name}")
            if start not in {p["id"] for p in view["phases"]}:
                raise PhaseError(f"unknown phase_id {start}: a milestone starts at an existing phase")
            if start <= milestones[-1]["from_phase"]:
                raise PhaseError(f"a new milestone starts after the newest one (phase {milestones[-1]['from_phase']}); got {start}")
            milestones.append({"id": milestones[-1]["id"] + 1, "name": fields["name"], "from_phase": start, "closed": False})
            return {"phase_id": start, "milestones": _milestones_ok(milestones)}
        ident, closed = args.get("milestone"), args.get("closed")
        if type(closed) is not bool:
            raise PhaseError("close_milestone requires closed true or false")
        found = [m for m in milestones if type(ident) is int and m["id"] == ident]
        if not found:
            raise PhaseError(f"unknown milestone {ident!r}; the ids are {[m['id'] for m in milestones]}")
        if found[0]["closed"] == closed:
            raise PhaseError(f"milestone {ident} is already {'closed' if closed else 'open'}; nothing was written")
        found[0]["closed"] = closed
        return {"phase_id": found[0]["from_phase"], "milestones": _milestones_ok(milestones)}

    def _prepare_cutover(self, query, view, args):
        """The one cutover ruling: from here a phase's pass is derived from its rows. It names, exactly, every phase whose status the
        rows change: one the rows pass that no legacy ruling did takes pass or hold; one a legacy ruling passed that the rows
        don't (an open row, or none) takes reopen or hold, never pass. reopen sets no flag, so the rows re-pass it when they close.
        The set is checked here, in the transaction, so a row that moved since the OC looked refuses it."""
        given = args.get("dispositions")
        if not isinstance(given, list) or not all(isinstance(d, dict) and set(d) == {"phase_id", "action"} and type(d["phase_id"]) is int
                                                  and d["action"] in ("pass", "reopen", "hold") for d in given):
            raise PhaseError("cutover requires dispositions: a list of {phase_id, action: pass|reopen|hold}, [] when no status changes")
        legacy = {p["phase"] for p in view["passed"]}
        derived = {p["id"] for p in view["phases"] if self._derived(query, p["id"])}
        allowed = {**{pid: ("pass", "hold") for pid in derived - legacy}, **{pid: ("reopen", "hold") for pid in legacy - derived}}
        named = sorted(d["phase_id"] for d in given)
        if named != sorted(allowed) or any(d["action"] not in allowed[d["phase_id"]] for d in given):
            raise PhaseError(f"dispositions must name exactly the phases the cutover changes: the rows pass {sorted(derived - legacy)} "
                             f"(pass or hold), the rows don't pass {sorted(legacy - derived)} (reopen or hold); got "
                             f"{sorted((d['phase_id'], d['action']) for d in given)}")
        return {"phase_id": CUTOVER_PHASE, "dispositions": sorted(given, key=lambda d: d["phase_id"]), "legacy_passed": sorted(legacy)}

    def _unique_acceptance(self, query, pid, acceptance, except_item=None):
        matches = query("SELECT item_id FROM phase_items WHERE arc=? AND phase_id=? AND json_extract(fields_json,'$.acceptance')=?",
                        (self.arc, pid, acceptance))
        if any(item != except_item for (item,) in matches):
            raise PhaseError("duplicate acceptance in phase")

    def _export_event(self, export, actor, generation):
        ev = self.log.transact(lambda tx: tx.event(frm=actor, to=["room"], kind="system", arc=self.arc,
                               body="phase export " + export["status"],
                               meta={"event": "phase_export", "export": export, "generation": generation}))
        self._publish(ev)

    def _outputs(self, view):
        def identities(query, arc):
            counts, ids = {}, {}
            for pid, item in query("SELECT phase_id,item_id FROM phase_items WHERE arc=? ORDER BY phase_id,ordinal", (arc,)):
                ordinal = counts.get(pid, 0)
                ids[(pid, ordinal)] = item
                counts[pid] = ordinal + 1
            return ids
        ids = self._historical(view["cursor"], identities)
        return generated_outputs(view, ids)

    def _plan_export(self, view, previous):
        outputs = self._outputs(view)
        prior_outputs = previous.get("outputs", {})
        _, _, state = self.log.transact(lambda tx: _state(tx.query, self.arc))
        initial_targets = state["source"].get("initial_targets", {})
        trusted = copy.deepcopy(previous.get("trusted", {}))
        interrupted = previous.get("plan", {})
        for provenance in (initial_targets, prior_outputs, interrupted.get("expected", {}), interrupted.get("generated", {})):
            for name, digest in provenance.items():
                alternatives = trusted.setdefault(name, [])
                if digest not in alternatives:
                    alternatives.append(digest)
        expected = {}
        for name in outputs:
            path = _safe(self.repo, name)
            actual = sha(path.read_bytes()) if path.exists() else None
            if actual is not None and actual not in trusted.get(name, []):
                raise PhaseError("manual edit or unmanaged generated output: " + name)
            expected[name] = actual
        retire = copy.deepcopy(interrupted.get("retire", {}))
        for provenance in (prior_outputs, interrupted.get("generated", {})):
            for name, digest in provenance.items():
                alternatives = retire.setdefault(name, [])
                if digest not in alternatives:
                    alternatives.append(digest)
        retire = {name: digests for name, digests in retire.items() if name not in outputs and re.fullmatch(
            r"canon/build-specs/The_Room_p6_Ledger/Phase-" + PHASE_NUM + r"(?:-[A-Za-z0-9-]+)?\.md", name)}
        for name, digests in retire.items():
            self._check_export_target(name, [None, *digests], retirement=True)
        plan = {"cursor": view["cursor"], "expected": expected,
                "generated": {name: sha(raw) for name, raw in outputs.items()}, "retire": retire}
        return outputs, plan, trusted

    def _check_export_target(self, name, allowed, retirement=False):
        path = _safe(self.repo, name)
        if retirement and path != self.repo.resolve() / name:
            raise PhaseError("redirected retirement target: " + name)
        actual = sha(path.read_bytes()) if path.exists() else None
        if actual not in allowed:
            raise PhaseError("manual edit or unmanaged generated output: " + name)
        return path, actual

    def _emit_export(self, outputs, plan):
        # Preflight the entire plan, including retries, before the first file effect.
        for name in outputs:
            self._check_export_target(name, [None, plan["expected"][name], plan["generated"][name]])
        for name, digests in plan.get("retire", {}).items():
            self._check_export_target(name, [None, *digests], retirement=True)
        for name, raw in outputs.items():
            path, actual = self._check_export_target(name, [None, plan["expected"][name], plan["generated"][name]])
            if actual != plan["generated"][name]:
                atomic_write(path, raw)
        for name, digests in plan.get("retire", {}).items():
            path, actual = self._check_export_target(name, [None, *digests], retirement=True)
            if actual is not None:
                path.unlink()

    def render(self, version, actor, generation):
        with self.render_lock:
            view = self.snapshot()
            if version != view["version"]:
                raise PhaseError("render requires the current named version")
            previous = view["export"]
            if previous.get("version") == version and previous.get("plan"):
                plan = previous["plan"]
                frozen = self.snapshot(plan["cursor"])
                outputs = self._outputs(frozen)
            else:
                outputs, plan, trusted = self._plan_export(view, previous)
                self._export_event({"status": "pending", "version": version, "plan": plan,
                                    "outputs": previous.get("outputs", {}), "trusted": trusted}, actor, generation)
            trusted = self.snapshot()["export"].get("trusted", {})
            try:
                self._emit_export(outputs, plan)
                result = {"status": "complete", "version": version, "cursor": plan["cursor"], "plan": plan,
                          "outputs": plan["generated"], "trusted": trusted}
                self._export_event(result, actor, generation)
                return result
            except Exception as error:
                self._export_event({"status": "error", "version": version, "plan": plan,
                                    "outputs": previous.get("outputs", {}), "trusted": trusted, "error": str(error)}, actor, generation)
                raise
