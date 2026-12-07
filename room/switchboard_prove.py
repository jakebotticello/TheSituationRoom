"""POST /api/switchboard/prove (R21 slice 2): a room asks this port to prove it is the switchboard BEFORE the room's outbound bearer is
sent, on the connection the bearer then uses (room/attest.py, direction switchboard-call).

The body is exactly {nonce, caller}. `caller` only SELECTS which room's outbound verifier keys the proof (Store.outbound); it confers no
authority and enters nothing the switchboard attests about itself: the recipient is "switchboard" and the port is this listener's own.
A caller that is unregistered, or has no readable verifier, gets the one fixed 403, so the answer names nothing about which. The
proof is not a bearer and opens no route.
"""
import json

from . import attest, registry

RECIPIENT = "switchboard"
REFUSED = "no proof can be given for that caller"


def prove_route(request, caller):
    from . import switchboard       # imported here: switchboard imports this module
    try:
        body = json.loads(request.body.decode("utf-8"))
        nonce = attest.challenge(body, ("caller",))
    except (UnicodeDecodeError, ValueError) as exc:
        return switchboard._json(400, {"error": str(exc)})
    who = body["caller"]
    token = request.server.credentials.outbound(who) if isinstance(who, str) and registry.ID.fullmatch(who) else None
    if token is None:
        return switchboard._json(403, {"error": REFUSED})
    return switchboard._json(200, attest.answer(token, attest.SWITCHBOARD_CALL, who, RECIPIENT, request.server.server_address[1], nonce))


def add_routes(register):
    from . import switchboard
    register("POST", switchboard.PROVE_PATH, prove_route, auth="none")
