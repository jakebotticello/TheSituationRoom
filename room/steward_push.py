"""orch#144 S6b: a linked room submits a push, or reads a remote head, when the Steward asks.

    out = steward_push.push(client, project_dir, once, record, receipt_id, body)
    out = steward_push.remote(client, body, receipt_id)

Target side only: the routes in server.py authenticate the Steward (steward_link.require) and bind `once`/`record` to the room log.
The room pushes with ITS OWN broker credential through its own push client, so the broker's grant (the owner's tap), bound repo, ref
enrollment and workspace guards decide exactly as for a chair's push. The Steward names owner, repo, commit_oid and optionally ref
and expect, and nothing else: no credential, account, path or workspace, and no admin or grant command.

One receipt id is one action. once() records the intent before the bundle is built; the outcome is recorded after the broker
answers. A repeat answers the recorded result and sends nothing; a repeat with no outcome yet is a 409 pending; a changed one is refused.

Outcomes: submitted (the broker took it: pending, accepted or up-to-date; a pending push finishes later and its final status reaches
this room's log through the broker mirror, so it is read there, never resubmitted), ambiguous (the request may have reached the broker;
never resubmit blindly) and refused (nothing was sent, or the broker refused it by name; raised as a PushError with the reason recorded).
"""
import json

from pushbroker import policy
from . import config, push_bundle, steward, steward_link

ACTION = "steward_push"
BY = "steward"
SUBMITTED, AMBIGUOUS, REFUSED = "submitted", "ambiguous", "refused"
OUTCOMES = (SUBMITTED, AMBIGUOUS, REFUSED)
ACKED = ("pending", "accepted", "up-to-date")          # the broker statuses mcp._push treats as taken
PUSH_KEYS, PUSH_NEEDED = ("owner", "repo", "commit_oid", "ref", "expect"), ("owner", "repo", "commit_oid")
READ_KEYS, READ_NEEDED = ("owner", "repo", "ref"), ("owner", "repo")


class PushError(Exception):
    """A refusal the route answers: `status` is the HTTP code, `detail` the sentence."""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _keys(body, route, taken, needed):
    """The body is an object with only the taken keys and every needed one; an unhandled key is refused by name (Project Canon 0.4)."""
    if not isinstance(body, dict):
        raise PushError(400, f"/api/steward/{route} takes an object")
    extra, missing = sorted(map(str, set(body) - set(taken))), [k for k in needed if k not in body]
    if extra or missing:
        raise PushError(400, f"/api/steward/{route} takes {sorted(taken)}" + (f"; it does not handle {extra}" if extra else "")
                        + (f"; missing {missing}" if missing else ""))


def _target(body):
    """The normalized push target: owner and repo lowercased, commit_oid, ref (main by default) and expect (None, an oid or ABSENT)."""
    _keys(body, "push", PUSH_KEYS, PUSH_NEEDED)
    try:
        owner, repo, commit, ref, expect = policy.target(body)
    except policy.Refused as e:
        raise PushError(400, str(e)) from None
    return {"owner": owner, "repo": repo, "commit_oid": commit, "ref": ref, "expect": expect}


def _sent(t, body):
    """The request the push client submits: the normalized target, with expect in its wire form only when the Steward named one."""
    expect = {"absent": True} if t["expect"] == policy.ABSENT else {"head": t["expect"]}
    return {"owner": t["owner"], "repo": t["repo"], "commit_oid": t["commit_oid"],
            **{key: body[key] for key in ("ref",) if key in body}, **({"expect": expect} if t["expect"] is not None else {})}


def _answer(receipt_id, t, out, repeat=False):
    """The 200 body: the receipt echo, the outcome and the target as the room understood it, so the Steward can compare it with what it named."""
    return {"receipt": {"id": receipt_id}, "outcome": out["outcome"], "destination": f"{t['owner']}/{t['repo']}",
            "commit_oid": t["commit_oid"], "ref": t["ref"], **({"repeat": True} if repeat else {}),
            **{key: out[key] for key in ("status", "attempt_id", "room_receipt", "receipt_error", "reason") if key in out}}


def _recorded(receipt_id, t, recorded):
    """A repeat: the recorded answer, a recorded refusal raised again, or a named unknown. Never a send."""
    try:
        out = json.loads(recorded["detail"])
        if not (isinstance(out, dict) and out.get("outcome") in OUTCOMES):
            raise ValueError(out)
    except (TypeError, KeyError, ValueError):
        return {"receipt": {"id": receipt_id}, "outcome": "unknown", "repeat": True,
                "reason": "this receipt's result was recorded but cannot be read; nothing was re-sent"}
    if out["outcome"] == REFUSED:
        raise PushError(409, f"refused (receipt {receipt_id[:8]}, recorded): {out.get('reason')}")
    return _answer(receipt_id, t, out, repeat=True)


def _record(record, receipt_id, outcome, detail):
    """Record the outcome. -> None, or what failed: the push result stands either way, and the answer says so."""
    try:
        record(receipt_id, outcome, detail)
    except Exception as e:                  # noqa: BLE001 - whatever the record raised, only this room's receipt row failed
        return f"this room's receipt outcome was not recorded: {type(e).__name__}"
    return None


def _refuse(record, receipt_id, reason):
    """Record the refusal and raise it as a 409. A failed record is named in the detail; the receipt then stays pending and nothing is replayed."""
    error = _record(record, receipt_id, "refused", steward_link.detail(outcome=REFUSED, reason=reason))
    raise PushError(409, f"{reason}; {error}" if error else reason)


def push(client, project_dir, once, record, receipt_id, body, build=None):
    """-> the 200 body. Raises PushError: 400 for a bad receipt id or body, 409 for the steward room, a pending or changed receipt, a bundle
    that cannot be made, a push the client never sent or the broker refused (a missing grant answers 'approval pending; resubmit after the
    tap'), 503 with no push client. `once(receipt_id, action, sha)` -> (state, {outcome, detail}|None); `record(receipt_id, outcome, detail)`."""
    _check(receipt_id)
    t = _target(body)
    if client is None:
        raise PushError(503, "this room has no push client")
    state, recorded = once(receipt_id, ACTION, steward_link.action_sha(ACTION, config.PROJECT, t))
    if state == steward_link.SAME_DONE:
        return _recorded(receipt_id, t, recorded)
    if state == steward_link.PENDING:
        raise PushError(409, f"pending: receipt {receipt_id[:8]} has an intent and no outcome; nothing is re-sent")
    if state == steward_link.CHANGED:
        raise PushError(409, f"refused: receipt {receipt_id[:8]} was used for another action")
    try:
        (build or push_bundle.build)(project_dir, t["repo"], t["commit_oid"])      # looked up now, so a test patches the module's own name
    except policy.Refused as e:
        _refuse(record, receipt_id, str(e))
    sent, actor = _sent(t, body), {"chair": BY, "generation": 0, "session": receipt_id}
    try:
        ack = client.submit(sent, actor)
    except policy.Refused as e:
        if getattr(e, "unsent", False) is True:
            _refuse(record, receipt_id, str(e))
        out = {"outcome": AMBIGUOUS, "reason": "the request may have reached the broker; read this room's log, never resubmit blindly"}
        error = _record(record, receipt_id, "partial", steward_link.detail(**out))
        return _answer(receipt_id, t, {**out, **({"receipt_error": error} if error else {})})
    try:
        room_receipt, failed = client.receipt(ack, request=sent, actor=actor).get("room_receipt"), None
    except policy.Refused:
        room_receipt, failed = None, "this room could not log the broker's answer; the attempt id is in the answer"
    if ack.get("status") not in ACKED:
        _refuse(record, receipt_id, f"broker {ack.get('status')}: {str(ack.get('reason'))[:100]}; attempt {ack.get('attempt_id')}")
    out = {"outcome": SUBMITTED, "status": ack["status"], "attempt_id": ack["attempt_id"],
           **({"room_receipt": room_receipt} if room_receipt else {})}
    error = _record(record, receipt_id, "ok", steward_link.detail(**out))
    return _answer(receipt_id, t, {**out, **({"receipt_error": failed or error} if failed or error else {})})


def remote(client, body, receipt_id):
    """-> the broker's remote head answer for the room's bound repo and a ref (client.read_head): {status, destination, ref[, oid][, reason]}.
    A read: nothing is changed, so it is not receipted and a retry is safe; the receipt id only names the read in the broker's audit row, as the
    actor's session. Raises PushError."""
    _check(receipt_id)
    _keys(body, "remote", READ_KEYS, READ_NEEDED)
    if client is None:
        raise PushError(503, "this room has no push client")
    try:
        return client.read_head(body, {"chair": BY, "generation": 0, "session": receipt_id})
    except policy.Refused as e:
        raise PushError(409, str(e)[:300]) from None


def _check(receipt_id):
    if not (isinstance(receipt_id, str) and steward_link.RECEIPT_ID.fullmatch(receipt_id)):
        raise PushError(400, "the receipt id is 32 lowercase hex")
    if steward.is_steward_room():
        raise PushError(409, "the steward room pushes nothing for itself")
