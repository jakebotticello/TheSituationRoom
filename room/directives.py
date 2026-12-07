"""P22-3 Standing Orders and P22-4 Current Goals (oc#215; owner room:186397, 371637): two boards of the owner's directives and OC's
goals, carried into every OC generation's boot so nothing is restated after a handoff or a long night.

The log is the store (the Lists pattern): a write is a `system` line with meta.event "directive", folded in log order, so a
restart loses nothing. OC writes through the `directive` tool and the owner through POST /api/directives; both call `write`.

    directives.write(store, log, arc, by, args)   one add|edit|remove|done -> the echo, DirectiveError by name
    directives.fold(events, arc)                  {"orders": {key: entry}, "goals": {key: entry}, "closed": {number: entry}}
    directives.render(events, arc)                the boot sections: every live order and goal, whole, never trimmed
    directives.view(store, arc, closed=False)     the cockpit's and OC's read: the entries and the render's size

An entry's number (SO1, G2) is the ordinal of its add on its board over the whole log: never its live position and never
reused after a remove or done. Edit, remove and done take the number as the key; a number-shaped key can't be added.

Every live entry is carried in full, so the bound is on the whole render: an add or edit that would push it over
config.DIRECTIVE_BYTES is refused by name, and the size and the bound are in the message. A `done` goal leaves the open
board and the render but stays in `closed` (the cockpit's view, by number) until the owner's `remove` takes it; the log keeps
both. A write by the owner also says one line to the arc's OC, so an edit mid-generation is shown to it.
"""
import re
import uuid

from . import config, db, roomconfig

EVENT = "directive"
BOARDS = ("orders", "goals")
TITLES = {"orders": "Standing Orders", "goals": "Current Goals"}
OPS = ("add", "edit", "remove", "done")
WRITE_KEYS = ("board", "op", "key", "text", "owner")
PREFIX = {"orders": "SO", "goals": "G"}
KEY_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")
NO_RE = re.compile(r"(?:SO|G)[0-9]+")           # an entry's number, the ordinal of its add on the board: never a raw key
TEXT_MAX, MAX_ENTRIES, OWNER_MAX = 400, 40, 40


class DirectiveError(ValueError):
    """A directive call the room refuses. The message names what is wrong; `status` is the HTTP answer for the route."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def events_of(store):
    return store.bucket(("event", EVENT))


def fold(events, arc):
    """The live entries by board, in the order they were added, plus `closed`: the goals marked done, by number, that stay
    for the owner to remove. An edit changes text or owner in place; a remove drops the entry (a closed goal by its number); a
    done moves a goal to `closed`. A record that does not apply to the board as it stands is skipped: `write` checks
    before it files."""
    boards = {b: {} for b in BOARDS}
    closed = boards["closed"] = {}
    added = dict.fromkeys(BOARDS, 0)
    for ev in events:
        meta = ev.get("meta") or {}
        if ev.get("arc") != arc or meta.get("event") != EVENT or meta.get("board") not in BOARDS:
            continue
        board, key, op = boards[meta["board"]], meta.get("key"), meta.get("op")
        if op == "add" and key not in board:
            added[meta["board"]] += 1
            board[key] = {"key": key, "no": f"{PREFIX[meta['board']]}{added[meta['board']]}", "text": meta["text"],
                          "owner": meta.get("owner", ""), "by": meta["by"], "event": ev["id"]}
        elif op == "edit" and key in board:
            board[key] = dict(board[key], **{k: meta[k] for k in ("text", "owner") if k in meta}, by=meta["by"], event=ev["id"])
        elif op == "done" and key in board:
            entry = board.pop(key)
            closed[entry["no"]] = entry
        elif op == "remove":
            (board if key in board or meta["board"] != "goals" else closed).pop(key, None)
    return boards


def render(events, arc):
    """The boot sections for the OC: every live order and goal, whole."""
    boards = fold(events, arc)
    out = []
    for board in BOARDS:
        entries = list(boards[board].values())
        out.append(f"## {TITLES[board]} ({len(entries)})")
        out += [f"- {e['no']} · {e['text']}" + (f" · owner {e['owner']}" if e["owner"] else "") for e in entries] or ["(none)"]
        out.append("")
    return "\n".join(out)


def _size(text):
    return len(text.encode("utf-8"))


def view(store, arc, closed=False):
    """Both boards' open entries and the render's size; with `closed`, the cockpit's extra list of goals marked done. A
    seat's `list` and the boot never ask for it."""
    events = events_of(store)
    boards = fold(events, arc)
    return {"arc": arc, **{b: list(boards[b].values()) for b in BOARDS},
            **({"closed": list(boards["closed"].values())} if closed else {}),
            "bytes": _size(render(events, arc)), "bound": config.DIRECTIVE_BYTES}


def _check(args):
    """The write's arguments -> (board, op, key, text, owner), the fields it was given; DirectiveError by name."""
    if not isinstance(args, dict):
        raise DirectiveError("a directive write must be a JSON object")
    unknown = sorted(set(args) - set(WRITE_KEYS))
    if unknown:
        raise DirectiveError(f"a directive write does not take {unknown}; it takes {list(WRITE_KEYS)}")
    board, op = args.get("board"), args.get("op")
    if board not in BOARDS:
        raise DirectiveError(f"board must be one of {list(BOARDS)}, got {board!r}")
    if op not in OPS:
        raise DirectiveError(f"op must be one of {list(OPS)}, got {op!r}")
    if op == "done" and board != "goals":
        raise DirectiveError("only a goal is done; remove an order")
    key, text, owner = args.get("key"), args.get("text"), args.get("owner")
    if key is not None and (not isinstance(key, str) or not KEY_RE.fullmatch(key)):
        raise DirectiveError("key must be 1 to 40 letters, digits, . _ or -")
    if op != "add" and key is None:
        raise DirectiveError(f"{op} needs a key")
    if text is not None:
        if not isinstance(text, str) or not text.strip():
            raise DirectiveError("text must be a non-empty string")
        text = text.strip()
        if len(text) > TEXT_MAX:
            raise DirectiveError(f"text is over {TEXT_MAX} characters")
    if op == "add" and text is None:
        raise DirectiveError("add needs text")
    if op == "edit" and text is None and owner is None:
        raise DirectiveError("edit needs text or owner")
    if op in ("remove", "done") and (text is not None or owner is not None):
        raise DirectiveError(f"{op} takes only board, op and key")
    if owner is not None:
        if board != "goals":
            raise DirectiveError("only a goal has an owner")
        if not isinstance(owner, str) or len(owner) > OWNER_MAX:
            raise DirectiveError(f"owner must be a string of at most {OWNER_MAX} characters")
        owner = owner.strip()
    return board, op, key, text, owner


def write(store, log, arc, by, args):
    """One directive write by `by` (a chair, or "jake") on `arc` -> the echo {event, board, op, key, entry, bytes, bound}.
    Everything is checked before anything is filed, against the board as it stands, including the whole render's size."""
    board, op, key, text, owner = _check(args)
    events = events_of(store)
    folded = fold(events, arc)
    live, shut = folded[board], folded["closed"] if board == "goals" else {}
    if op != "add" and key not in live:
        key = next((k for k, e in live.items() if e["no"] == key), key)        # SO2 / G3 name an entry as well as its raw key
    no = live[key]["no"] if key in live else key if key in shut else None      # a closed goal is removed by its number
    if op == "add":
        if key and NO_RE.fullmatch(key):
            raise DirectiveError(f"{key!r} is reserved for an entry's number; pick another key or leave it out")
        key = key or board[0] + uuid.uuid4().hex[:6]
        if key in live:
            raise DirectiveError(f"{key!r} is already on {TITLES[board]}; edit it", 409)
        if len(live) >= MAX_ENTRIES:
            raise DirectiveError(f"{TITLES[board]} holds {MAX_ENTRIES} entries; remove one first", 409)
    elif key not in live and not (op == "remove" and key in shut):
        raise DirectiveError(f"{TITLES[board]} has no entry {key!r}", 404)
    meta = {"event": EVENT, "board": board, "op": op, "key": key, "by": by}
    for name, value in (("text", text), ("owner", owner)):
        if value is not None:
            meta[name] = value
    probe = {"id": "room:0", "arc": arc, "meta": meta}
    size = _size(render([*events, probe], arc))
    if op in ("add", "edit") and size > config.DIRECTIVE_BYTES:
        raise DirectiveError(f"that would make the boot payload {size} bytes, over the {config.DIRECTIVE_BYTES} bound: "
                             "remove or finish something first (every live entry is carried in full)", 409)
    ev = db.record(log, store, frm="room", to=["room"], kind="system", arc=arc, meta=meta,
                   body=f"{TITLES[board]}: {op} {key} by {by}")
    now = fold(events_of(store), arc)[board]
    out = {"event": ev["id"], "board": board, "op": op, "key": key, "entry": now.get(key), "bytes": size, "bound": config.DIRECTIVE_BYTES}
    if by == "jake":
        out["told"] = _tell_oc(store, log, arc, board, op, key, now.get(key), no)
    return out


def _tell_oc(store, log, arc, board, op, key, entry, no):
    """The owner's edit, said once to the arc's OC (the Lists delivery pattern): the board stands as they left it. `no` is the
    entry's number before the write (an add has none yet, so its own is read off the entry)."""
    what = f"{entry['text']}" if entry else "(removed)"
    to = list(roomconfig.current().oc_of(arc))
    ev = db.record(log, store, frm="room", to=to, kind="say", arc=arc,
                   body=f"The owner {op} on {TITLES[board]} {entry['no'] if entry else no}: {what}",
                   meta={"event": "directive_jake", "board": board, "op": op, "key": key})
    return ev["id"]
