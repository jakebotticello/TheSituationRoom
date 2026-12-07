"""The Steward room's chair rename, `oc` -> `stew` (the owner's order, orch 747523, revw PLAN YES 751841).

    chair_rename.run(stores)    at boot, inside seatreg.boot, before any adapter or poller: the persisted stores keyed by chair
                                move `oc` to `stew`, or nothing happens

Only the Steward room's STATE files move. The log is never rewritten: its events keep `oc`, and the folds file them under
roomconfig.canonical_chair, so an old ack, claim or epoch still counts for `stew`. Not touched: room.db, codex_appservers.json
(keyed by pid and start time), the outbox letters (they keep their sender and delivery id), chair_tokens.json (the old `oc` token
dies with the id; a `stew` token is minted at its first spawn) and worktree_owners.json (the Steward has no worktrees).

P45-18 (G113): the same move, `oc` -> `orch`, for any other room except tsar, but only when it is REQUESTED: `seat op=rename at_boot=true`
(seatreg) writes the marker {from: oc, to: orch, room: <this room>} after its own checks, and this run applies it at the next boot.
No marker, no move: a room that holds `oc` is never renamed by itself. The generation count continues (the seating row and the
handoff table just move key); the old `oc` token dies and `orch` mints a fresh one at its first spawn; unread `oc` mail is dropped.

THE MARKER chair_rename.json, written first beside seats.json, says a rename is under way: {from, to, room}. Each store's step is
one atomic write and is its own idempotent no-op once `stew` is there, so a crash after any step reruns to completion; the marker
goes last. A boot REFUSES by name, before it seats anything, on a marker that will not read or names another pair, on `oc` and
`stew` both in one store, and on a store that will not read. A registry holding neither name (a fresh room) or only `stew` is
nothing to do.
"""
import copy
import os
import pathlib
from functools import partial

from . import jsonstore
from .roomconfig import NEW_ROOM_OC, STEWARD_ID as NEW, STEWARD_OLD_ID as OLD, RoomConfigError

MARKER = "chair_rename.json"
ROOM = "steward"
WANT = {"from": OLD, "to": NEW, "room": ROOM}


def want(room):
    """The one marker `room` may carry: the Steward's oc -> stew, or any other room's oc -> orch (a request, never automatic)."""
    return WANT if room == ROOM else {"from": OLD, "to": NEW_ROOM_OC, "room": room}


class RenameError(RoomConfigError):
    """The rename cannot proceed; the boot stops with this text."""


def _load(path):
    """-> the store's data, {} when the file is absent; a file that will not read is a refusal by name."""
    if not os.path.exists(path):
        return {}
    try:
        data = jsonstore.load(path, strict=True)
    except (OSError, ValueError) as e:
        raise RenameError(f"chair rename: {path} will not read ({type(e).__name__}: {e}); not booting") from e
    if not isinstance(data, dict):
        raise RenameError(f"chair rename: {path} is not a JSON object; not booting")
    return data


PAIR = (OLD, NEW)       # every edit below takes the pair it moves as `mv` (old, new); the Steward's is the default


def _rekey(table, where, mv=PAIR):
    """`table` with the key `old` renamed to `new`, in place of its position; -> (table, changed). Both present is a refusal."""
    old, new = mv
    if not isinstance(table, dict) or old not in table:
        return table, False
    if new in table:
        raise RenameError(f"chair rename: {where} holds both {old!r} and {new!r}; not booting")
    return {(new if k == old else k): v for k, v in table.items()}, True


def _names(items, where, mv=PAIR):
    """A list of chair names with `old` renamed to `new` (first place kept, no duplicate); -> (list, changed)."""
    old, new = mv
    if not isinstance(items, list) or old not in items:
        return items, False
    if new in items:
        raise RenameError(f"chair rename: {where} holds both {old!r} and {new!r}; not booting")
    return [new if c == old else c for c in items], True


def _field(rows, where, mv=PAIR):
    """Each row of a {id: row} table whose `chair` is `old`; -> changed."""
    changed = False
    for key, row in (rows.items() if isinstance(rows, dict) else ()):
        if isinstance(row, dict) and row.get("chair") == mv[0]:
            row["chair"] = mv[1]
            changed = True
    return changed


def _seats(d, where, mv=PAIR):
    if "chairs" not in d:
        return False
    d["chairs"], changed = _rekey(d["chairs"], where + ".chairs", mv)
    return changed


def _top(d, where, mv=PAIR):
    new, changed = _rekey(d, where, mv)
    if changed:
        d.clear()
        d.update(new)
    return changed


def _huddle(d, where, mv=PAIR):
    changed = False
    for arc, row in d.items():
        if isinstance(row, dict):
            row["members"], did = _names(row.get("members"), f"{where}[{arc}]", mv)
            changed = changed or did
    return changed


def _requests(d, where, mv=PAIR):
    changed = _field(d.get("requests"), where, mv) | _field(d.get("late"), where, mv) | _field(d.get("reviews"), where, mv)
    for table in ("holds", "targets"):
        if isinstance(d.get(table), dict):
            d[table], did = _rekey(d[table], f"{where}.{table}", mv)
            changed = changed or did
    return changed


def _lifecycle(d, where, mv=PAIR):
    if not isinstance(d.get("_handoffs"), dict):
        return False
    d["_handoffs"], changed = _rekey(d["_handoffs"], where + "._handoffs", mv)
    return changed


def _layout(d, where, mv=PAIR):
    changed = False
    for window in d.get("windows") or ():
        if isinstance(window, dict) and "chairs" in window:
            window["chairs"], did = _names(window["chairs"], where, mv)
            changed = changed or did
    return changed


def _step(path, edit):
    """One store: edit a detached copy and write it once, only when it changed. -> whether it wrote."""
    data = _load(path)
    before = copy.deepcopy(data)
    if edit(data, str(path)) and data != before:
        jsonstore.write_atomic(path, data)
        return True
    return False


def _marker(path, wanted=WANT):
    """-> True when a rename was under way (a valid marker), False when there is none; a marker that is not this rename is a refusal."""
    if not os.path.exists(path):
        return False
    got = _load(path)
    if got != wanted:
        raise RenameError(f"chair rename: {path} says {got!r}, not {wanted!r}; not booting")
    return True


def run(seats_path, room=ROOM):
    """The persisted stores sit beside the seat registry, as seatreg._reconcile already finds seating.json. `room` is this room's id:
    the Steward's move is automatic, any other room's runs only on its marker (a request).
    -> a boot-event note, or None when there was nothing to do."""
    wanted = want(room)
    old, new = wanted["from"], wanted["to"]
    seats = pathlib.Path(seats_path)
    stores = {"seating": seats.with_name("seating.json"), "titles": seats.with_name("chair_titles.json"),
              "huddle": seats.with_name("huddle.json"), "requests": seats.with_name("requests.json"),
              "hidden": seats.with_name("hidden_seats.json"), "lifecycle": seats.with_name("lifecycle.json"),
              "layouts": seats.with_name("layouts")}
    marker = seats.with_name(MARKER)
    under_way = _marker(marker, wanted)
    if room != ROOM and not under_way:
        return None                                          # only the Steward's move is automatic
    chairs = _load(seats).get("chairs")
    chairs = chairs if isinstance(chairs, dict) else {}
    if not under_way and old not in chairs:
        return None                                          # a fresh room, or already renamed
    mv = (old, new)
    steps = (("seats", seats, partial(_seats, mv=mv)), ("seating", stores["seating"], partial(_top, mv=mv)),
             ("titles", stores["titles"], partial(_top, mv=mv)), ("huddle", stores["huddle"], partial(_huddle, mv=mv)),
             ("requests", stores["requests"], partial(_requests, mv=mv)), ("hidden", stores["hidden"], partial(_top, mv=mv)),
             ("lifecycle", stores["lifecycle"], partial(_lifecycle, mv=mv)),
             *((f"layout {p.name}", p, partial(_layout, mv=mv)) for p in sorted(pathlib.Path(stores["layouts"]).glob("*.json"))))
    for _, path, edit in steps:                              # every refusal comes before the first write
        edit(_load(path), str(path))
    if not under_way:
        jsonstore.write_atomic(marker, wanted)               # first: a crash from here on reruns the steps
    done = [name for name, path, edit in steps if _step(path, edit)]
    os.remove(marker)                                        # last
    return f"chair {old!r} renamed to {new!r} in {', '.join(done) or 'no store (already moved)'}"
