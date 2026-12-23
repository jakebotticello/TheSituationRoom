"""The board, from the ROOM LOG (Phase 4 row 3, p4 §5.4). No second store (p7 §14.1, F5): a board change is a
`system` event with `meta.event: "board"`, and the board is those events folded, every pass.

    op        what it does to the item (keyed by `meta.key`)
    add       a new item, section `tobuild`
    done      section `built`
    defer     section `deferred`; refused without a `home` and a `trigger`
    skip      section `skipped`; refused without a `home` and a `trigger`
    claim     the claimer becomes its owner
    verify    provenance becomes `verified by <chair>`

Who writes: a room chair through `room.board` (mcp.py); a relay seat through claude-hooks\\board.py, whose
per-session JSON (`boards\\<harness_id>.json`, read 2026-09-20: {harness_id, sid, seat, instance, arc, items:[{id,
section, lede, summary, added_utc, moved_utc, home, trigger, reason}]}) the daemon imports once per change. The
files stay (Phase 4 row 6); the log is the source the panel reads.
"""
import json
import os
import re

from . import config, db, resolve

SECTIONS = ("built", "tobuild", "deferred", "skipped")
SECTION_OF = {"add": "tobuild", "done": "built", "defer": "deferred", "skip": "skipped"}
OP_OF = {s: op for op, s in SECTION_OF.items()}
OPS = tuple(SECTION_OF) + ("claim", "verify")
FIELDS = ("lede", "summary", "home", "trigger", "reason")
# P23-269 S3a: an outside temp path an item owns, and the OC's reason it is still there. A chair's room.board sets them; the
# relay importer copies FIELDS only, so a relay file never can.
TEMP_FIELDS = ("temp_path", "temp_blocker")
CLOSE_OPS = ("done", "skip")                                  # the two ways an item leaves the work queue for good; defer keeps it open
CLOSE_SECTIONS = tuple(SECTION_OF[op] for op in CLOSE_OPS)
_LOCAL_PATH = re.compile(r'[A-Za-z]:[\\/][^<>:"|?*\x00-\x1f]+')       # a drive path; no stream (`:`), wildcard or control character


class BoardError(ValueError):
    pass


def temp_path_ok(path):
    """A registered temp path, judged BEFORE it is stored and before every probe: a literal local drive path (no share, device
    or `..`), and the existing resolver fence must locate it outside every secret root, links followed. A fence error refuses
    by name: never a path judged by a fence that could not run."""
    if not (isinstance(path, str) and len(path) <= 260 and _LOCAL_PATH.fullmatch(path)
            and resolve.local_form(path) == path and ".." not in re.split(r"[\\/]", path)):
        raise BoardError(f"temp_path must be a literal local drive path (C:\\..., at most 260 characters, no '..'), got {path!r}")
    try:
        found = resolve.real(path)
        reach = resolve.key_reach(found, walker=True) or resolve.Roots(None).root_of(found) in (resolve.SECRET, resolve.HOLDS_SECRET)
    except Exception as e:      # noqa: BLE001 — any fence failure refuses; "no secret found" needs the fence to have run
        raise BoardError(f"temp_path {path!r}: the path fence could not judge it ({type(e).__name__}); refused") from None
    if reach:
        raise BoardError(f"temp_path {path!r} reaches a protected root; refused")
    return path


def temp_receipt(path):
    """The close check for a registered temp path, shared by room.board and the relay importer: -> the receipt the room stamps
    on the close, or BoardError. It says the PATH IS ABSENT now, not that bytes were deleted. Present, or any answer but
    not-found (a denied or unreadable parent), is no receipt."""
    temp_path_ok(path)
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return {"path": path, "absent": True, "basis": "path absent at close"}
    except OSError as e:
        raise BoardError(f"temp_path {path!r} cannot be verified absent ({type(e).__name__}); no receipt") from None
    raise BoardError(f"temp_path {path!r} still exists: clean it up, or the OC records a temp_blocker and the item is deferred")


def temp_rules(op, item, stored, who, oc):
    """The temp fields of one room.board write, against the STORED row `stored` (None on an add), never the request's word for
    it. -> the extra event meta (a receipt on a close), or BoardError. A close (done, skip) of a row with a stored path needs
    the room's own path-absence receipt, blocker or not: a blocker keeps a present path outstanding and never forges a receipt."""
    path, blocker = item.get("temp_path"), item.get("temp_blocker")
    held = (stored or {}).get("temp_path")
    closing = op in CLOSE_OPS
    if closing and (path or blocker):
        raise BoardError(f"{op} takes no temp_path or temp_blocker: register them before the close")
    if path and path != held:
        if held:
            raise BoardError(f"{stored['key']} already has the temp path {held!r}: one outside path per item, file another item")
        if stored and (stored["section"] in CLOSE_SECTIONS or stored.get("owner") != who):
            raise BoardError("temp_path is set once, by the owner of an open item")
        temp_path_ok(path)
    if blocker:
        _blocker_ok(blocker, held, oc)
    return {"temp_receipt": temp_receipt(held)} if closing and held else {}


def _blocker_ok(blocker, held, oc):
    """The OC's temp_blocker: only a verified OC, only on an item that has a path, at most 200 characters."""
    if not oc:
        raise BoardError("temp_blocker is the OC's")
    if not held:
        raise BoardError("temp_blocker needs the item's temp_path first")
    if len(blocker) > 200:
        raise BoardError("temp_blocker is at most 200 characters")


def check(op, key, item, strict=True):
    """The rules a writer meets, said by name. -> the item's fields, cleaned. `strict=False` is the importer's: a
    relay seat's file is mirrored as it is (65 of 389 items on 9-23 were deferred without a trigger), and flagged."""
    if op not in OPS:
        raise BoardError(f"op must be one of {list(OPS)}, got {op!r}")
    item = {k: v for k, v in (item or {}).items() if k in FIELDS + TEMP_FIELDS and isinstance(v, str) and v.strip()}
    if op == "add" and not item.get("lede"):
        raise BoardError("add needs a lede")
    if op != "add" and not key:
        raise BoardError(f"{op} needs the item's key")
    if strict and op in ("defer", "skip") and not (item.get("home") and item.get("trigger")):
        raise BoardError(f"{op} needs a home and a trigger: a deferral without both is forgetting (The Governor)")
    return item


def record(log, store, frm, arc, op, key, item, strict=True, **meta):
    item = check(op, key, item, strict)
    return db.record(log, store, frm=frm, to=["room"], kind="system", arc=arc,
                     body=f"board {op} {key}" + (f": {item['lede']}" if item.get("lede") else ""),
                     meta=dict(meta, event="board", op=op, key=key, project=arc, item=item))


def _sets_owner(m):
    """Whether a board event moves its item's owner: an `add`, or an import (oc g49 room:32341, oc g56 room:38409). A claim
    moves it too, to its author (build_board). The room tool stamps `owner` on every op, so a done/defer/skip/verify's
    owner is ignored here: the log keeps what was sent, and the fold decides what it means."""
    return bool(m.get("owner")) and (m.get("op") == "add" or bool(m.get("source_file")))


def events(store):
    """The room's board events by seq. From the store's ("event","board") index, not a scan of every event; the bucket is
    in first-sight order and a republished event can take a new seq, so the sort stays (REV room:163019)."""
    evs = [e for e in store.bucket(("event", "board")) if (e.get("source") or {}).get("type") == "room"]
    return sorted(evs, key=lambda e: e.get("seq") or 0)


def next_key(store, chair):
    n = sum(1 for e in events(store) if e["meta"].get("op") == "add" and e["meta"]["key"].startswith(chair + "#"))
    return f"{chair}#{n + 1}"


def import_files(store, log, directory=None, decls=None):
    """Each relay seat's board JSON -> board events, once per change: an item whose (section, lede, owner) already
    matches its newest event imports nothing. The owner is the seat's DECLARED instance: the file's own, else its
    librarian declaration by harness_id (`decls`: the caller's roster.load_declarations(), {} when it has none), else
    the id's first 8 (oc#26: a file made before its seat declared held 82 of cxu's items under "01a0d3db"). Its arc
    comes the same way. The NEWEST change to a key wins: a relay item whose own stamp (moved_utc, else added_utc) is
    not newer than the key's newest event is not re-imported over it, so a room chair's later `done` is never reverted
    by a stale file (oc#26). -> (events made, problems)."""
    if not (directory or config.BOARDS_DIR):
        return [], []                                   # P49-13: no boards folder is set, so there is nothing to import and nothing missing
    d = str(directory or config.BOARDS_DIR)
    if not os.path.isdir(d):
        return [], [f"boards dir not found: {d}"]
    decls = decls or {}
    latest = {}
    for e in events(store):
        m = e["meta"]
        was = latest.get(m["key"], {})
        mover = e.get("from") if m["op"] in ("done", "defer", "skip") and not m.get("source_file") else None
        latest[m["key"]] = {"section": SECTION_OF.get(m["op"], was.get("section")),
                            "lede": m["item"].get("lede") or was.get("lede"),
                            "owner": (m["owner"] if _sets_owner(m) else mover) or was.get("owner"),
                            "arc": (m.get("project") if _sets_owner(m) else None) or was.get("arc"), "ts": e.get("ts"),
                            "imported": bool(m.get("source_file")),
                            "temp": m["item"].get("temp_path") or was.get("temp")}   # kept through events that omit it, replay included
    made, problems = [], []
    for name in sorted(os.listdir(d)):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, name), encoding="utf-8") as fh:
                b = json.load(fh)
        except (OSError, ValueError) as e:
            problems.append(f"{name}: {type(e).__name__}: {e}")
            continue
        if not isinstance(b, dict) or not isinstance(b.get("items"), list):
            problems.append(f"{name}: not a board (no items list)")
            continue
        hid = b.get("harness_id") or name[:-5]
        decl = decls.get(hid) or {}
        owner = b.get("instance") or decl.get("instance") or hid[:8]
        arc = b.get("arc") or decl.get("arc") or config.ROOM_ARC
        for it in b["items"]:
            section, key = it.get("section"), f"{hid}#{it.get('id')}"
            if section not in OP_OF:
                problems.append(f"{name}: item {it.get('id')} has section {section!r}")
                continue
            was = latest.get(key)
            if was and (was["section"], was["lede"], was["owner"], was["arc"]) == (section, it.get("lede"), owner, arc):
                continue
            stamp = it.get("moved_utc") or it.get("added_utc")
            declared_owner = was and was["imported"] and (was["section"], was["lede"]) == (section, it.get("lede")) \
                and (was["owner"], was["arc"]) != (owner, arc)
            if was and stamp and was.get("ts") and stamp <= was["ts"] and not declared_owner:
                continue                      # the room's change to this key is newer than the file's: it stands
            broke = section in ("deferred", "skipped") and not (it.get("home") and it.get("trigger"))
            try:
                # a close of a row with a registered outside path meets the same check as room.board's; a refusal tables the item
                receipt = temp_receipt(was["temp"]) if section in CLOSE_SECTIONS and was and was.get("temp") else None
                ev = record(log, store, owner, arc, OP_OF[section], key, {k: it.get(k) for k in FIELDS}, strict=False,
                            owner=owner, session=hid, source_file=name,
                            **({"no_home_or_trigger": True} if broke else {}), **({"temp_receipt": receipt} if receipt else {}))
            except BoardError as e:
                problems.append(f"{name}: item {it.get('id')}: {e}")
                continue
            made.append(ev)
            latest[key] = {"section": section, "lede": it.get("lede"), "owner": owner, "arc": arc,
                           "ts": ev.get("ts"), "imported": True, "temp": was.get("temp") if was else None}
    return made, problems


def show(view, arc, owner=None, last=0):
    """A chair's READ of the board (`room.board` op show, oc room:6961): the arc's slice of `view`, which is
    build_board's own output, so the cockpit and a chair see one fold. TO BUILD, DEFERRED and SKIPPED in full, one line
    each (key · owner · lede, plus home and trigger where set); BUILT as counts per owner, plus the newest `last`."""
    items = [it for b in view["boards"] if b["arc"] == arc and (owner is None or b["instance"] == owner)
             for it in b["items"]]

    def line(it):
        extra = [f"{k} {it[k]}" for k in ("home", "trigger") if it.get(k)]
        if it.get("temp_path") and it["section"] in ("tobuild", "deferred"):       # an outside path still owed (P23-269 S3a)
            extra.append(f"temp {it['temp_path']} " + (f"OC-HELD: {it['temp_blocker']}" if it.get("temp_blocker") else "OPEN"))
        return " · ".join([it["key"], str(it["owner"]), it.get("lede") or "", *extra])

    out = {"arc": arc, **{s: [line(it) for it in items if it["section"] == s] for s in ("tobuild", "deferred", "skipped")}}
    built = [it for it in items if it["section"] == "built"]
    counts = {}
    for it in built:
        counts[it["owner"]] = counts.get(it["owner"], 0) + 1
    newest = sorted(built, key=lambda it: it.get("moved_utc") or "", reverse=True)[:last]
    out["built"] = {"counts": counts, "last": [" · ".join([it["key"], str(it["owner"]), it.get("lede") or ""])
                                               for it in newest]}
    return out


def build_board(events, roster=(), problems=None):
    """The board, folded from the log: one entry per owner, in the shape the board panel draws."""
    items = {}
    for e in sorted((e for e in events if (e.get("source") or {}).get("type") == "room"
                     and (e.get("meta") or {}).get("event") == "board"), key=lambda e: e.get("seq") or 0):
        m = e["meta"]
        it = items.setdefault(m["key"], {"key": m["key"], "id": m["key"].rsplit("#", 1)[-1], "section": "tobuild",
                                         "owner": m.get("owner") or e.get("from"), "session": m.get("session"),
                                         "project": m.get("project"), "added_utc": e.get("ts"),
                                         "provenance": f"claimed by {e.get('from')}", "source": "relay"
                                         if m.get("source_file") else "room"})
        it.update({k: v for k, v in m["item"].items() if v})
        it["moved_utc"] = e.get("ts")
        it.setdefault("events", []).append({"op": m["op"], "id": e.get("id"), "by": e.get("from")})   # the row's own evidence
        # A room move transfers an unclaimed relay item to its mover. A claim remains authoritative.
        if _sets_owner(m) and not it.get("claimed_by"):
            it["owner"], it["project"] = m["owner"], m.get("project") or it["project"]
        elif m["op"] in ("done", "defer", "skip") and not m.get("source_file") and it["source"] == "relay" \
                and not it.get("claimed_by"):
            it["owner"] = e.get("from")
        if m["op"] in SECTION_OF:
            it["section"] = SECTION_OF[m["op"]]
            it["no_home_or_trigger"] = bool(m.get("no_home_or_trigger"))
        elif m["op"] == "claim":
            # CLAIMED has one owner, here (occ S1, oc room:9976): a claim op's author, nothing else. A relay seat's imported
            # item has an owner but no claim; seats calls that the seat's TASK, a different word for a different thing.
            it["owner"] = it["claimed_by"] = e.get("from")
        elif m["op"] == "verify":
            it["provenance"] = f"verified by {e.get('from')}"
    live = {r.get("session_id") for r in roster} | {r.get("chair") for r in roster if r.get("chair")}
    # One board per (owner, arc), never per owner: an owner's first item decided the arc of ALL its items before, so oc's
    # items of one arc sat under another arc's board (its oldest, imported from an old relay board) and the page's
    # per-arc filter hid every one of them (oc room:5445).
    boards = {}
    for it in items.values():
        b = boards.setdefault((it["owner"], it["project"]), {"instance": it["owner"], "arc": it["project"], "items": [],
                                                             "live": it["owner"] in live or it["session"] in live})
        b["items"].append(it)
    out = []
    for b in boards.values():
        b["counts"] = {s: sum(1 for it in b["items"] if it["section"] == s) for s in SECTIONS}
        out.append(b)
    out.sort(key=lambda b: (not b["live"], b["instance"]))
    # Said on every pass, not only the one that imported them: a seat's deferral without a home and a trigger.
    unruled = sum(1 for it in items.values() if it.get("no_home_or_trigger"))
    problems = list(problems or []) + ([f"{unruled} item(s) deferred or skipped without a home and a trigger"] if unruled else [])
    return {"dir": "room log", "error": "; ".join(problems) if problems else None, "sections": list(SECTIONS),
            "boards": out}
