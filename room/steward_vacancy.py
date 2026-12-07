"""orch#137 A2 (revw3 647543, orch 647595): when the Steward's OC seat is down, tell each linked room's one OC, who may call steward_recover.

    envelope(oc, how, since, waiting)   the episode's frozen body and id, built BEFORE any async work
    fan_out(env, record, ...)           one attempt per linked, running room; -> the per-room rows it recorded
    start(env, record)                  fan_out on a daemon thread, so no caller waits on a peer

The transport is the Steward's own say (steward_link.call endpoint "say", its link bearer), never a letter and never as the owner. A room's OC
is resolved at send time from its brief (huddle_cross.resolve); the say takes that room's LOCAL chair, so the `chair@tag` address is unpacked.
Each room gets exactly one attempt and one receipt id, derived from the episode id and the room so the same fan-out always names the same
receipts. No retry: `record(room, state, reason, receipt)` writes the room's row, and the row is how a partial fan-out is found.
States: accepted (200, our receipt echoed, a valid say reply, outcome ok), refused (the room refused it), unknown (a send that may have
logged: a lost or unverified reply, a 5xx), not-reached (nothing was sent: not linked, not up, no single OC, no credential).
"""
import datetime
import hashlib
import secrets
import threading

from . import config, huddle_cross, roomconfig, steward_link

COUNT_CAP = 99
# StewardLinkError kinds raised before a request leaves. "unreachable" is NOT here: steward_link.call raises it for a lost reply too.
NOT_SENT = ("unknown-endpoint", "refused", "no-room", "not-enrolled", "wrong-room")


def envelope(oc, how, since, waiting):
    """-> {id, body}. `since` is the episode's first observation (epoch s), never a death time; `waiting` is the measured unread count."""
    count = f"{COUNT_CAP}+" if waiting > COUNT_CAP else str(waiting)
    seen = datetime.datetime.fromtimestamp(since, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    state = "vacant" if how == "vacant" else "dead (its process is gone)"
    return {"id": secrets.token_hex(16),
            "body": f"Stew, the Steward (chair {oc}), is {state}, first seen {seen}, {count} unread waiting; any room OC may call steward_recover."}


def receipt_for(episode, room):
    return hashlib.sha256(f"{episode}:{room}".encode("utf-8")).hexdigest()[:32]


def _rooms():
    return steward_link.room_rows(config.STATE, steward_link.Links())


def _send(room, env, receipt, resolve, call):
    """-> (state, reason) for one room."""
    try:
        address, why = resolve(room)
    except Exception as e:                                   # noqa: BLE001 — named in the room's row
        return "not-reached", f"its OC could not be resolved ({type(e).__name__})"
    match = roomconfig.QUALIFIED_ADDRESS.fullmatch(address) if address else None
    if match is None:
        return "not-reached", why or "its brief named no OC address"
    try:
        status, answer, _ = call(room, "say", {"to": match.group(1), "body": env["body"]}, receipt_id=receipt)
    except steward_link.StewardLinkError as e:
        return ("not-reached" if e.kind in NOT_SENT else "unknown"), f"{e.kind}: {str(e)[:120]}"
    except Exception as e:                                   # noqa: BLE001 — the request may have left
        return "unknown", f"{type(e).__name__} during the send"
    echo = answer.get("receipt") if isinstance(answer, dict) else None
    if status >= 500:
        return "unknown", f"the room answered {status}"
    if status != 200:
        detail = answer.get("detail") if isinstance(answer, dict) and isinstance(answer.get("detail"), str) else "no detail"
        return "refused", f"the room answered {status}: {detail[:120]}"
    if not (isinstance(echo, dict) and echo.get("id") == receipt and answer.get("outcome") in ("ok", "refused", "unknown")
            and isinstance(answer.get("detail"), str)):
        return "unknown", "the room answered 200 without the expected receipt echo"
    return ("accepted" if answer["outcome"] == "ok" else answer["outcome"]), answer["detail"][:120]


def fan_out(env, record, rooms=_rooms, resolve=huddle_cross.resolve, call=steward_link.call):
    """One attempt per room, each isolated from the others. `record(room, state, reason, receipt)` writes the row. -> the rows."""
    try:
        listed = rooms()
    except steward_link.StewardLinkError as e:
        record(None, "not-reached", f"the room list is unavailable ({e.kind})", None)
        return [(None, "not-reached")]
    done = []
    for row in listed:
        room, receipt = row["id"], receipt_for(env["id"], row["id"])
        if not row["linked"] or row["state"] != "up":
            state, reason = "not-reached", "not linked" if not row["linked"] else f"the room is {row['state']}"
        else:
            state, reason = _send(room, env, receipt, resolve, call)
        record(room, state, reason, receipt)
        done.append((room, state))
    return done


def start(env, record, **kw):
    threading.Thread(target=fan_out, args=(env, record), kwargs=kw, name="steward_vacancy", daemon=True).start()
