"""T3 S2c3b (contract §3, orch 488634/488644, revw2 488609/488630): a chair's `say` to one name@<another room's tag>, handed to the
switchboard. On unless this room's flags.json says letters_out false (config.LETTERS_OUT).

send() runs in this order, so a letter is never lost without a record:
    1. read the room's outbound token (missing: refuse, nothing recorded)
    2. record the say (its id is the say_ref)
    3. write state\\letters_out\\<new delivery_id>.json  {delivery_id, sender, dest_tag, to, say_ref, arc, created,
       body, tries: 0, last_post: created}
    4. POST /api/letters to the switchboard with that token
The echo says queued, never delivered. A definite refusal (HTTP 4xx, nothing listening, or a port that did not prove it is the
switchboard on that POST, R21) records a "NOT queued" notice to the
sender and only THEN removes the file. A timeout, reset, 5xx or unreadable answer is UNKNOWN ("unconfirmed"): the file stays, the
sender is never told "NOT queued", and the id is never reused. A response lost after the switchboard queued may double a letter if
the sender says it again (HOME here, TRIGGER observed).

watch_pass() (a room poller) acts on a file only once SETTLE_S has passed since its latest POST (last_post), asking GET
/api/letters: delivered removes it; failed records a notice citing say_ref, then removes it; queued waits. A 404 means the switchboard
holds no record, which for an unknown outcome can mean the POST never got there (the host was moving). So a 404 on a file that
carries its body POSTs the SAME letter again (same delivery_id, sender, to, dest_tag and body, no new say; the switchboard dedups on
source and id, so a repeat of a queued or delivered letter is harmless), at most MAX_RESENDS times, one per pass at least SETTLE_S
after the previous POST. The count and time are written to the file BEFORE each resend, and a failed write means no POST. A resend's
answer settles nothing but a definite 4xx refusal: the next GET judges it. Once the resends are spent, a 404 past SETTLE_S records
"no switchboard record after N attempts" and removes the file; an unavailable GET keeps it. A file written without a body (before
this) is judged as it was: a 404 records the notice and removes it. All its data is in the file, so it survives a restart. A notice
recorded and a remove that then fails repeats the notice on the next pass.
"""
import json
import os
import sys
import time
import uuid
from typing import NamedTuple

from . import attest, config, db, huddle, roomconfig, switchboard_creds, switchboard_port

POST_TIMEOUT_S = 5
SETTLE_S = POST_TIMEOUT_S + 60                      # a file younger than this may still have a POST in flight
PASS_EVERY_S = 15
MAX_RESENDS = 6                                     # after the first POST: 7 attempts, SETTLE_S apart, about 7-8 minutes of cover
UNCONFIRMED = f"not confirmed; the watcher may resend up to {MAX_RESENDS} times"
AMBIGUOUS = {408, 425, 429}                         # a 4xx that does not say the letter was refused
DETAIL_CHARS = 200


class Refusal(Exception):
    """A named refusal; mcp._say turns it into the tool's ToolError."""


class Target(NamedTuple):
    address: str
    name: str
    tag: str


def target(to):
    """-> the Target when the flag is on and `to` names another room's tag, else None (the address is the old path's). Anything
    but one such address alone is refused by name: a say reaches one foreign chair, never a mix."""
    if not config.LETTERS_OUT:
        return None
    items = [to] if isinstance(to, str) else to
    if not isinstance(items, list):
        return None
    found = []
    for address in items:
        match = roomconfig.QUALIFIED_ADDRESS.fullmatch(address) if isinstance(address, str) else None
        if match and match.group(2) != config.ROOM_TAG:
            found.append(Target(address, *match.groups()))
    if not found:
        return None
    if len(items) != 1:
        raise Refusal("a letter goes to one chair in one other room, alone: send local addresses and each foreign chair as separate says")
    return found[0]


def _dir():
    return config.STATE / "letters_out"


def _token():
    token = switchboard_creds.read_token(config.ROOM_HOME.joinpath(*switchboard_creds.ROOM_COPY))
    if token is None:
        raise Refusal("this room has no switchboard credential, so the letter was not sent (the operator issues one: python -m room.switchboard_creds)")
    return token


PATH = "/api/letters"


def _post(token, letter):
    return switchboard_port.request(token, config.PROJECT, method="POST", path=PATH, body=json.dumps(letter).encode("utf-8"),
                                    timeout=POST_TIMEOUT_S, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})


def _letter(entry):
    """The POST body for an outbox entry: the first send and every resend carry exactly these five fields."""
    return {"delivery_id": entry["delivery_id"], "dest_tag": entry["dest_tag"], "from": entry["sender"], "to": entry["to"],
            "body": entry["body"]}


def _get(token, delivery_id, dest_tag):
    query = {"delivery_id": delivery_id, "dest_tag": dest_tag}           # fixed keys; the values are urlencoded
    return switchboard_port.request(token, config.PROJECT, method="GET", path=PATH, query=query, timeout=POST_TIMEOUT_S,
                                    headers={"Authorization": f"Bearer {token}"})


def _json(body):
    try:
        document = json.loads(body)
    except ValueError:
        return {}
    return document if isinstance(document, dict) else {}


def _detail(body):
    document = _json(body)
    return str(document.get("detail") or document.get("error") or "").strip().split("\n")[0][:DETAIL_CHARS]


def _write(path, entry):
    """Flushed to disk under a name the watcher does not read, then renamed into place."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    try:
        with open(temp, "x", encoding="utf-8") as stream:
            json.dump(entry, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _notice(log, store, entry, why):
    """Tell the sender, as a say from the room citing its say, that the letter did not go. Recorded BEFORE the file is removed. A
    plain `say`, not kind "system": bridge.unread (the inbox and the wake) skips system events, so the sender would never see it."""
    db.record(log, store, frm="room", to=[entry["sender"]], kind="say", arc=entry["arc"], refs=[entry["say_ref"]],
              body=f"NOT queued to {entry['to']}@{entry['dest_tag']} ({entry['say_ref']}): {why}",
              meta={"event": "letter_not_queued", "delivery_id": entry["delivery_id"]})


def _settle(log, store, path, entry, why):
    _notice(log, store, entry, why)
    path.unlink(missing_ok=True)


def _refused(exc):
    return isinstance(getattr(exc, "reason", exc), ConnectionRefusedError)


def _echo(store, refs, body, cap):
    """A reply to a cross-room huddle letter opens with that huddle's marker line, so the Steward room can group it. Only when `refs`
    cites an inbound switchboard letter that opens with one, the body has none, and the marker fits `cap`: else the body goes as it is."""
    if cap is None or not refs or huddle.parse_marker(body):
        return body
    for ref in refs:
        event = store.get(ref)
        found = huddle.parse_marker(event.get("body")) if isinstance(event, dict) and (event.get("meta") or {}).get("via") == "switchboard" else None
        if found:
            return found[1] + body if len(found[1]) + len(body) <= cap else body
    return body


def send(log, store, sender, arc, tgt, body, refs, clock=time.time, as_jake=False, cap=None):
    """-> the echo for a say: {id, to, kind, relayed, letter: {delivery_id, state}}. state is queued, unconfirmed (the file stays
    and the watcher settles it) or not queued (the notice is already recorded). Raises Refusal before anything is recorded.
    `as_jake` (huddle_cross only, never the say tool) sends the owner's own words: `sender` must then be exactly "jake". `cap` is the
    receiving room's body cap: with it, a reply to a huddle letter gets the marker echoed (_echo)."""
    if as_jake:
        if sender != "jake":
            raise Refusal("a letter sent as the owner is sent by jake")
    elif not roomconfig.CHAIR_ID.fullmatch(sender) or sender in roomconfig.RESERVED:
        raise Refusal(f"{sender!r} is not a chair name, so it cannot send a letter")
    token = _token()
    body = _echo(store, refs, body, cap)
    delivery_id = uuid.uuid4().hex
    ev = db.record(log, store, frm=sender, to=[tgt.address], kind="say", body=body, arc=arc, refs=refs,
                   meta={"letter_out": {"delivery_id": delivery_id, "dest_tag": tgt.tag}})
    created = clock()
    entry = {"delivery_id": delivery_id, "sender": sender, "dest_tag": tgt.tag, "to": tgt.name, "say_ref": ev["id"], "arc": arc,
             "created": created, "body": body, "tries": 0, "last_post": created}
    path = _dir() / f"{delivery_id}.json"
    out = {"id": ev["id"], "to": ev["to"], "kind": "say", "relayed": []}

    def state(name, error=None):
        return {**out, "letter": {"delivery_id": delivery_id, "state": name, **({"error": error} if error else {})}}

    try:
        _write(path, entry)
    except OSError as exc:
        why = f"the letter could not be written to this room's outbox ({type(exc).__name__})"
        _notice(log, store, entry, why)
        return state("not queued", why)
    try:
        status, answer = _post(token, _letter(entry))
    except attest.ProofRefused:
        why = "nothing answered as the switchboard, so the letter was not sent"     # this attempt's POST never left: a definite refusal
    except attest.NotSent as exc:
        if not _refused(exc.cause):
            return state("unconfirmed", UNCONFIRMED)    # a timeout or reset before the proof finished: the watcher resends it
        why = "the switchboard is not running"
    except attest.MaybeSent:
        return state("unconfirmed", UNCONFIRMED)        # the POST had begun to leave: it may have been queued
    else:
        reply = _json(answer)
        if status == 200 and reply.get("delivery_id") == delivery_id and reply.get("state") in ("queued", "delivered"):
            return state("queued")
        if not 400 <= status < 500 or status in AMBIGUOUS:
            return state("unconfirmed", UNCONFIRMED)
        why = f"the switchboard refused it (HTTP {status}" + (f": {_detail(answer)})" if _detail(answer) else ")")
    _settle(log, store, path, entry, why)
    return state("not queued", why)


def _resend(token, path, entry, now):
    """POST the same letter again after a 404. -> None when the file stays (the next GET judges it), or the reason it was refused for
    good (HTTP 4xx other than an ambiguous one). The count and time are written first: a write that fails sends nothing."""
    try:
        _write(path, {**entry, "tries": entry.get("tries", 0) + 1, "last_post": now()})
    except OSError:
        return None
    try:
        status, answer = _post(token, _letter(entry))
    except (attest.ProofRefused, attest.NotSent, attest.MaybeSent):
        return None                         # the host may be moving: this attempt is spent and the next is SETTLE_S away
    if 400 <= status < 500 and status not in AMBIGUOUS:
        return f"the switchboard refused it (HTTP {status}" + (f": {_detail(answer)})" if _detail(answer) else ")")
    return None                             # any other answer settles nothing: only the GET says where the letter stands


def watch_pass(log, store, now=time.time):
    """One walk of the outbox. -> the number of letters settled (file removed). A switchboard that does not answer leaves every file."""
    try:
        files = sorted(_dir().glob("*.json"))
    except OSError:
        return 0
    if not files:
        return 0
    token = _token()
    settled = 0
    for path in files:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            if not all(key in entry for key in ("delivery_id", "sender", "dest_tag", "to", "say_ref", "arc", "created")):
                raise ValueError
        except (OSError, ValueError, TypeError):
            sys.stderr.write(f"letters_out: {path.name} is unreadable or incomplete and is kept\n")
            continue
        if now() - entry.get("last_post", entry["created"]) < SETTLE_S:
            continue
        try:
            status, answer = _get(token, entry["delivery_id"], entry["dest_tag"])
        except (attest.ProofRefused, attest.NotSent, attest.MaybeSent):
            continue            # a failed proof says only that THIS status query was not sent, never that the POST was not queued: the entry stays
        reply = _json(answer)
        if status == 200 and reply.get("delivery_id") == entry["delivery_id"]:
            if reply.get("state") == "delivered":
                path.unlink(missing_ok=True)
            elif reply.get("state") == "failed":
                _settle(log, store, path, entry, f"the switchboard gave up: {reply.get('last_error') or 'no reason recorded'}")
            else:
                continue
        elif status == 404:
            detail = _detail(answer) or "HTTP 404"
            if "body" not in entry:             # written before resends: judged as it was
                why = f"the switchboard holds no record of it ({detail})"
            elif entry.get("tries", 0) < MAX_RESENDS:
                why = _resend(token, path, entry, now)
                if why is None:
                    continue
            else:
                why = f"no switchboard record after {entry.get('tries', 0) + 1} attempts ({detail})"
            _settle(log, store, path, entry, why)
        else:
            continue
        settled += 1
    return settled
