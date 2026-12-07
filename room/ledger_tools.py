"""The ledger's compact read tools (orch#155, owner room:657343/657815): pure projections over Ledger.read(), so a handoff
reconciliation fits in a few KB. The `phase` tool's show and history are untouched; these never export or replay history.

A page sequence is NOT a snapshot: every page carries the ledger `version` and `cursor`, and a caller that sees the version
change between pages restarts its reconciliation.
"""
import re

from .phases import BOARD_KEY, ITEM_ID, PhaseError

NAME_B, ACCEPT_B, EVIDENCE_B = 70, 160, 240
LIMIT, LIMIT_MAX, HISTORY_LIMIT, HISTORY_MAX = 15, 50, 20, 100
ORDINAL_CURSOR = re.compile(r"(0|[1-9][0-9]*):(0|[1-9][0-9]*)")


def clip(text, size):
    """-> (text, cut): at most `size` UTF-8 bytes, cut on a character boundary, the ellipsis counted in the budget."""
    text = text if isinstance(text, str) else ""
    raw = text.encode()
    if len(raw) <= size:
        return text, False
    return raw[:size - 3].decode("utf-8", "ignore") + "…", True


def limit_of(value, default, maximum):
    if value is None:
        return default
    if type(value) is not int or not 1 <= value <= maximum:
        raise PhaseError(f"limit must be an integer from 1 to {maximum}")
    return value


def phase_of(value):
    if type(value) is not int or value < 0:
        raise PhaseError("phase requires a non-negative integer")
    return value


def after_ordinal(value):
    """'phase:ordinal' -> (phase, ordinal), or None for no cursor; anything else is refused by name."""
    if value is None:
        return None
    match = ORDINAL_CURSOR.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise PhaseError("after must be a cursor this tool returned, like 23:41")
    return int(match.group(1)), int(match.group(2))


def item_of(value):
    if not isinstance(value, str) or not ITEM_ID.fullmatch(value):
        raise PhaseError("item requires an item id such as P19-104")
    return value


def states(view):
    """{(phase, acceptance): live record} of the check/defer rulings that still describe their item."""
    return {(r["phase"], r["observation"]): r for r in view["observed"]}


def state_of(record):
    return "open" if record is None else "deferred" if record.get("deferred") else "checked"


def items(data):
    """Every item in (phase, stored ordinal) order: [(phase, ordinal, item dict, state, live record)]."""
    live, out = states(data["view"]), []
    for phase in data["view"]["phases"]:
        for item in phase["observations"]:
            record = live.get((phase["id"], item["acceptance"]))
            pid, ordinal = data["ordinals"][item["item_id"]]
            out.append((pid, ordinal, item, state_of(record), record))
    return sorted(out, key=lambda row: (row[0], row[1]))


def counts(rows):
    out = {"open": 0, "checked": 0, "deferred": 0}
    for row in rows:
        out[row[3]] += 1
    return out


def row_of(pid, item, state):
    name, cut_name = clip(item["name"], NAME_B)
    accept, cut_accept = clip(item["acceptance"], ACCEPT_B)
    row = {"phase": pid, "item_id": item["item_id"], "revision": item["revision"], "state": state, "name": name,
           "acceptance": accept, "board_keys": item["board_keys"]}
    if cut_name or cut_accept:
        row["clipped"] = True
    return row


def page(rows, after, limit, make):
    """One page of the ordered rows given: total is the whole set, shown this page, next the cursor of its last row."""
    start = after_ordinal(after)
    later = [r for r in rows if start is None or (r[0], r[1]) > start]
    shown = later[:limit]
    return {"total": len(rows), "shown": len(shown),
            "next": f"{shown[-1][0]}:{shown[-1][1]}" if shown and len(later) > len(shown) else None,
            "rows": [make(r) for r in shown]}


def opened(data, limit=None, after=None):
    limit = limit_of(limit, LIMIT, LIMIT_MAX)
    rows = items(data)
    open_rows = [r for r in rows if r[3] == "open"]
    out = page(open_rows, after, limit, lambda r: row_of(r[0], r[2], r[3]))
    return dict(out, counts=counts(rows), version=data["view"]["version"], cursor=data["view"]["cursor"])


def phase(data, number, limit=None, after=None):
    number = phase_of(number)
    defined = [p for p in data["view"]["phases"] if p["id"] == number]
    if not defined:
        raise PhaseError(f"unknown phase {number}")
    limit = limit_of(limit, LIMIT_MAX, LIMIT_MAX)
    rows = [r for r in items(data) if r[0] == number]
    out = page(rows, after, limit, lambda r: row_of(r[0], r[2], r[3]))
    passed = any(p["phase"] == number for p in data["view"]["passed"])
    return dict(out, phase=number, name=defined[0].get("name"), counts=dict(counts(rows), total=len(rows)), passed=passed,
                version=data["view"]["version"], cursor=data["view"]["cursor"])


QUERY_KEYS = frozenset({"phase_id", "item_id", "state", "board_key", "text", "in", "fields", "full", "limit", "after"})
QUERY_FIELDS = ("item_id", "phase_id", "ordinal", "name", "description", "acceptance", "board_keys", "state", "home", "trigger",
                "row_version", "revision")
DEFAULT_FIELDS = ("item_id", "phase_id", "state", "name", "acceptance", "board_keys", "row_version")
TEXT_FIELDS = ("name", "description", "acceptance", "home", "trigger")
STATES = ("open", "checked", "deferred")


def _many(value, name, ok, what):
    """A filter given as one value or a list of them -> a set, or None for no filter; any value that fails `ok` is refused by name."""
    if value is None:
        return None
    values = value if isinstance(value, list) else [value]
    if not values or not all(ok(v) for v in values):
        raise PhaseError(f"{name} requires {what}, or a non-empty list of them")
    return set(values)


def query(data, a):
    """Rows of the ledger filtered on any field: phase_id, item_id and state (each one value or a list), board_key (a membership),
    text (a case-insensitive substring of the `in` fields, default all of them). Ordered (phase, stored ordinal) and paged by an
    `after` this tool returned. Every row field comes from the phase_state row except name/description/acceptance/board keys, which are
    the item's own. `counts` is the whole filtered set by state, never just the page."""
    extra = sorted(set(a) - QUERY_KEYS)
    if extra:
        raise PhaseError(f"query does not take {extra}; it takes {sorted(QUERY_KEYS)}")
    phases = _many(a.get("phase_id"), "phase_id", lambda v: type(v) is int and v >= 0, "a non-negative integer")
    ids = _many(a.get("item_id"), "item_id", lambda v: isinstance(v, str) and ITEM_ID.fullmatch(v), "an item id such as P19-104")
    states = _many(a.get("state"), "state", lambda v: v in STATES, "open, checked or deferred")
    key = a.get("board_key")
    if key is not None and not (isinstance(key, str) and BOARD_KEY.fullmatch(key)):
        raise PhaseError("board_key requires a board key such as oc#312")
    text = a.get("text")
    if text is not None and not (isinstance(text, str) and text.strip()):
        raise PhaseError("text requires a non-empty string")
    where = a.get("in", list(TEXT_FIELDS))
    if not isinstance(where, list) or not where or not set(where) <= set(TEXT_FIELDS):
        raise PhaseError(f"in requires a non-empty list of {list(TEXT_FIELDS)}")
    fields = a.get("fields", list(DEFAULT_FIELDS))
    if not isinstance(fields, list) or not fields or not set(fields) <= set(QUERY_FIELDS):
        raise PhaseError(f"fields requires a non-empty list of {list(QUERY_FIELDS)}")
    if type(a.get("full", False)) is not bool:
        raise PhaseError("full requires true or false")
    limit = limit_of(a.get("limit"), LIMIT, LIMIT_MAX)
    known = {p["id"] for p in data["view"]["phases"]}
    if phases and not phases <= known:
        raise PhaseError(f"unknown phase {sorted(phases - known)}")
    rows = []
    for pid, ordinal, item, _, _ in items(data):
        col = data["columns"].get(item["item_id"])
        if col is None:
            raise PhaseError(f"the row state projection has no {item['item_id']}; nothing is guessed")
        row = dict(item, phase_id=pid, ordinal=ordinal, state=col["state"], home=col["home"], trigger=col["trigger"],
                   row_version=col["row_version"])
        if ((phases and pid not in phases) or (ids and row["item_id"] not in ids) or (states and row["state"] not in states)
                or (key and key not in row["board_keys"])
                or (text and not any(text.lower() in (row[f] or "").lower() for f in where))):
            continue
        rows.append((pid, ordinal, row))
    counts = {s: sum(r[2]["state"] == s for r in rows) for s in STATES}

    def make(r):
        out = {}
        for f in fields:
            value = r[2][f]
            if f in ("name", "acceptance") and not a.get("full") and isinstance(value, str):
                value, cut = clip(value, NAME_B if f == "name" else ACCEPT_B)
                if cut:
                    out["clipped"] = True
            out[f] = value
        return out
    done = {p["phase"] for p in data["view"]["passed"]}
    return dict(page(rows, a.get("after"), limit, make), counts=counts,
                passed=sorted({r[0] for r in rows} & done), version=data["view"]["version"], cursor=data["view"]["cursor"])


def evidence_of(record):
    if record is None:
        return None
    keep = {k: record[k] for k in ("by", "at", "authority", "deferred", "home", "trigger") if k in record}
    keep["evidence"] = record.get("evidence")
    return keep


def history_row(row):
    record = row["record"] if isinstance(row["record"], dict) else {}
    evidence, cut = clip(record.get("evidence"), EVIDENCE_B)
    out = {"cursor": row["cursor"], "kind": row["kind"], "phase": row["phase_id"], "item": row["item_id"],
           "revision": row["revision"], "by": record.get("by"), "at": record.get("at"), "evidence": evidence}
    if cut:
        out["clipped"] = True
    return out


def item(data, item_id):
    item_id = item_of(item_id)
    found = next((row for row in items(data) if row[2]["item_id"] == item_id), None)
    if found is None:
        raise PhaseError(f"unknown item {item_id}")
    pid, _, it, state, record = found
    recent = [history_row(r) for r in data["history"] if r["item_id"] == item_id][-10:]
    return {"phase": pid, "item_id": item_id, "revision": it["revision"], "row_version": data["columns"][item_id]["row_version"],
            "state": state, "name": it["name"],
            "description": it["description"], "acceptance": it["acceptance"], "board_keys": it["board_keys"],
            "evidence": evidence_of(record), "history": recent,
            "version": data["view"]["version"], "cursor": data["view"]["cursor"]}


def history(data, item_id=None, phase_id=None, after=None, limit=None):
    limit = limit_of(limit, HISTORY_LIMIT, HISTORY_MAX)
    if after is not None and (type(after) is not int or after < 1):
        raise PhaseError("after must be a ruling pos this tool returned")
    if item_id is not None:
        item_of(item_id)
    if phase_id is not None:
        phase_of(phase_id)
    # `pos` is a ruling's 1-based place in the whole history, before any filter. A ruling's `cursor` is its event rowid and every
    # imported ruling shares the import's, so it cannot page; the history only appends, so a pos stays put.
    rows = [(pos, r) for pos, r in enumerate(data["history"], 1) if (item_id is None or r["item_id"] == item_id)
            and (phase_id is None or r["phase_id"] == phase_id) and (after is None or pos > after)]
    shown = rows[:limit]
    return {"total": len(rows), "shown": len(shown), "next": shown[-1][0] if len(rows) > len(shown) else None,
            "rows": [dict(history_row(r), pos=pos) for pos, r in shown], "version": data["view"]["version"],
            "cursor": data["view"]["cursor"]}


def _landing_row(key, landings, flagged=False):
    return dict({"key": key, "landings": [f"{x['id']}@{str(x['sha'])[:12]}" for x in landings[:3]], "more": max(0, len(landings) - 3)},
                **({"keyless": True} if flagged else {}))


def pending(result, cutoff=None):
    """-> (keyed, keyless, error) from a windowed ledger.phase_snapshot (orch#178). `keyed`: every in-window entry that still carries
    landings after the snapshot dropped what a later check, defer or amend dealt with, WHETHER OR NOT it has a home, and whose key is a
    board key: these block the predecessor's retirement. `keyless`: file-only landings and entries whose key is not a board key (listed
    under that original key), which no ledger mutation can clear: flagged, never blocking. A snapshot that
    failed is `error` and both lists are empty, so the caller must not read it as zero. `cutoff`: the predecessor's promotion place in
    the log; a landing whose change row is newer is the successor's and is dropped (phase_snapshot's own `upto` would also hide the
    predecessor's later ledger rulings, so it is not used)."""
    if result.get("error"):
        return [], [], str(result["error"])
    old = (lambda x: True) if cutoff is None else (lambda x: int(str(x["id"]).removeprefix("room:")) <= cutoff)
    pairs = [(e["key"], [x for x in e["landings"] if old(x)]) for e in result["entries"]]
    keyed = sorted((_landing_row(key, landings) for key, landings in pairs if landings and BOARD_KEY.fullmatch(key)),
                   key=lambda r: r["key"])
    # A key the ledger can never hold (no check, defer or amend can name it) would block the predecessor forever: it is listed
    # under its own key, flagged, and never blocks.
    keyless = [_landing_row(key, landings, True) for key, landings in pairs if landings and not BOARD_KEY.fullmatch(key)]
    keyless += [_landing_row(f"keyless:{c['id']}", [c], True) for c in result["file_only"] if old(c)]
    return keyed, keyless, None


def unhomed(result, kind, after, limit, cutoff=None):
    """Rows from ledger.phase_snapshot's entries: kind 'board' = open board rows (state tobuild) with no ledger home;
    'landings' = entries with landings in the snapshot's window and no home, plus the file-only landing rows; 'pending' = what
    blocks a predecessor's retirement (`pending`), keyless rows marked, `blocking` counting the keyed ones."""
    if kind not in ("board", "landings", "pending"):
        raise PhaseError("kind must be board, landings or pending")
    limit = limit_of(limit, LIMIT, LIMIT_MAX)
    if after is not None and (not isinstance(after, str) or not after):
        raise PhaseError("after must be a key this tool returned")
    if result.get("error"):
        raise PhaseError("the advisory is unavailable: " + str(result["error"]))
    if kind == "board":
        rows = [{"key": e["key"]} for e in result["entries"] if not e["homes"] and e["state"] == "tobuild"]
    elif kind == "pending":
        keyed, keyless, _ = pending(result, cutoff)
        rows = keyed + keyless
    else:
        rows = []
        for e in result["entries"]:
            if e["landings"] and not e["homes"]:
                rows.append({"key": e["key"], "landings": [f"{x['id']}@{x['sha'][:12]}" for x in e["landings"][:3]],
                             "more": max(0, len(e["landings"]) - 3)})
        rows += [{"key": f"file-only:{c['id']}", "landings": [f"{c['id']}@{str(c.get('sha'))[:12]}"], "more": 0}
                 for c in result["file_only"]]
    rows.sort(key=lambda r: r["key"])
    later = [r for r in rows if after is None or r["key"] > after]
    shown = later[:limit]
    source = result.get("source") or {}
    return {"kind": kind, "total": len(rows), "shown": len(shown),
            "next": shown[-1]["key"] if len(later) > len(shown) else None, "rows": shown,
            "window": result.get("window"), "version": source.get("version"), "cursor": source.get("cursor"),
            **({"blocking": sum(1 for r in rows if not r.get("keyless"))} if kind == "pending" else {})}
