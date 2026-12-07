"""Commands (P23-80, G25): commands the arc's OC hands the owner to run in their own terminal, one Copy button each in the cockpit's
Commands tab. The room only stores and shows the text; nothing here, in the route or in the panel runs it.

The log is the store (the Lists pattern): a post or clear is a `system` line with meta.event "cmds", a record and not mail,
folded in log order, so a restart loses nothing.

    cmdtab.check_post(args)         the `cmds` tool's post arguments -> (title, items), CmdError by name
    cmdtab.fold(events)             {(arc, id): batch} from the cmds events IN LOG ORDER
    cmdtab.rows(events, arc=None)   the active batches, newest post first
    cmdtab.refuse_if_full(here, id) a new batch when MAX_BATCHES are active is refused by name, never aged out

A command's text is kept exactly as posted: no strip, no markdown, no link rewriting, CRLF, tabs and trailing spaces
included. The guarantee is the exact Unicode string; the bytes on the wire depend on the transport. The text is stored in
room.db and served on the tokenless GET /api/cmds, like a say body, so it never carries a credential or token.
"""
import re
import uuid

from . import db
from .writes import RoomError

EVENT = "cmds"
MAX_BATCHES, MAX_ITEMS, TEXT_MAX, BATCH_MAX = 10, 20, 4000, 30_000       # the last two in UTF-8 bytes
LIMITS = {"title": 120, "label": 60}
ITEM_KEYS = ("text", "label")
POST_KEYS = ("title", "items")
CLEAR_KEYS = ("arc", "id")                                              # The owner's POST /api/cmds/clear body, exactly
BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")             # every control character but \t \n \r


class CmdError(ValueError):
    """A cmds call the room refuses. The message names what is wrong."""


def _short(value, name, required=False):
    """A title or label: a person-readable line, trimmed. (A command's own text is never trimmed.)"""
    if value is None or value == "":
        if required:
            raise CmdError(f"{name} is required")
        return ""
    if not isinstance(value, str):
        raise CmdError(f"{name} must be a string")
    value = value.strip()
    if required and not value:
        raise CmdError(f"{name} is required")
    if len(value) > LIMITS[name] or "\n" in value or BAD_CHARS.search(value):
        raise CmdError(f"{name} must be one line of at most {LIMITS[name]} characters")
    return value


def _size(text):
    try:
        return len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise CmdError("a command holds text that is not valid Unicode") from None


def check_post(args):
    """The post arguments -> (title, items [{text, label}]); every command's text leaves exactly as it came."""
    unknown = sorted(set(args) - set(POST_KEYS) - {"op", "id"})
    if unknown:
        raise CmdError(f"post does not take {unknown}; it takes {list(POST_KEYS)}")
    title = _short(args.get("title"), "title", required=True)
    items = args.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise CmdError(f"items must be a list of 1 to {MAX_ITEMS} commands")
    out = []
    for n, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise CmdError(f"command {n} must be an object")
        extra = sorted(set(raw) - set(ITEM_KEYS))
        if extra:
            raise CmdError(f"command {n} does not take {extra}; it takes {list(ITEM_KEYS)}")
        text = raw.get("text")
        if not isinstance(text, str) or not text.strip():
            raise CmdError(f"command {n}: text must be a non-blank string")
        if BAD_CHARS.search(text):
            raise CmdError(f"command {n}: text holds a control character other than tab, newline or carriage return")
        if _size(text) > TEXT_MAX:
            raise CmdError(f"command {n}: text is over {TEXT_MAX} bytes (UTF-8)")
        out.append({"text": text, "label": _short(raw.get("label"), "label")})
    if _size(repr(out)) > BATCH_MAX:
        raise CmdError(f"a batch is capped at {BATCH_MAX} bytes")
    return title, out


def new_id():
    return "C" + uuid.uuid4().hex[:8]


def fold(events):
    """{(arc, id): {"id", "arc", "title", "by", "event", "seq", "items"}} for the active batches. A post with an id already
    active replaces it in place of a new batch; a clear drops it."""
    batches = {}
    for ev in events:
        meta = ev.get("meta") or {}
        if meta.get("event") != EVENT:
            continue
        ident = (ev.get("arc"), meta.get("id"))
        if meta.get("op") == "clear":
            batches.pop(ident, None)
        elif meta.get("op") == "post":
            batches[ident] = {"id": ident[1], "arc": ident[0], "title": meta["title"], "items": meta["items"],
                              "by": meta["chair"], "event": ev["id"], "seq": ev.get("seq") or 0}
    return batches


def rows(events, arc=None):
    """The active batches as the cockpit and the OC read them: newest post first."""
    return [b for b in sorted(fold(events).values(), key=lambda x: -x["seq"]) if not arc or b["arc"] == arc]


def events_of(store):
    return store.bucket(("event", EVENT))


def refuse_if_full(here, ident):
    """`here` is the arc's active rows. A post that would be the 11th batch is refused, naming the oldest to clear."""
    if ident in {b["id"] for b in here} or len(here) < MAX_BATCHES:
        return
    oldest = [b["id"] for b in here[::-1][:3]]
    raise CmdError(f"{MAX_BATCHES} batches are already active in this arc; clear one first (oldest: {oldest})")


def record(log, store, chair, arc, op, ident, title, items=None, by=None):
    """File one post or clear as the chair's system line; the event is returned."""
    meta = {"event": EVENT, "op": op, "chair": chair, "id": ident, "title": title}
    if items is not None:
        meta["items"] = items
    if by:
        meta["by"] = by
    word = "cleared" if op == "clear" else "posted"
    return db.record(log, store, frm=chair, to=["room"], kind="system", arc=arc, meta=meta, body=f"commands {word}: {title}")


def clear_by_jake(body, store, log):
    """POST /api/cmds/clear {arc, id} -> {event, id, arc, action}: the owner's Completed button, one batch cleared. It refuses, by
    name, a key it does not handle, a non-string arc or id, and a batch that is not active in that arc. The echo is read from
    the fold after the write, so a clear that did not take cannot report success."""
    if not isinstance(body, dict):
        raise RoomError(400, "a commands clear must be a JSON object")
    unknown = sorted(set(body) - set(CLEAR_KEYS))
    if unknown:
        raise RoomError(400, f"/api/cmds/clear does not handle {unknown}; it accepts {list(CLEAR_KEYS)}")
    arc, ident = (body.get(k) for k in CLEAR_KEYS)
    for name, value in zip(CLEAR_KEYS, (arc, ident)):
        if not isinstance(value, str) or not value:
            raise RoomError(400, f"{name} must be a non-empty string")
    batch = next((b for b in rows(events_of(store), arc) if b["id"] == ident), None)
    if batch is None:
        raise RoomError(404, f"{ident!r} is not an active batch in {arc}")
    ev = record(log, store, "room", arc, "clear", ident, batch["title"], by="jake")
    if any(b["id"] == ident for b in rows(events_of(store), arc)):
        raise RoomError(500, f"clear of {ident!r} in {arc} was recorded but the batch is still active")
    return {"event": ev["id"], "id": ident, "arc": arc, "action": "clear"}
