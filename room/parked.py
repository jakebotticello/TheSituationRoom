"""P55-7 / P55-9 S1: the park marker's reader. A parked room is a Dormant room the switchboard stopped through its guarded Stop path and
then marked, so the letter spool can hold its letters instead of counting them as failures (switchboard_delivery.deliver_one).

    read(entry) -> (marker, why)    marker: the validated document, or None. why: None when the marker is simply absent, else the plain
                                    reason it is not usable (unreadable, not JSON, an unknown or missing key, a wrong type, another room's)

    write(entry, by=, receipt=, proof=, mode=, seated=)
                                    the whole marker, written atomically and READ BACK. The signature is the key list: an unknown or
                                    missing keyword is a TypeError, a bad value a ValueError
    clear(entry)                    delete it and confirm it is gone
    refusal(entry, up, verb)        the text a restart or move gives for a parked room, or None

The marker is <room_home>/parked.json, beside restart.json. A marker is a hint about intent, never proof: a room that answers its port
is up whatever the file says, and the six-check stopped proof (room_stop.proved_stopped) stays the only "stopped". The Steward is never
parked: it reads as absent and write refuses it.
"""
import pathlib
import time

from . import jsonstore, service

NAME = "parked.json"
KEYS = ("v", "room", "parked_at", "by", "receipt", "proof", "mode", "seated")
SEAT_KEYS = ("chair", "roles", "generation")


def path(entry):
    """-> the marker's path for a registry entry, or None when the entry has no room home."""
    home = entry.get("room_home")
    return pathlib.Path(home) / NAME if isinstance(home, str) and home else None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _int(value):
    return type(value) is int


def validate(doc, room_id):
    """Raise ValueError naming what is wrong with a marker document; return it when it is exactly the schema. One rule for the reader
    here and for the writer that comes with park."""
    if not isinstance(doc, dict):
        raise ValueError(f"{NAME} is not an object")
    if (missing := [k for k in KEYS if k not in doc]):
        raise ValueError(f"{NAME} lacks {missing}")
    if (extra := sorted(set(doc) - set(KEYS))):
        raise ValueError(f"{NAME} does not handle {extra}; it takes {list(KEYS)}")
    if doc["v"] != 1 or not _int(doc["v"]):
        raise ValueError(f"{NAME} v must be 1")
    if doc["room"] != room_id:
        raise ValueError(f"{NAME} names room {doc['room']!r}, expected {room_id!r}")
    at = doc["parked_at"]
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 < at < float("inf"):
        raise ValueError(f"{NAME} parked_at must be a positive time")
    for key in ("by", "receipt", "proof", "mode"):
        if not _text(doc[key]):
            raise ValueError(f"{NAME} {key} must be a non-empty string")
    seated = doc["seated"]
    if not isinstance(seated, list):
        raise ValueError(f"{NAME} seated must be a list")
    for row in seated:
        if (not isinstance(row, dict) or set(row) != set(SEAT_KEYS) or not _text(row["chair"]) or not _int(row["generation"])
                or not isinstance(row["roles"], list) or not all(_text(role) for role in row["roles"])):
            raise ValueError(f"{NAME} seated rows are exactly {list(SEAT_KEYS)}: a chair, its roles and a whole generation")
    return doc


GATE_ITEMS = ("seats", "seams", "handoffs", "fable", "runner", "guests", "phone")       # what the room's park block must say it checked


def gate_refusal(data):
    """-> the plain "Not parked: ..." text, or None when Park may go on. `data` is the target room's `state` export. Anything not clearly
    clear refuses by name: a mode that is not dormant, a missing or malformed park block (an older daemon, a section that could not be
    built, a payload cut to fit), a block that checked a different list than the gate names, any busy item, any item it could not read."""
    if not isinstance(data, dict):
        return "Not parked: the room's state export is not an object"
    problems = []
    if data.get("mode") != "dormant":
        problems.append(f"its mode is {data.get('mode')!r}; Park needs Dormant")
    block = data.get("park")
    if not isinstance(block, dict) or block.get("v") != 1:
        problems.append("it reports no park block (its daemon predates the park gate, or the block could not be built)")
    else:
        if block.get("checked") != list(GATE_ITEMS):
            problems.append(f"its park block checked {block.get('checked')!r}, not {list(GATE_ITEMS)}")
        for key, word in (("busy", "busy"), ("unknown", "cannot be checked")):
            rows = block.get(key)
            if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
                problems.append(f"its park block's {key} list is malformed")
            else:
                problems += [f"{row} ({word})" for row in rows]
    return "Not parked: " + "; ".join(problems) if problems else None


def seated_rows(data):
    """-> the marker's `seated` list from the state export's seating rows: {chair, roles, generation} for each occupied seat. Raises
    ValueError when the seat list is missing or a row is not a seat row (a marker never records a guess)."""
    rows = data.get("seating") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError("the state export has no seat list")
    out = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("chair"), str) or not isinstance(row.get("state"), str):
            raise ValueError("a seat row in the state export is malformed")
        if row["state"] == "vacant":
            continue
        roles = [] if row.get("roles") is None else row["roles"]
        if not isinstance(roles, list) or not all(_text(role) for role in roles):
            raise ValueError("a seat row's roles in the state export are not a list of names")
        out.append({"chair": row["chair"], "roles": list(roles), "generation": row.get("generation")})
    return out


def steward(entry):
    """The builtin Steward is never parked, whatever a registry row or a file beside its home says (it hosts the park route itself)."""
    return entry.get("id") == service.ID or entry.get("port") == service.PORT


def read(entry):
    """-> (marker, why). Absent (no room home, no file, the Steward) is (None, None). Anything present that cannot be used is
    (None, why), and the caller keeps whatever policy it had without a marker."""
    target = None if steward(entry) else path(entry)
    if target is None:
        return None, None
    try:
        doc = jsonstore.load(target, strict=True)
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as exc:
        return None, f"{NAME} will not read ({type(exc).__name__})"
    try:
        return validate(doc, entry["id"]), None
    except ValueError as exc:
        return None, str(exc)


def write(entry, *, by, receipt, proof, mode, seated, now=time.time):
    """Write the room's marker: exactly the schema, temp-and-replace, then read it BACK through the reader and compare. -> the marker as
    read back. Raises TypeError (an unknown or missing keyword), ValueError (refused by name, nothing written) or OSError (the write or the
    read-back failed: the file may or may not be on disk, so the caller says "not parked" only after finding it absent). The Steward is
    refused."""
    if steward(entry):
        raise ValueError("the Steward is never parked")
    target = path(entry)
    if target is None:
        raise ValueError(f"room {entry.get('id')} has no room home to hold a park marker")
    doc = validate({"v": 1, "room": entry["id"], "parked_at": now(), "by": by, "receipt": receipt, "proof": proof, "mode": mode,
                    "seated": seated}, entry["id"])
    jsonstore.write_atomic(target, doc)
    stored, why = read(entry)
    if stored != doc:
        raise OSError(f"the park marker read back {'differently' if why is None else 'as unusable: ' + why}")
    return stored


def clear(entry):
    """Delete the marker and confirm it is absent. -> True when it was there, False when it was not. Raises OSError when it will not go."""
    target = path(entry)
    if target is None or steward(entry):
        return False
    try:
        target.unlink()
        was = True
    except FileNotFoundError:
        was = False
    if target.exists():
        raise OSError(f"{NAME} is still there after the delete")
    return was


def refusal(entry, up, verb):
    """The plain refusal text for a lifecycle verb on a room that is parked, or None. `up` is whether the room answers its port: an up room
    is never treated as parked (a stale marker never overrides live identity). A marker that is present but will not read refuses too:
    a guard that cannot tell does not pass."""
    if up is True:
        return None
    marker, why = read(entry)
    if marker is not None:
        return f"room {entry['id']} is parked; Wake it first, then {verb}"
    if why is not None:
        return f"room {entry['id']}'s park marker will not read ({why}); fix or clear it, then {verb}"
    return None
