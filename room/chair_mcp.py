"""The chair's room MCP, over stdio (G81 Track D S3b, P36-11): `python room/chair_mcp.py` lets a vendor client that speaks MCP over
stdio reach the room's POST /mcp, with the room PROVEN before the chair's bearer goes.

A vendor's own HTTP MCP client writes the bearer on its first byte to whatever answers the port. This shim is the chair's client
instead: it reads newline-delimited JSON-RPC from stdin and sends each message through hook_batch.call, the same helper the chair
hooks use: the room proves on the connection the call then uses (attest.CHAIR_CALL, our own key among its proofs), and only then is
the bearer written. No retry, no fallback, no plain request, ever. The answer is written as one line; a 202 or an empty answer (a
notification) writes nothing; stdin EOF exits 0.

The credential comes from the environment only (ROOM_URL, ROOM_ID, ROOM_CHAIR, ROOM_CHAIR_TOKEN, set by the room on the vendor
launch), never argv. It is never printed or put in an error: a failure is one JSON-RPC -32000 error carrying the request's id, whose
data.class names the kind (hook_batch.RoomCallError.kind: env, url, refused, unsent, maybe, overflow, http) and whose text is the
helper's fixed text, never the room's own words, the URL or a header. A notification has no id to answer, so its failure is a stderr
line. A call that began to leave and got no answer (class maybe) is reported as one that MAY HAVE ACTED, and is never replayed.

The room is addressed per call: no session, the chair gate runs on every request as it does for the HTTP entry. A 200 over REPLY_CAP
is a named error, never a cut line. Timeouts are per socket operation, not a wall bound.
"""
import json
import sys

try:
    from . import hook_batch
except ImportError:                                  # run as a bare script: its own folder is on sys.path
    import hook_batch

TIMEOUT_S = 600
REPLY_CAP = 8 << 20


def fail(message, out, err, kind, text):
    """A named -32000 error for `message`, or only a stderr line when nobody awaits an answer (a notification, a batch, a non-object)."""
    if isinstance(message, dict) and "id" in message:
        out.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": f"chair_mcp {kind}: {text}",
                                                                                 "data": {"class": kind}}}) + "\n")
        out.flush()
    else:
        print(f"chair_mcp {kind}: {text}", file=err, flush=True)


def forward(line, out, err):
    try:
        message = json.loads(line)
    except ValueError:
        return fail(None, out, err, "input", "a line that is not JSON was dropped")
    try:
        status, data = hook_batch.call("/mcp", message, TIMEOUT_S, answer_cap=REPLY_CAP)
    except hook_batch.RoomCallError as e:
        text = str(e) + ("; the call may have acted and was NOT retried" if e.kind == "maybe" else "")
        return fail(message, out, err, e.kind, text)
    except Exception as e:                           # noqa: BLE001: the shim must stay up and say what class failed, never its content
        return fail(message, out, err, "shim", f"unexpected {type(e).__name__}")
    if status == 202 or (status == 200 and not data.strip()):
        return None
    if status != 200:
        return fail(message, out, err, "http", f"the room answered HTTP {status}")
    text = data.decode("utf-8", "replace").strip()
    try:
        json.loads(text)
    except ValueError:
        return fail(message, out, err, "http", "the room's answer is not JSON")
    out.write(text + "\n")
    out.flush()
    return None


def main(stdin=None, stdout=None, stderr=None):
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    for stream in (stdin, stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    for line in stdin:
        if line.strip():
            forward(line.strip(), stdout, stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
