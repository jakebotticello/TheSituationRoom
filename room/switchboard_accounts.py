"""Settings' GitHub push accounts: one fixed enrollment submission, and a read of its recorded nonce.

The frame-owned machine caller authorizes submission and task start. Reads never start the runner.
Only public account identity and a checked public key line leave this module.
"""
import json
import time

from . import clock, db, runner, runner_poll
from .switchboard_rooms import Refusal, _answer, machine_route

PATH = "/api/github-accounts"
FEATURE = "github-accounts"
CALLER = "@cockpit"


def _live(request):
    host = getattr(request.server, "host", None)
    live = host.steward_room() if host is not None else None
    if live is None:
        raise Refusal(503, "GitHub accounts unavailable: the Steward room is not up")
    return live


def _record(room, store, event, nonce, **fields):
    db.record(room.log, store, frm=CALLER, to=["room"], kind="system", arc=room.arc,
              body=f"GitHub account {event} {nonce}",
              meta={"event": event, "feature": FEATURE, "verb": runner.ACCOUNT_VERB, "nonce": nonce, **fields})


def _identity(request):
    if request.query:
        raise Refusal(400, f"{PATH} takes no query")
    try:
        body = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        raise Refusal(400, f"{PATH} takes a JSON object") from None
    if not isinstance(body, dict):
        raise Refusal(400, f"{PATH} takes exactly label and owner")
    extra = set(body) - {"label", "owner"}
    if extra:
        raise Refusal(400, f"{PATH} does not handle {sorted(extra)}; it takes exactly label and owner")
    if body.get("label") not in runner.ACCOUNT_ID:
        raise Refusal(400, "label must be 1–64 letters, digits, underscores or hyphens")
    if body.get("owner") not in runner.ACCOUNT_OWNER:
        raise Refusal(400, "owner must be a GitHub owner of 1–100 letters, digits, dots, underscores or hyphens")
    return {"label": body["label"], "owner": body["owner"].lower()}


@machine_route
def enroll(request):
    identity = _identity(request)
    room, store = _live(request)
    try:
        nonce = runner.submit(runner.ACCOUNT_VERB, {"account_id": identity["label"], "owner": identity["owner"]})
    except Exception:
        # Runner and OS exceptions can contain machine paths; they are never page or log text.
        raise Refusal(503, "GitHub enrollment unavailable: the runner submission could not be confirmed") from None
    try:
        _record(room, store, "runner_submit", nonce, **identity)
    except Exception:
        raise Refusal(503, "GitHub enrollment unknown: a request may be queued, but its receipt could not be recorded") from None
    try:
        started, _ = runner.start()
    except Exception:
        started = False
    try:
        _record(room, store, "runner_start", nonce, started=started is True)
    except Exception:
        return _answer(202, {"nonce": nonce, **identity, "outcome": "unknown", "started": started is True})
    return _answer(202, {"nonce": nonce, **identity, "outcome": "pending" if started else "unknown", "started": started is True})


def _submission(room, nonce):
    for event in room.log.by_kind("runner_submit", arc=room.arc):
        meta = event.get("meta") or {}
        if (meta.get("feature") == FEATURE and meta.get("verb") == runner.ACCOUNT_VERB
                and meta.get("nonce") == nonce and meta.get("label") in runner.ACCOUNT_ID
                and meta.get("owner") in runner.ACCOUNT_OWNER and meta["owner"] == meta["owner"].lower()):
            return event
    raise Refusal(404, "no GitHub enrollment was recorded for this nonce")


def _public_result(result, nonce, identity):
    runner.check(result, nonce)
    if result["verb"] != runner.ACCOUNT_VERB:
        raise runner.RunnerError("wrong enrollment verb")
    if "account" not in result:
        return {"outcome": "unknown"}
    if result["account"] != identity["label"] or result["owner"] != identity["owner"]:
        raise runner.RunnerError("wrong enrollment identity")
    if result["state"] == "refused" and result["refusal"] != "none":
        return {"outcome": "refused", "refusal": result["refusal"]}
    public = runner.PUB_LINE.fullmatch(result["pub"])
    if (result["ok"] is True and result["error_code"] == "none" and result["refusal"] == "none"
            and result["state"] in ("created", "present") and public and public.group(1) == identity["label"]):
        return {"outcome": result["state"], "pub": result["pub"]}
    return {"outcome": "unknown"}


@machine_route
def result(request):
    nonce = request.query.get("nonce")
    if set(request.query) != {"nonce"} or not isinstance(nonce, str) or not runner.NONCE.fullmatch(nonce):
        raise Refusal(400, "GitHub enrollment result takes only nonce: 32 lowercase hex characters")
    room, _ = _live(request)
    try:
        submitted = _submission(room, nonce)
        identity = {key: submitted["meta"][key] for key in ("label", "owner")}
        checked = runner.read(nonce)
        if checked is not None:
            answer = _public_result(checked, nonce, identity)
        else:
            timed_out = time.time() - clock.stamp_epoch(submitted["ts"]) >= runner_poll.NO_RESULT_S
            starts = room.log.by_kind("runner_start", arc=room.arc)
            start_failed = any((e.get("meta") or {}).get("feature") == FEATURE
                               and e["meta"].get("nonce") == nonce and e["meta"].get("started") is False for e in starts)
            # RunnerPoll's no_result receipt remains durable; a later read still checks for a late result first.
            timed_out = timed_out or any((e.get("meta") or {}).get("nonce") == nonce
                                         for e in room.log.by_kind("runner_no_result", arc=room.arc))
            answer = {"outcome": "unknown" if timed_out or start_failed else "pending"}
    except Refusal:
        raise
    except Exception:
        raise Refusal(503, "GitHub enrollment result unavailable; success has not been confirmed") from None
    return _answer(200, {"nonce": nonce, **identity, **answer})


def add_routes(register):
    register("POST", PATH, enroll, auth="machine")
    register("GET", PATH + "/result", result, auth="machine")
