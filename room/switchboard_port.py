"""The switchboard's port, in a leaf of its own: the room's clients (letters_out, telegram_switchboard) and the switchboard both read it here, so no
room module imports room.switchboard, whose breakage must never reach a room's approvals (test_switchboard_rooms pins it). Imports nothing from the
switchboard."""
import os

from . import attest, ports

PORT = int(os.environ.get("SWITCHBOARD_PORT", ports.SWITCHBOARD))      # the machine setting (room/ports.py), else 8780
PROVE_PATH = "/api/switchboard/prove"      # the route the switchboard serves (switchboard.PROVE_PATH aliases this)


def request(token, sender, *, method, path, query=None, body=None, headers=None, timeout, mark=None):
    """-> (status, body bytes) of a room's request to the switchboard, sent only after the port proved it holds this room's outbound token
    on the same socket (room/attest.py, direction switchboard-call). `sender` is the calling room's id. Raises attest.ProofRefused (nothing
    sent), attest.NotSent or attest.MaybeSent."""
    return attest.request(PORT, token=token, direction=attest.SWITCHBOARD_CALL, sender=sender, recipient="switchboard",
                          prove_path=PROVE_PATH, extra={"caller": sender}, method=method, path=path, query=query, body=body, headers=headers,
                          timeout=timeout, mark=mark)
