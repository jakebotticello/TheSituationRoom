"""T3 S2b (contract §3, design r2 d20d0057): a room hands the switchboard a letter for another room.

    POST /api/letters  {delivery_id, dest_tag, from, to, body}  -> {delivery_id, state: "queued", dest_room, created}

auth="room": the sending ROOM is the one whose credential matched, taken from the request's caller and never from the body, so a
room cannot write as another. `from` is the sending chair's name, attested by that room (it validates a chair or guest it hosts);
the switchboard carries it unchanged and never invents one, and a missing or empty one is refused by name.
The letter is spooled whole to <spool>\\<dest_room>\\<source_room>.<delivery_id>.json, flushed to disk BEFORE the answer, and the
answer says "queued". The same id from the same sender is the same file: a repeat with the same content answers the same
queued reply, a repeat with changed content is refused by name and the first letter stands. Once switchboard_delivery has the
destination's confirmed storage it writes a receipt (mark_delivered) before removing the envelope; a repeat after that is checked
against the receipt's content hash first: the same content answers "delivered" (a receipt proves it), changed content is a 409.
The destination's own store dedups on (source_room, delivery_id) (db.take_inbound).
Off unless SWITCHBOARD_LETTERS=1, in which case the route is not registered at all.
"""
import contextlib
import hashlib
import json
import os
import re
import threading
import time
import uuid

from . import registry, service, switchboard
from .switchboard_rooms import Refusal, _answer, _body

FIELDS = {"delivery_id", "dest_tag", "from", "to", "body"}
DELIVERY_ID = re.compile(r"[A-Za-z0-9-]{16,64}")
MAX_TO = 64
STATUS_FIELDS = {"delivery_id", "dest_tag"}
HASHED = ("source_room", "dest_room", "from", "to", "body")
_SPOOL = threading.Lock()
DEST_WAIT_S = 30
_DEST, _OWNER, _DEST_GUARD = {}, {}, threading.Lock()


class DestBusy(RuntimeError):
    """A destination's spool lock was not free in time. A named result for the caller; never a retry record."""


def check_dest(dest):
    """A destination is a registered-room id (registry.ID) before it becomes a lock key or a spool folder name. -> dest; ValueError by name."""
    if not isinstance(dest, str) or not registry.ID.fullmatch(dest):
        raise ValueError(f"{dest!r} is not a room id")
    return dest


@contextlib.contextmanager
def dest_lock(dest, wait=None):
    """P55-9: one lock per destination room, for everything that reads or changes that destination's retry state: a delivery (the retry
    read, the failed and back-off decision, the probe, the POST, the receipt and every `.try` write) and a park's reset. NOT reentrant: a
    caller that already holds it uses the `_locked` helpers. Always taken outside `_SPOOL`, the order `deliver_one` -> `mark_delivered`
    already has. The delivery thread and every route that uses this live in the one switchboard process. Raises DestBusy after `wait` s.
    The holder's thread is recorded, so a `_locked` helper can tell its own scope from another thread's."""
    check_dest(dest)
    wait = DEST_WAIT_S if wait is None else wait
    with _DEST_GUARD:
        lock = _DEST.setdefault(dest, threading.Lock())
    if not lock.acquire(timeout=wait):
        raise DestBusy(f"the spool lock for room {dest} was not free within {wait} s")
    _OWNER[dest] = threading.get_ident()
    try:
        yield
    finally:
        _OWNER.pop(dest, None)
        lock.release()


def reset_tries_locked(dest):
    """Delete every `.try` file in this destination's spool folder, never an envelope or a receipt. The caller must be inside its own
    dest_lock(dest) scope on THIS thread: another thread's hold, or none, is a RuntimeError, so a forgotten acquire cannot pass.
    -> {"removed": [names], "failed": [(name, reason)]}."""
    if _OWNER.get(check_dest(dest)) != threading.get_ident():
        raise RuntimeError(f"reset_tries_locked({dest!r}) needs this thread to hold dest_lock({dest!r})")
    removed, failed = [], []
    with _SPOOL:
        try:
            names = sorted(spool_root().joinpath(dest).glob("*.try"))
        except OSError as exc:
            return {"removed": [], "failed": [(dest, f"the spool folder will not list ({type(exc).__name__})")]}
        for path in names:
            try:
                path.unlink(missing_ok=True)
                removed.append(path.name)
            except OSError as exc:
                failed.append((path.name, type(exc).__name__))
    return {"removed": removed, "failed": failed}


def reset_tries(dest, wait=None):
    """reset_tries_locked under one acquisition of the destination's lock."""
    with dest_lock(dest, wait):
        return reset_tries_locked(dest)


def enabled(flags=None):
    """The `letters` flag of the boot's flags snapshot; with none given, the SWITCHBOARD_LETTERS=1 override alone."""
    return flags["letters"] if flags is not None else os.environ.get("SWITCHBOARD_LETTERS") == "1"


def spool_root():
    """%LOCALAPPDATA%\\TSaR\\machine\\spool\\letters (contract §3): transit only, never the destination's record."""
    return registry.machine_path().parent / "spool" / "letters"


def _destination(tag):
    """-> the one room whose address tag this is. Unreadable registry 503, more than one 409, and none 404 unless the tag is the
    builtin Steward's, which has no registry row: only a tag no registry row claims reaches it."""
    try:
        rooms = [row for row in registry.load().values() if registry.tag_of(row) == tag]
    except registry.RegistryError as exc:
        raise Refusal(503, f"the room registry will not read: {exc}") from None
    if len(rooms) > 1:
        raise Refusal(409, f"the address tag {tag!r} names {len(rooms)} rooms: {sorted(row['id'] for row in rooms)}")
    if rooms:
        return rooms[0]["id"]
    if tag == registry.tag_of({"arc": service.ID}):
        return service.ID
    raise Refusal(404, f"no registered room has the address tag {tag!r}")


def _same_letter(held, letter):
    return all(held.get(key) == letter[key] for key in ("source_room", "from", "dest_room", "to", "body"))


def receipts_root():
    """Beside the spool: one receipt per delivered letter, kept after the envelope goes so a changed reuse is still refused."""
    return spool_root().parent / "delivered"


def content_hash(letter):
    """The sha256 of what a retry must repeat exactly: sender room, sender name, destination, recipient and body."""
    return hashlib.sha256(json.dumps([letter[key] for key in HASHED]).encode("utf-8")).hexdigest()


def _name(letter):
    return f"{letter['source_room']}.{letter['delivery_id']}.json"


def _write_once(final, document):
    """Write `document` to `final`, flushed to disk before it is linked into place; the link never overwrites (FileExistsError)."""
    final.parent.mkdir(parents=True, exist_ok=True)
    temp = final.parent / f".{uuid.uuid4().hex}.tmp"
    try:
        with open(temp, "x", encoding="utf-8") as stream:
            json.dump(document, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, final)
    finally:
        temp.unlink(missing_ok=True)


def _read(path, what):
    """-> the JSON document, or None when the file is not there. Unreadable raises a named 500."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise Refusal(500, f"the {what} cannot be read back: {type(exc).__name__}") from None


def _spool(letter):
    """-> (document, state): the letter queued now or already queued with the same content, state "queued"; or the receipt of an
    earlier delivery of the same content, state "delivered". The same (source, id) with different content raises a 409 whichever
    side of delivery it is on. The receipt is checked first; a new envelope is written only when neither exists."""
    final = spool_root() / letter["dest_room"] / _name(letter)
    with _SPOOL:
        receipt = _read(receipts_root() / letter["dest_room"] / _name(letter), "delivered receipt")
        if receipt is not None:
            if not isinstance(receipt, dict) or receipt.get("hash") != content_hash(letter):
                raise Refusal(409, f"delivery_id {letter['delivery_id']} was already delivered with different content; the first letter stands")
            return receipt, "delivered"
        held = _read(final, f"spooled letter {letter['delivery_id']}")
        if held is None:
            try:
                _write_once(final, letter)
            except FileExistsError:
                raise Refusal(409, f"letter {letter['delivery_id']} appeared while it was being queued; send it again") from None
            except OSError as exc:
                raise Refusal(500, f"the letter was not queued: {type(exc).__name__}") from None
            return letter, "queued"
    if not isinstance(held, dict) or not _same_letter(held, letter):
        raise Refusal(409, f"delivery_id {letter['delivery_id']} is already queued with different content; the first letter stands")
    return held, "queued"


def mark_delivered(envelope, letter):
    """The destination confirmed storage: write the delivered receipt durably, THEN remove the envelope and its retry record. A
    receipt that cannot be written raises OSError and the envelope stays. Under the same lock as _spool, so a retry sees the
    envelope or the receipt, never neither."""
    receipt = {"delivery_id": letter["delivery_id"], "source_room": letter["source_room"], "dest_room": letter["dest_room"],
               "dest_tag": letter.get("dest_tag"), "created": letter["created"], "hash": content_hash(letter), "delivered": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    with _SPOOL:
        try:
            _write_once(receipts_root() / letter["dest_room"] / _name(letter), receipt)
        except FileExistsError:
            pass                                                # an earlier pass already published it
        envelope.unlink(missing_ok=True)
        envelope.with_suffix(".try").unlink(missing_ok=True)


def tries(envelope):
    """The envelope's retry record (switchboard_delivery writes it): {} when there is none or it cannot be read."""
    try:
        record = json.loads(envelope.with_suffix(".try").read_text(encoding="utf-8"))
        return record if isinstance(record, dict) else {}
    except (OSError, ValueError):
        return {}


def letter_state(source, dest, delivery_id):
    """-> where this sender's letter stands, or None when the switchboard holds no record of it. Under the spool lock, so it sees the
    envelope or the receipt (mark_delivered writes the receipt before it removes the envelope), never neither."""
    name = f"{source}.{delivery_id}.json"
    with _SPOOL:
        receipt = _read(receipts_root() / dest / name, "delivered receipt")
        if isinstance(receipt, dict):
            return {"state": "delivered", "created": receipt.get("created"), "delivered": receipt.get("delivered")}
        envelope = spool_root() / dest / name
        held = _read(envelope, f"spooled letter {delivery_id}")
    if not isinstance(held, dict):
        return None
    record = tries(envelope)
    return {"state": "failed" if record.get("failed") else "queued", "created": held.get("created"),
            "attempts": record.get("attempts", 0), "last_error": record.get("last_error")}


def _gone(source, delivery_id, tag):
    """-> the id of the unregistered room that still holds this sender's letter AS ADDRESSED TO `tag`, or None. The envelope and the
    receipt carry the tag the sender used, so another tag, or a letter to a different room under the same id, never matches."""
    name = f"{source}.{delivery_id}.json"
    for root in (receipts_root(), spool_root()):
        try:
            folders = sorted(path for path in root.iterdir() if path.is_dir())
        except OSError:
            continue
        for folder in folders:
            try:
                document = json.loads((folder / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(document, dict) and document.get("dest_tag") == tag:
                return folder.name
    return None


def get_status(request, caller):
    """GET /api/letters?delivery_id=&dest_tag= -> {delivery_id, dest_tag, state: queued|delivered|failed, ...} for the CALLER's own
    letter only (the key is the matched room, the destination and the id). A letter whose destination was unregistered while it
    waited is "failed" and says so; one the switchboard never held is a 404."""
    if not isinstance(caller, switchboard.Room):
        return _answer(401, {"error": "a room credential is required"})
    try:
        extra = sorted(set(request.query) - STATUS_FIELDS)
        if extra or not STATUS_FIELDS <= set(request.query):
            raise Refusal(400, f"/api/letters takes {sorted(STATUS_FIELDS)}" + (f"; it does not handle {extra}" if extra else ""))
        delivery_id, tag = request.query["delivery_id"], request.query["dest_tag"]
        if not DELIVERY_ID.fullmatch(delivery_id) or not tag.strip():
            raise Refusal(400, "delivery_id must be 16 to 64 letters, digits or hyphens, and dest_tag a tag")
        try:
            dest, gone = _destination(tag), None
        except Refusal as refusal:
            gone = _gone(caller.room_id, delivery_id, tag) if refusal.status == 404 else None
            if gone is None:
                raise
            dest = gone
        state = letter_state(caller.room_id, dest, delivery_id)
        if state is None:
            raise Refusal(404, f"the switchboard holds no record of letter {delivery_id} to {tag!r} from {caller.room_id}")
        if gone and state["state"] != "delivered":
            state = {**state, "state": "failed", "last_error": f"destination room {gone} is no longer registered; the letter is kept"}
    except Refusal as refusal:
        return _answer(refusal.status, {"error": refusal.message})
    return _answer(200, {"delivery_id": delivery_id, "dest_tag": tag, **state})


def post_letter(request, caller):
    if not isinstance(caller, switchboard.Room):
        return _answer(401, {"error": "a room credential is required"})
    try:
        body = _body(request, "/api/letters", FIELDS, FIELDS - {"from"})
        delivery_id, tag, to, text = (body[key] for key in ("delivery_id", "dest_tag", "to", "body"))
        sender = body.get("from")
        if not isinstance(sender, str) or not sender.strip():
            raise Refusal(400, "from is required: the name of the chair or guest sending, attested by the source room")
        if len(sender) > MAX_TO or not sender.isprintable() or any(c.isspace() or c == "@" for c in sender):
            raise Refusal(400, f"from is at most {MAX_TO} printable characters with no space or @")
        if not isinstance(delivery_id, str) or not DELIVERY_ID.fullmatch(delivery_id):
            raise Refusal(400, "delivery_id must be 16 to 64 letters, digits or hyphens")
        if not all(isinstance(value, str) and value.strip() for value in (tag, to, text)):
            raise Refusal(400, "dest_tag, to and body must each be a non-empty string")
        if len(to) > MAX_TO or not to.isprintable():
            raise Refusal(400, f"to is at most {MAX_TO} printable characters")
        letter = {"delivery_id": delivery_id, "source_room": caller.room_id, "from": sender, "dest_room": _destination(tag),
                  "dest_tag": tag, "to": to, "body": text, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        held, state = _spool(letter)
    except Refusal as refusal:
        return _answer(refusal.status, {"error": refusal.message})
    return _answer(200, {"delivery_id": delivery_id, "state": state, "dest_room": held["dest_room"], "created": held["created"]})


def add_routes(register, flags=None):
    if enabled(flags):
        register("POST", "/api/letters", post_letter, auth="room")
        register("GET", "/api/letters", get_status, auth="room")
