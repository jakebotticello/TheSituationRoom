"""T3 S2c1 (contract §3, design r2 d20d0057): the room's door for a letter the switchboard delivers.

    POST /api/letters/deliver  {delivery_id, source_room, from, dest_room, to, body, created}
        -> {delivery_id, stored: true, duplicate: bool}

Authorized only by the delivery token this room's own verifier holds (switchboard_creds.deliver_ok, a local file read, no fetch),
never by the browser token. The letter is recorded as a plain `say` from `<from>@<source_tag>` to the named local chair, in ONE
transaction with its (source_room, delivery_id) key (db.take_inbound), so a redelivery is `duplicate: true` and records nothing.
The answer goes out only after that commit; it is what lets the switchboard delete its spooled copy. Words only: this route has
no approve, grant or ask-answer. On unless this room's flags.json says letters_in false.
"""
import re

from . import config, db, huddle_cross, registry, roomconfig, service
from .writes import RoomError

FIELDS = {"delivery_id", "source_room", "from", "dest_room", "to", "body", "created"}
DELIVERY_ID = re.compile(r"[A-Za-z0-9-]{16,64}")


def take(log, store, letter, cap):
    """Record one delivered letter. -> the answer. Raises RoomError, naming the refusal, for anything that must stay spooled."""
    if not isinstance(letter, dict) or set(letter) != FIELDS:
        raise RoomError(400, f"a letter takes exactly {sorted(FIELDS)}")
    delivery_id, source, sender, dest, to, body = (letter[key] for key in ("delivery_id", "source_room", "from", "dest_room", "to", "body"))
    if not isinstance(delivery_id, str) or not DELIVERY_ID.fullmatch(delivery_id):
        raise RoomError(400, "delivery_id must be 16 to 64 letters, digits or hyphens")
    if not (isinstance(source, str) and registry.ID.fullmatch(source)):
        raise RoomError(400, "source_room is not a room id")
    if dest != config.PROJECT:
        raise RoomError(409, f"this letter is for room {dest!r}, not {config.PROJECT}")
    if not (isinstance(sender, str) and roomconfig.CHAIR_ID.fullmatch(sender)):
        raise RoomError(400, "from is not a chair name")
    if not (isinstance(body, str) and body.strip() and len(body) <= cap):
        raise RoomError(400, f"body must be a non-empty string of at most {cap} characters")
    chair = roomconfig.resolve_address(to) if isinstance(to, str) and roomconfig.CHAIR_ID.fullmatch(to) else None
    if chair not in roomconfig.current().chairs or chair in roomconfig.RESERVED:
        raise RoomError(422, f"no chair here is named {to!r}")
    try:
        row = registry.load().get(source) or (service.lookup(source) if source == service.ID else None)       # the builtin Steward has no row
        if row is None:
            raise KeyError(source)
        tag = registry.tag_of(row)
    except KeyError:
        raise RoomError(404, f"room {source} is not registered here") from None
    except registry.RegistryError as exc:
        raise RoomError(503, f"the room registry will not read: {exc}") from None
    frm, meta = f"{sender}@{tag}", {"via": "switchboard", "source_room": source, "delivery_id": delivery_id}
    turn = huddle_cross.classify({"from": frm, "to": [to], "body": body, "meta": meta})     # a recorded cross-room huddle's turn, else None
    if turn:
        meta.update(huddle=True, huddle_cross=turn)         # the pane's feed (meta.huddle); the sender stays the attested chair@tag
    event = db.take_inbound(log, store, source, delivery_id, frm=frm, to=[to], kind="say", arc=config.ROOM_ARC, body=body, meta=meta)
    return {"delivery_id": delivery_id, "stored": True, "duplicate": event is None}
