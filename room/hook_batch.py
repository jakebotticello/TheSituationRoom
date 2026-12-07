"""What the three chair hooks (prompt, PostToolUse, Stop) share about a mail BATCH (room/batches.py).

A hook that prints a batch leaves `emitted.json` in ROOM_CHAIR_DIR: the batch's id, written AFTER the print is flushed. The
next PostToolUse or Stop sends it back as `emitted`, which is the room's only proof the batch reached the chair. A hook that
timed out, died before printing, or never printed leaves no stamp, so nothing is acked and the room re-sends. A crash between
the flush and the stamp is a re-send too: the chair may see a batch twice (at-least-once, deduped by the ids it names).

Stdlib only; runs inside a bare-script hook, so it never imports the room.
"""
import json
import os
import re
import sys
import tempfile
import urllib.parse

try:
    from . import attest, local_http
except ImportError:                                  # run as a bare script
    import attest
    import local_http

TIMEOUT_S = 5
PROOF_WAIT_S = 30        # the socket timeout per read while the room answers a proof (not a total bound); the call after it has its own
ANSWER_CAP = 65536       # a 200 longer than this is a named error, never a cut decision; a non-200 is read to attest.ERROR_CAP
PROVE_PATH = "/api/chair/prove"
ROOM_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _path():
    d = os.environ.get("ROOM_CHAIR_DIR") or tempfile.gettempdir()
    return os.path.join(d, "emitted.json" if os.environ.get("ROOM_CHAIR_DIR") else f"room-{os.environ.get('ROOM_CHAIR') or 'unknown'}-emitted.json")


def emitted():
    """The id of the batch this chair's last hook printed, or None."""
    try:
        with open(_path(), encoding="utf-8") as fh:
            batch = json.load(fh).get("batch")
    except (OSError, ValueError, AttributeError):
        return None
    return batch if isinstance(batch, str) and batch else None


def stamp(batch_id):
    try:
        with open(_path(), "w", encoding="utf-8") as fh:
            json.dump({"batch": batch_id}, fh)
    except OSError:
        pass                   # an unwritten stamp only costs a re-send


def clear():
    try:
        os.remove(_path())
    except OSError:
        pass


class RoomCallError(Exception):
    """A call to the room that did not complete. `kind`: env (a setting is missing or malformed), url (ROOM_URL is not the local room),
    refused (the room did not prove itself: nothing was sent, and that says nothing about whether it is up), unsent (a transport failure
    before the call was written), maybe (it began to leave: it may have acted), overflow (a 200 over ANSWER_CAP), http (a non-200,
    `status`). The text names a class and a status, never the token, the URL or the room's own words. `cause` is the transport error."""

    def __init__(self, kind, text, cause=None, status=None):
        super().__init__(text)
        self.kind, self.cause, self.status = kind, cause, status


def call(path, body, timeout, mark=None, answer_cap=ANSWER_CAP):
    """POST `body` (a dict) to the room's `path` as this chair -> (status, the answer's bytes), after the room has PROVED, on the
    connection the call then uses, that it is the room named by ROOM_ID and holds this chair's key (attest.CHAIR_CALL): the bearer is
    written only after that proof, and never on a refused one. Our own proof must be among the room's (one per live generation of the
    key). No retry and no fallback. A 200 over `answer_cap` (default ANSWER_CAP; the MCP shim passes its own), a non-200's body past
    attest's cap and every failure are RoomCallError or a status the caller reads; `mark(stage)` is attest's ('opener_start' is the
    moment the real call begins to be written). `timeout` is per socket operation, not a total wall bound."""
    url, chair, token, room = (os.environ.get(k) for k in ("ROOM_URL", "ROOM_CHAIR", "ROOM_CHAIR_TOKEN", "ROOM_ID"))
    if not (url and chair and token and room):
        raise RoomCallError("env", "ROOM_URL / ROOM_CHAIR / ROOM_CHAIR_TOKEN / ROOM_ID not set in the chair's settings env")
    if not (ROOM_ID.fullmatch(room) and chair.isascii() and token.isascii()):
        raise RoomCallError("env", "ROOM_ID, ROOM_CHAIR or ROOM_CHAIR_TOKEN is malformed")
    try:
        parts = urllib.parse.urlsplit(local_http.check(url))
    except local_http.BadRoomURL:
        raise RoomCallError("url", "ROOM_URL is not the room's address") from None
    if parts.path not in ("", "/"):
        raise RoomCallError("url", "ROOM_URL carries a path")
    try:
        status, data = attest.request(
            parts.port, token=attest.derive(token), direction=attest.CHAIR_CALL, sender=chair, recipient=room, prove_path=PROVE_PATH,
            extra={"chair": chair}, method="POST", path=path, body=json.dumps(body).encode("utf-8"), proofs=True, answer_cap=answer_cap + 1,
            headers={"Content-Type": "application/json", "X-Room-Chair": chair, "Authorization": f"Bearer {token}"},
            timeout=timeout, proof_timeout=min(timeout, PROOF_WAIT_S), mark=mark)
    except attest.ProofRefused:
        raise RoomCallError("refused", "the room did not prove itself, so the call was not sent") from None
    except attest.NotSent as e:
        raise RoomCallError("unsent", f"the call was not sent ({type(e.cause).__name__})", cause=e.cause) from None
    except attest.MaybeSent as e:
        raise RoomCallError("maybe", f"the call began to leave and no answer was read ({type(e.cause).__name__})", cause=e.cause) from None
    if status == 200 and len(data) > answer_cap:
        raise RoomCallError("overflow", f"the room's answer is over {answer_cap} bytes and was not read")
    return status, data


def post(route, body):
    """POST `body` to the room's /api/chair/<route> as this chair; -> the answer's dict. Raises on any failure, a non-200 included."""
    status, data = call(f"/api/chair/{route}", body, TIMEOUT_S)
    if status != 200:
        raise RoomCallError("http", f"the room answered HTTP {status}", status=status)
    answer = json.loads(data or b"{}")
    if not isinstance(answer, dict):
        raise ValueError("the room's answer is not an object")
    return answer


def print_context(event_name, text, batch_id):
    """Print `text` as the hook's additionalContext, flush, and ONLY THEN stamp the batch id."""
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}))
    sys.stdout.flush()
    if batch_id:
        stamp(batch_id)
