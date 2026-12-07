"""P42-3 one-shot, PLAN ONLY: which Codex threads outside every room's reach the owner's rules (908374) would archive. Pure: it reads nothing,
calls no app-server and has no archive path; the caller hands it the thread list, the registry rows and each room's inventory.

Unowned means the cwd sits outside every room's registry roots AND every workspace root a room reports (configured and persisted), so no
room can hold the thread (revw 911008, 911104). A room's `inventory` is {"complete": bool, "ids": [thread ids it holds, persisted seating
ids included], "roots": [its configured and persisted workspaces]}. Any doubt leaves the thread, counted by reason; while any non-guest room
or the Steward is missing or incomplete, nothing is cleared to archive (`cleared` is empty) and `would_archive` is provisional.
Rules (the owner): (a) last update older than 30 days, any originator; (b) older than 24 h and the session TITLE reads as a room session (a seat
generation name, "ROOM IGNITION", "booted tsar", "tsar MCP", "[room claim", "situation room"). Never the preview, never an age under 24 h,
and only a real updatedAt counts as the age.
"""
import collections
import os
import re

from . import codex

OLD_S, QUIET_S = 30 * 86400, 24 * 3600
SEAT_TITLE = re.compile(r"^\W*[A-Za-z][A-Za-z0-9_]*-(?:cc|cx)\.g\d+\.[A-Za-z0-9_]+")
ROOM_TITLE = re.compile(r"room ignition|booted tsar|tsar mcp|\[room claim|situation room", re.I)


def _stamp(row):
    t = row.get("updatedAt")                    # createdAt proves neither age gate (Fable F4): no updatedAt means unknown age
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not t:
        return None
    return t / 1000 if t > 1e11 else t


def _status(row):
    status = row.get("status")
    return status.get("type") if isinstance(status, dict) else status


def _norm(path):
    return os.path.normcase(os.path.realpath(path)).rstrip("\\/")


def _inside(p, roots):
    return any(p == r or p.startswith(r + os.sep) for r in roots)


def plan(rows, registry, inventories, now):
    """-> {"cleared": ids, "would_archive": ids, "left": Counter, "by_rule": Counter, "owned_remainder": {room: n}, "incomplete": [rooms]}.
    `registry` is registry.load()'s {room id: row}; `inventories` is {room id: inventory or None}, and must also carry "steward": the Steward
    is built in, never a registry row (revw 912572), so it is a required owner whose roots come only from its inventory. `would_archive` is
    provisional while any required room is missing or incomplete: it is not the answer a complete picture would give. A path that will not
    resolve (a cwd or any root) never reads as "unowned": a cwd leaves its thread, a root marks its room incomplete (Fable F3)."""
    rooms = {room: [row["project_dir"], row["room_home"]] for room, row in registry.items()}
    rooms["steward"] = []
    roots, held, incomplete = {}, set(), []
    for room, base in rooms.items():
        roots[room] = list(base)
        if "guest" in room.lower():
            continue
        inv = inventories.get(room)
        ok = (isinstance(inv, dict) and inv.get("complete") is True and isinstance(inv.get("ids"), list)
              and isinstance(inv.get("roots"), list))
        if not ok:
            incomplete.append(room)
            continue
        held.update(i for i in inv["ids"] if isinstance(i, str))
        roots[room] += [p for p in inv["roots"] if isinstance(p, str)]
    for room, rs in list(roots.items()):
        try:
            roots[room] = [_norm(r) for r in rs]
        except (TypeError, ValueError, OSError):
            roots[room] = []
            if room not in incomplete:
                incomplete.append(room)
    by_id = {r["id"]: r for r in rows if r.get("id")}
    left, by_rule, owned, would = collections.Counter(), collections.Counter(), collections.Counter(), []
    for r in rows:
        tid, t, name, cwd = r.get("id"), _stamp(r), str(r.get("name") or ""), r.get("cwd")
        try:
            where = _norm(cwd) if cwd and isinstance(cwd, str) else None
        except (ValueError, OSError):
            where = False
        owners = [room for room, rs in roots.items() if where and _inside(where, rs)]
        if not tid:
            left["no id"] += 1
        elif not cwd or not isinstance(cwd, str):
            left["no cwd"] += 1
        elif where is False:
            left["cwd would not resolve"] += 1
        elif owners:
            if len(owners) == 1:
                owned[owners[0]] += 1
            else:
                left["cwd under more than one room"] += 1
        elif "guest" in f"{name} {cwd}".lower():
            left["guest"] += 1
        elif "stew" in name.lower():                # also covers "steward": owner 913190, run without the Steward's rooms
            left["steward title"] += 1
        elif t is None:
            left["unknown age"] += 1
        elif now - t < QUIET_S:
            left["updated within 24 h"] += 1
        elif _status(r) != "notLoaded":
            left["status not notLoaded (running or unknown)"] += 1
        elif tid in held or codex._ancestor_held(r, by_id, held):
            left["held by a room or an ancestor is"] += 1
        else:
            rule = "a" if now - t > OLD_S else "b" if SEAT_TITLE.match(name) or ROOM_TITLE.search(name) else None
            if rule is None:
                left["no rule matches"] += 1
            else:
                by_rule[rule] += 1
                would.append(tid)
    return {"cleared": [] if incomplete else would, "would_archive": would, "left": left, "by_rule": by_rule,
            "owned_remainder": dict(owned), "incomplete": incomplete}
