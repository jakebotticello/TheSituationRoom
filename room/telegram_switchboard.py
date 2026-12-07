"""T3 S3c (design r2 §5, orch 491335): the room's side of POST /api/telegram/send, used when ROOM_TELEGRAM_VIA_SWITCHBOARD=1.

    post({"text", "reply": False, "ref"})        `say to=phone`
    post({"text", "reply": True, "account"})     the "no OC is seated" reply, for the spool file's account

The room's outbound token (state\\switchboard_outbound.token, read on every call, as letters_out does) is the only credential it holds;
the bot token never reaches a room. Returns None when the switchboard answered 200 {"sent": true}. Otherwise it raises, and the class says
what a caller may claim:
  TelegramError        nothing was sent, or a definite refusal: no credential, nothing listening, HTTP 4xx (other than 408/425/429), 503 (the
                       switchboard has no usable pairing).
  TelegramUnconfirmed  it may have been sent: a timeout or reset, a 200 with a bad body, every 502 (send_route answers 502 for any Bot API
                       failure, an upstream timeout included), 500 and other 5xx, 408/425/429. A caller never says "not delivered" for it.
Messages are the switchboard's own words or a class name; no token is in any of them.
"""
import json

from . import attest, config, switchboard_creds, switchboard_port
from .telegram import SEND_TIMEOUT_S, TelegramError, TelegramUnconfirmed

DETAIL_CHARS = 200
UNCONFIRMED = {408, 425, 429}                       # plus every 5xx but 503 (so every 502)


def _detail(body):
    try:
        document = json.loads(body)
    except ValueError:
        return ""
    return str(document.get("error") or "").strip().split("\n")[0][:DETAIL_CHARS] if isinstance(document, dict) else ""


def post(body):
    token = switchboard_creds.read_token(config.ROOM_HOME.joinpath(*switchboard_creds.ROOM_COPY))
    if token is None:
        raise TelegramError("this room has no switchboard credential, so nothing was sent to Telegram")
    try:
        status, answer = switchboard_port.request(
            token, config.PROJECT, method="POST", path="/api/telegram/send", body=json.dumps(body).encode("utf-8"), timeout=SEND_TIMEOUT_S + 5,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    except attest.ProofRefused:
        raise TelegramError("nothing answered as the switchboard, so nothing was sent to Telegram") from None
    except attest.NotSent as exc:                       # the credential never left
        if isinstance(getattr(exc.cause, "reason", exc.cause), ConnectionRefusedError):
            raise TelegramError("the switchboard is not running, so nothing was sent to Telegram") from None
        raise TelegramError(f"the switchboard did not answer ({type(exc.cause).__name__}), so nothing was sent to Telegram") from None
    except attest.MaybeSent as exc:                     # the request had begun to leave
        raise TelegramUnconfirmed(f"the switchboard did not answer ({type(exc.cause).__name__}); it may have been sent") from None
    try:
        sent = status == 200 and json.loads(answer).get("sent") is True
    except (ValueError, AttributeError):
        sent = False
    if sent:
        return
    detail = _detail(answer)
    why = f"the switchboard answered HTTP {status}" + (f": {detail}" if detail else "")
    if status == 200 or status in UNCONFIRMED or status >= 500 and status != 503:
        raise TelegramUnconfirmed(f"{why}; it may have been sent")
    raise TelegramError(why)
