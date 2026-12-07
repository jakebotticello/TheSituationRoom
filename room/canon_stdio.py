"""The canon stdio forwarder (orch#53 S3): `python -m room.canon_stdio` lets a client that only speaks MCP over stdio reach the
switchboard's POST /mcp.

It reads newline-delimited JSON-RPC from stdin, POSTs each message to http://127.0.0.1:<port>/mcp and writes each answer as one line to
stdout; a 202 (a notification) writes nothing and stdin EOF exits 0. It is transparent except for the credential: the client's
initialize goes through untouched, the forwarder keeps the answer's Mcp-Session-Id and _meta.tsarCanonCredential in its own memory,
deletes the credential from the line the client sees, and adds both headers to every later message. The credential is never printed,
logged or put in an error; a diagnostic on stderr names a status and the router's text only.

A body that is not JSON-RPC (the router's own {"error": ...}: the canon route is off, a Host or Origin refusal, a 405) becomes a -32000
error carrying the request's id, and so does an unreachable switchboard. Only a JSON-RPC -32001 "unknown or expired session" while a
session is held is session expiry (the route-off 404 is not): the forwarder initializes again ONCE with the client's own initialize,
adopts the new session, and answers the ORIGINAL call with an error naming the new sid. It never replays the call, because the new
session has none of the old session's boot, anchor set or declarations. A 403 keeps the session and is relayed as it came.

G81 S2: nothing goes out until the switchboard proves itself. A session call that cannot be proved because the prove answer was a 403
(which an unauthenticated port can say as well as the store) starts ONE initialize proved by the trust key, never the old credential; a
proof that came back wrong (a 200) refuses and keeps the session. An initialize from the client always uses the trust key.
"""
import json
import sys

from . import attest, canon_trust
from .switchboard_port import PORT

TIMEOUT = 60
EXPIRED = "unknown or expired session"
REPLY_CAP = 8 << 20                  # the most of an answer that is shown; a longer one is a named error, never a cut line
PROVE_INIT, PROVE_SESSION = "/mcp/prove-init", "/mcp/prove"


class ProofError(RuntimeError):
    """Nothing was sent: the trust key is unusable, or the peer did not prove it is the switchboard. The text is shown as the error.
    `status` is the peer's HTTP answer to the proof, or None when there was none to use (a trust-key failure, or a peer that closed or did
    not keep the socket open after a verified proof): what an unproven port said, never evidence."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Forwarder:
    def __init__(self, port, stdout, stderr):
        self.port, self.url, self.out, self.err = port, f"http://127.0.0.1:{port}/mcp", stdout, stderr
        self.sid = self.credential = self.initialize = None

    def say(self, text):
        print(f"canon_stdio: {text}", file=self.err, flush=True)

    def emit(self, answer):
        self.out.write(json.dumps(answer) + "\n")
        self.out.flush()

    def fail(self, message, text):
        """A named -32000 error for `message`, or only a stderr line when it was a notification and nobody awaits an answer."""
        if isinstance(message, dict) and "id" in message:
            self.emit({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32000, "message": text}})
        else:
            self.say(text)

    def post(self, raw, session=True):
        """-> (status, headers, parsed body or None, text). Nothing goes out until the switchboard proved itself on the connection the
        request travels: with a session, by the verifier of that session's credential (attest.CANON_SESSION, which the credential is the
        other half of); with none (an initialize, a re-initialize, a call before any session), by the canon trust key read fresh from its
        file (attest.CANON_INIT). A missing or bad key, or a refused proof, raises ProofError and sends nothing, with no plain fallback.
        An unreachable switchboard, or a request that may have been delivered, raises OSError."""
        headers = {"Content-Type": "application/json"}
        with_session = session and self.sid
        if with_session:
            headers["Mcp-Session-Id"] = self.sid
            headers["Authorization"] = f"Bearer {self.credential}"
            proof = dict(token=attest.derive(self.credential), direction=attest.CANON_SESSION, sender=self.sid, prove_path=PROVE_SESSION,
                         extra={"sid": self.sid})
        else:
            try:
                key = canon_trust.read()
            except canon_trust.TrustError as exc:
                raise ProofError(str(exc)) from None
            proof = dict(token=key, direction=attest.CANON_INIT, sender="forwarder", prove_path=PROVE_INIT)
        try:
            status, body, head = attest.request(self.port, recipient="switchboard", method="POST", path="/mcp", body=raw, headers=headers,
                                                timeout=TIMEOUT, answer_cap=REPLY_CAP + 1, want_headers=True, **proof)
        except attest.ProofRefused as exc:
            raise ProofError(f"the switchboard did not prove itself (or the canon route is off), so nothing was sent: {exc}", exc.status) from None
        except attest.NotSent as exc:
            raise OSError(f"{exc.cause}") from None
        except attest.MaybeSent as exc:
            raise OSError(f"the request had begun to leave and its answer was lost; it may have been delivered: {exc.cause}") from None
        if len(body) > REPLY_CAP:
            raise OSError(f"the switchboard's answer is over {REPLY_CAP} bytes and was not shown")
        text = body.decode("utf-8", "replace").strip()
        try:
            parsed = json.loads(text) if text else None
        except ValueError:
            parsed = None
        return status, head, parsed, text

    def adopt(self, head, parsed):
        """Keep the new session's sid and credential, and delete the credential from `parsed` before anything is shown."""
        meta = parsed["result"].get("_meta") if isinstance(parsed.get("result"), dict) else None
        credential = meta.pop("tsarCanonCredential", None) if isinstance(meta, dict) else None
        if isinstance(meta, dict) and not meta:
            del parsed["result"]["_meta"]
        sid = head.get("Mcp-Session-Id")
        if sid and credential:
            self.sid, self.credential = sid, credential

    def reinitialize(self, message, lead="the canon session expired"):
        """One initialize with the client's own, proved by the trust key (never the old credential). Success adopts the new session; any
        failure keeps the old sid and credential. Either way `message` is answered with an error, never replayed."""
        try:
            status, head, parsed, text = self.post(json.dumps(self.initialize).encode(), session=False)
        except OSError as exc:
            return self.fail(message, f"{lead} and the switchboard is unreachable for a new one: {exc}")
        except ProofError as exc:
            return self.fail(message, f"{lead} and no new one was started: {exc}")
        if not (isinstance(parsed, dict) and "result" in parsed):
            return self.fail(message, f"{lead} and a new one was refused (HTTP {status}): {_reason(parsed, text)}")
        self.adopt(head, parsed)
        self.fail(message, f"{lead} and a new authenticated one started (sid {self.sid}); this call was NOT retried. The old "
                           "session's boot, anchor set and declarations are not carried over: call boot and anchor_set again")

    def forward(self, line):
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        opening = isinstance(message, dict) and message.get("method") == "initialize"     # an initialize needs no session, so a stale one is no gate
        try:
            status, head, parsed, text = self.post(line.encode("utf-8"), session=not opening)
        except OSError as exc:
            return self.fail(message, f"the switchboard is unreachable at {self.url}: {exc}")
        except ProofError as exc:
            if exc.status == 403 and self.sid and self.initialize and not opening:      # a session call only; the unauthenticated 'no such live session' answer: ONE attempt to start a proved one
                return self.reinitialize(message, "the canon session could not be proved")
            return self.fail(message, str(exc))
        if not text:
            return None
        if not (isinstance(parsed, dict) and parsed.get("jsonrpc")):
            if status == 404 and str(_reason(parsed, text)).startswith("no such route"):
                return self.fail(message, "the canon route is not enabled on the switchboard")
            return self.fail(message, f"the switchboard answered HTTP {status}: {_reason(parsed, text)}")
        error = parsed.get("error")
        if (status == 404 and self.sid and isinstance(error, dict) and error.get("code") == -32001
                and str(error.get("message", "")).startswith(EXPIRED)):
            return self.reinitialize(message)
        if isinstance(message, dict) and message.get("method") == "initialize" and "result" in parsed:
            self.initialize = message
            self.adopt(head, parsed)
        return self.emit(parsed)


def _reason(parsed, text):
    return parsed.get("error", text) if isinstance(parsed, dict) else text


def main(stdin=None, stdout=None, stderr=None, port=None):
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    for stream in (stdin, stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    forwarder = Forwarder(port or PORT, stdout, stderr)
    for line in stdin:
        if line.strip():
            forwarder.forward(line.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
