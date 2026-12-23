"""Cockpit views of broker-owned approval requests, and the owner's taps on them. This module never creates a grant."""
import math
from datetime import datetime

from . import db, desk
from .store import StoreError
from .writes import RoomError

TERMINAL = ("approved", "denied", "approval_expired", "approval_cancelled")


def _publish(client, write):
    event, rowid = client.log.transact(write)
    if rowid is None:
        return None
    if event:
        if not db.publish(client.log, client.store, event):
            raise RoomError(503, "push approval publication pending")
    else:
        with client.log.pub_lock:
            if rowid in client.log.pending:
                raise RoomError(503, "push approval publication pending")
    return "room:" + str(rowid)


def record(client, result):
    request = result["attempt_id"]
    pending = result["status"] == "approval_pending"
    key = "push_approval" if pending else "push_approval_closed"

    def write(tx):
        rows = tx.query("SELECT rowid FROM events WHERE arc=? AND json_extract(meta_json,?)=?",
                        (client.arc, "$." + key, request))
        if rows:
            return None, rows[0][0]
        return _event(client, tx, result, pending, key)

    return _publish(client, write)


def _event(client, tx, result, pending, key):
    request = result["attempt_id"]
    if pending:
        branches = ", ".join(["main", *result["refs"]])
        body = (f"- A1: Push access for room {client.room_id}: {result['destination']} (fast-forward only). "
                f"Branches: {branches}. Workspace: {result['workspace']}. First commit: {result['commit_oid']}. "
                "Approve one 24-hour repo grant, with no automatic renewal; the push requires explicit resubmission. "
                "Choose with the Approve or Deny buttons on the phone prompt, or on the cockpit's Push Broker card, within 30 minutes; first answer wins.")
        event = tx.event(frm="room", to=["jake"], kind="ask", arc=client.arc, body=body,
                         meta={"event": "push_broker", key: request, "ask_type": desk.APPROVAL,
                               "expires_utc": result["expires_utc"]})
    else:
        asks = tx.query("SELECT rowid FROM events WHERE arc=? AND kind='ask' AND json_extract(meta_json,'$.push_approval')=?",
                        (client.arc, request))
        if not asks:
            return None, None
        refs = ["room:" + str(asks[0][0])]
        event = tx.event(frm="room", to=["room"], kind="answer", arc=client.arc, refs=refs,
                         body=f"Push approval {request}: {result['status']}. {result['reason']}",
                         meta={key: request, "disposition": "answered", "administrative": True})
    return event, event["source"]["rowid"]


def status(client, store):
    """GET /api/push/status (P36-26 C): this room's broker control view from the client's cache, and for each pending request the id of THIS arc's
    own Desk approval ask for it (`asks`: request_id -> ask id; a request with none is absent, so the cockpit says so). Cache and store only:
    no broker call, no decision, no read-through."""
    view = client.control_view()
    wanted = {row["request_id"] for row in (view["data"] or {}).get("pending", [])}
    asks = {}
    for event in store.bucket(("event", "push_broker")):
        request = (event.get("meta") or {}).get("push_approval")
        if event.get("kind") == "ask" and event.get("arc") == client.arc and request in wanted:
            asks[request] = event["id"]
    return dict(view, room_id=client.room_id, asks=asks)


ATTEMPT_LIMIT = 20
PUSHED = ("accepted", "up-to-date")
NO_REASON = "the broker's result carried no reason"


def _event_age(event, now):
    try:
        return max(0.0, now - datetime.fromisoformat(event["ts"].replace("Z", "+00:00")).timestamp())
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


NOT_PUSHED = ("rejected", "refused", "failed", "approval_refused")


def _meaning(state):
    """What a state means for the push itself: only accepted/up-to-date mean the push landed; an approval word is a grant decision. "unknown"
    (the broker could not prove the outcome, so the push may exist) and any word not listed stay unknown: never "not pushed", which invites a resubmit."""
    if state in PUSHED:
        return "pushed"
    if state == "pending":
        return "waiting"
    if state in TERMINAL:
        return "grant decision"
    return "not pushed" if state in NOT_PUSHED else "unknown"


def _text(value):
    return value if isinstance(value, str) else None


def _select(client, store, limit):
    """-> (rows, omitted): this room's push attempts newest first, and how many decided ones the limit cut. Rows are the mirrored broker events
    in the store, not the broker's own table. Every event of the whole bucket is grouped by broker attempt id before the limit applies; a
    terminal result beats a pending submission whatever order they arrived in. EVERY waiting row stays: the limit is a budget for decided rows
    only (limit minus the waiting count, never below 0), filled newest first, so a push still waiting is never the row the cut drops.
    Only named scalar fields leave: no raw result, grant id or credential. A pending row carries its age: it is not complete.
    A grant_extended event (P36-62) is the log's record of added time, not a push attempt, and makes no row."""
    try:
        events = store.bucket(("event", "push_broker"))
    except StoreError as error:
        raise RoomError(503, f"push attempts unavailable: {error}") from None
    now = client.wall()
    rows = {}
    for event in events:
        meta = event.get("meta") or {}
        attempt = meta.get("push_submission") or meta.get("push_attempt")
        result = meta.get("result")
        if (event.get("arc") != client.arc or not isinstance(attempt, str) or not isinstance(result, dict)
                or result.get("room_id") != client.room_id or result.get("status") == "grant_extended"):
            continue
        row = rows.setdefault(attempt, {"attempt_id": attempt, "state": None, "terminal": False})
        terminal = result.get("status") != "pending"
        if row["terminal"] and not terminal:
            continue
        reason = result.get("reason")
        row.update(state=_text(result.get("status")), terminal=terminal, commit_oid=_text(result.get("commit_oid")),
                   destination=_text(result.get("destination")),
                   reason=reason if isinstance(reason, str) and reason else (None if not terminal else NO_REASON), age_s=_event_age(event, now))
    newest_first = list(reversed(rows.values()))
    budget = max(0, limit - sum(not row["terminal"] for row in newest_first))
    out = []
    for row in newest_first:
        if row["terminal"]:
            if not budget:
                continue
            budget -= 1
        out.append({key: value for key, value in row.items() if key != "terminal"} | {"meaning": _meaning(row["state"])})
    return out, len(newest_first) - len(out)


def attempts(client, store, limit=ATTEMPT_LIMIT):
    """This room's own push attempts, newest first (see _select), retaining every waiting attempt and filling any remaining budget with decided ones."""
    return _select(client, store, limit)[0]


def desk_status(client, store):
    """The Desk's read of its own room's push standing (P36-61): status() plus the attempts, and `omitted`, how many decided attempts the
    limit cut from the same sample (0 when none). Cache and store only."""
    try:
        view = status(client, store)
    except StoreError as error:
        raise RoomError(503, f"push status unavailable: {error}") from None
    rows, omitted = _select(client, store, ATTEMPT_LIMIT)
    return dict(view, attempts=rows, omitted=omitted)


def ask_for(store, client, request):
    """THIS arc's own Desk approval ask for a broker request (kind=ask, to the owner, meta.push_approval == request), or None."""
    try:
        events = store.bucket(("event", "push_broker"))
    except StoreError as error:
        raise RoomError(503, f"push asks unavailable: {error}") from None
    return next((event for event in events if event.get("kind") == "ask" and event.get("to") == ["jake"] and event.get("arc") == client.arc
                 and (event.get("meta") or {}).get("push_approval") == request), None)


def decide(client, store, body):
    """G137 P3: the Steward-link route's work, /api/steward/push_decide {request, action} (steward_link.require has already admitted the
    Steward's bearer). This room finds its OWN Desk ask for the request, builds the Desk's A1 answer and runs `answer` on it: the same checks, the
    same approval_decide, the same record. The reply is answer's plus this room's own `room` and `request`, so the Steward verifies what the
    room says it decided, not what the forwarder asked. Refusals before the broker is called are 4xx by name; after, answer's own 503."""
    if client is None:
        raise RoomError(503, "push broker unavailable")
    if not isinstance(body, dict) or set(body) != {"request", "action"}:
        raise RoomError(400, "push decide takes exactly {request, action}")
    request, action = body["request"], body["action"]
    if action not in ("approve", "deny"):
        raise RoomError(400, "action is approve or deny")
    ask = ask_for(store, client, request) if isinstance(request, str) else None
    if ask is None:
        raise RoomError(404, "this room has no Desk ask for that push request")
    out = answer(client, {"ask": ask["id"], "answers": [{"tag": "A1", "disposition": action, "text": ""}]}, ask)
    return {**out, "room": client.room_id, "request": request}


WORDS = {"approve": "approved", "deny": "denied"}
DETAIL_CAP = 200


def verdict(status, parsed, room, request, action):
    """G137 P3, on the Steward: what the target room's answer to push_decide says, judged only on what the ROOM echoed (its own room, request,
    ask, terminal status and publication), never on what the forwarder sent. -> {state, ...}:
    confirmed  the status is the action's own word (approved/denied); `publication` pending means approved with the log still catching up, not no grant.
    settled    another terminal word won first (denied/expired/cancelled for an Approve, and so on): named, not the requested action's success.
    refused    a 4xx from the room: refused before the broker was called, with its own reason.
    unknown    a 5xx, an unreadable body or an echo that does not match: the broker may have decided; refresh and read it, never replay."""
    if status == 200:
        echoed = isinstance(parsed, dict) and parsed.get("room") == room and parsed.get("request") == request \
            and isinstance(parsed.get("ask"), str) and parsed["ask"] and parsed.get("status") in TERMINAL \
            and parsed.get("publication") in ("published", "pending")
        if not echoed:
            return {"state": "unknown", "detail": "the room's answer does not match this request; refresh to read the outcome"}
        word = parsed["status"]
        return {"state": "confirmed" if word == WORDS[action] else "settled", "outcome": word, "ask": parsed["ask"], "publication": parsed["publication"]}
    why = parsed.get("detail") if isinstance(parsed, dict) else None
    why = why[:DETAIL_CAP] if isinstance(why, str) and why else f"the room answered {status}"
    if 400 <= status < 500:
        return {"state": "refused", "detail": why}
    return {"state": "unknown", "detail": why + "; the broker may have decided, so refresh and read the outcome"}


UNCONFIRMED = "extension unconfirmed; read the card before tapping again"


def extend(client, body):
    """The owner's +4h or +24h on this room's own live grant (P36-63), /api/push/extend {hours, expires_utc}: one broker call, never replayed.
    expires_utc is the expiry his card showed. Answers `extended` or the broker's `refused` with its reason, each only for exactly this
    ask; a reply that is lost or does not match is a 503 unconfirmed, and no error text leaves with it."""
    from pushbroker.grants import ROOM_HOURS
    from pushbroker.policy import Refused
    if client is None:
        raise RoomError(503, "push broker unavailable")
    keys = {"hours", "expires_utc"}
    if not isinstance(body, dict) or set(body) != keys:
        extra = sorted(map(str, set(body) - keys)) if isinstance(body, dict) else []
        raise RoomError(400, "push extend takes exactly {hours, expires_utc}" + (f"; it does not handle {extra}" if extra else ""))
    hours, shown = body["hours"], body["expires_utc"]
    if type(hours) is not int or hours not in ROOM_HOURS:
        raise RoomError(400, "hours is 4 or 24")
    if type(shown) not in (int, float) or not -math.inf < shown < math.inf:      # compared, never converted to a float
        raise RoomError(400, "expires_utc is the expiry the card showed")
    try:
        result = client.call("grant_extend", {"hours": hours, "expires_utc": shown})
    except Refused:
        raise RoomError(503, UNCONFIRMED) from None
    if not isinstance(result, dict) or result.get("room_id") != client.room_id or result.get("hours") != hours:
        raise RoomError(503, UNCONFIRMED)
    echo = {"room": client.room_id, "hours": hours}
    if result.get("status") == "extended" and result.get("expires_utc") == shown + hours * 3600:
        client.control_extended(result["expires_utc"])
        return dict(echo, status="extended", expires_utc=result["expires_utc"])
    reason = result.get("reason")
    if result.get("status") == "refused" and isinstance(reason, str) and reason:
        return dict(echo, status="refused", reason=reason[:DETAIL_CAP])
    raise RoomError(503, UNCONFIRMED)


def answer(client, payload, ask):
    """Only the browser-authenticated, strict-Origin server handler dispatches here."""
    if client is None:
        raise RoomError(503, "push broker unavailable")
    if set(payload) != {"ask", "answers"} or ask.get("arc") != client.arc:
        raise RoomError(400, "push approval needs this room's ask and one answer")
    answers = payload["answers"]
    if not isinstance(answers, list) or len(answers) != 1 or not isinstance(answers[0], dict):
        raise RoomError(400, "push approval needs one answer")
    choice = answers[0]
    if set(choice) != {"tag", "disposition", "text"} or choice["tag"] != "A1" or choice["text"] != "" \
            or choice["disposition"] not in ("approve", "deny"):
        raise RoomError(400, "push approval takes Approve or Deny only")
    request = ask["meta"]["push_approval"]
    from pushbroker.policy import Refused
    try:
        result = client.call("approval_decide", {"request_id": request, "action": choice["disposition"]})
    except Refused as error:
        detail = ("push approval decision unconfirmed; client unavailable before broker dispatch"
                  if getattr(error, "unsent", False) or getattr(error, "unforwarded", False)
                  else "push approval decision unconfirmed; check broker outcome before resubmitting")
        raise RoomError(503, detail + "; no answer inferred") from None
    if not isinstance(result, dict) or result.get("attempt_id") != request or result.get("room_id") != client.room_id \
            or result.get("status") not in TERMINAL:
        raise RoomError(503, "push approval decision unconfirmed; invalid broker receipt; no answer inferred")
    client.control_decided(request)      # before publication: a pending publication must not leave the card showing a decided request
    try:
        receipt = client.record(result)
    except (Refused, RoomError):
        receipt = None
    return {"ask": ask["id"], "answered": [receipt] if receipt else [], "to": "room", "relay_file": None,
            "filename": None, "status": result["status"], "publication": "published" if receipt else "pending"}
