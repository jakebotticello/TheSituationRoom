"""orch#262 / P36-20: the target-room side of the Steward's overrule. Inert until a route calls it.

    out = steward_overrule.preview(overrules, arc, body)                        body exactly {approval}; a read
    out = steward_overrule.issue(overrules, once, record, receipt_id, body)     body exactly {approval, call_sha256, finding}

The routes that authenticate the Steward (steward_link.require) and bind `once`/`record` to the room log are wired in server.py. All the
judgment is approval_overrule's (preview_for_steward, issue(principal="steward") and its transaction-time gate); this module only fits
them to a receipt. One receipt id is one issue: a repeat returns the first recorded answer, a recorded refusal is raised again, and an
intent with no outcome is RECONCILED by reading the overrule row and its issue event, never by issuing again. Anything unexpected is
left without an outcome, so the receipt stays pending and the next ask reconciles it.
"""
import json
import re

from . import steward_link
from .writes import RoomError

ACTION = "overrule"
ISSUED, REFUSED = "issued", "refused"
KEYS = {"approval", "call_sha256", "finding"}


def _keys(body, wanted, route):
    if not isinstance(body, dict) or set(body) != wanted:
        extra = sorted(map(str, set(body) - wanted)) if isinstance(body, dict) else []
        raise RoomError(400, f"/api/steward/{route} takes exactly {{{', '.join(sorted(wanted))}}}" + (f"; it does not handle {extra}" if extra else ""))
    if not isinstance(body["approval"], str) or not body["approval"]:
        raise RoomError(400, "approval is the id of one recorded permission call")


def preview(overrules, arc, body):
    """-> approval_overrule's preview for the Steward. Refused (409, by name) when the call is not an open deny the OC flagged."""
    _keys(body, {"approval"}, "overrule_preview")
    try:
        return overrules.preview_for_steward(arc, body["approval"])
    except ValueError as e:
        raise RoomError(409, str(e)) from None


def _answer(receipt_id, body, recorded):
    """The 200 body from what the first run recorded (id, mode, chair); the call's own fields are repeated from the request they are bound to."""
    return {"receipt": {"id": receipt_id}, "outcome": ISSUED, "approval": body["approval"], "call_sha256": body["call_sha256"],
            "chair": recorded["chair"], "mode": recorded["mode"], "state": "issued", "by": "steward", "id": recorded["id"]}


def _detail(issued):
    return steward_link.detail(outcome=ISSUED, id=issued["id"], mode=issued["mode"], chair=issued["chair"])


def issue(overrules, once, record, receipt_id, body):
    if not (isinstance(receipt_id, str) and steward_link.RECEIPT_ID.fullmatch(receipt_id)):
        raise RoomError(400, "the receipt id is 32 lowercase hex")
    _keys(body, KEYS, "overrule")
    if not isinstance(body["call_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", body["call_sha256"]):
        raise RoomError(400, "call_sha256 is the 64-hex hash the preview showed")
    state, first = once(receipt_id, ACTION, steward_link.action_sha(ACTION, body["approval"], {k: body[k] for k in ("call_sha256", "finding")}))
    if state == steward_link.CHANGED:
        raise RoomError(409, f"refused: receipt {receipt_id[:8]} was used for another action")
    if state == steward_link.SAME_DONE:
        try:
            out = json.loads(first["detail"])
            if out.get("outcome") == REFUSED:
                raise RoomError(409, f"refused (receipt {receipt_id[:8]}, recorded): {out.get('reason')}")
            return _answer(receipt_id, body, out) | {"repeat": True}
        except RoomError:
            raise
        except (TypeError, KeyError, ValueError, AttributeError):
            raise RoomError(409, f"receipt {receipt_id[:8]}'s result was recorded but cannot be read; nothing was re-run; read this room's log") from None
    if state == steward_link.PENDING:
        found = overrules.steward_issued(body["approval"], body["call_sha256"])
        if found is None:
            raise RoomError(409, f"pending: receipt {receipt_id[:8]} has an intent and no outcome, and no Steward overrule exists for that call; "
                                 "nothing was re-run; ask again with a new receipt id")
        record(receipt_id, "ok", _detail(found))                # the issue happened and its outcome was never written: write it now
        return _answer(receipt_id, body, found) | {"repeat": True}
    try:
        out = overrules.issue(body, "steward")
    except ValueError as e:
        record(receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=str(e)))
        raise RoomError(409, str(e)) from None
    record(receipt_id, "ok", _detail(out))
    return _answer(receipt_id, body, out)
