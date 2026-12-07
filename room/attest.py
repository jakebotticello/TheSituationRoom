"""Cold review R21: prove who answers a port BEFORE a bearer goes to it, on the SAME socket the bearer then travels.

An unauthenticated /api/identity says a room's name; a process squatting a down room's port can say it too and then receive
the bearer. Here the responder instead proves it holds the secret the bearer is the other half of, without sending that secret:

    request(port, ...)    prove, then send the real request on the one verified connection -> (status, body bytes)
    mac(...)              the proof both sides compute: HMAC-SHA256(token, protocol | direction | sender | recipient | port | nonce)
    answer(...)           the responder's side: validate the challenge body, return {"proof": hex}

The proof is not a credential: it opens no route, and the direction string keeps one pair's proof from verifying as another's.
The responder fills recipient and port from ITS OWN identity (room id, listening port); the verifier fills them from the room it
means to reach and the port it dialed. Nothing the client sends decides what the responder attests.

One socket, not one object: http.client reopens a connection on its own when the server closed it (auto_open) and closes it
itself after a `Connection: close` reply. So the socket is connected here, auto_open is turned off, and the socket seen after the
proof must be the very one that was connected; a server that closes after the proof gets no bearer. No redirect is followed,
nothing is retried, and a failure once the real request has begun to leave is MaybeSent: it may have acted.
"""
import hmac
import hashlib
import http.client
import json
import re
import secrets
import urllib.parse

try:
    from . import local_http
except ImportError:              # run as a bare script (the chair hooks)
    import local_http

PROTOCOL = b"tsar-prove/1"
STEWARD_CALL, STEWARD_EVENT, LETTER_DELIVERY = "steward-call", "steward-event", "letter-delivery"
SWITCHBOARD_CALL = "switchboard-call"        # a room's outbound bearer to the switchboard (R21 slice 2)
# G81 Track D: the client legs whose responder holds the bearer or only its sha256. Their proof key is a ProofKey (the sha256 of the
# bearer), never the bearer itself; the four directions above keep the raw token as their key, unchanged.
CHAIR_CALL, GUEST_CALL, CANON_SESSION = "chair-call", "guest-call", "canon-session"
CANON_INIT = "canon-init"                    # a forwarder's initialize (and any call with no session yet), keyed by the canon trust key
DERIVED_DIRECTIONS = (CHAIR_CALL, GUEST_CALL, CANON_SESSION, CANON_INIT)
DIRECTIONS = (STEWARD_CALL, STEWARD_EVENT, LETTER_DELIVERY, SWITCHBOARD_CALL) + DERIVED_DIRECTIONS
NONCE = re.compile(r"[0-9a-f]{32}")
PROOF = re.compile(r"[0-9a-f]{64}")
MAX_PROOFS = 8                   # a chair's live keys one reply may prove; more is refused out loud, never cut
PROOF_CAP = 256                  # the most of a proof reply that is read; longer is a failed proof
PROOFS_CAP = 1024                # the same for a {"proofs": [...]} reply (8 x 64 hex plus JSON is about 560)
ANSWER_CAP = 65536               # the real reply, as local_http.answer reads it (an error status: 4096)
ERROR_CAP = 4096


class ProofRefused(Exception):
    """The port did not prove it holds the pair's secret (or proved it wrongly, or closed after the proof). Nothing was sent.
    `status` is the prove reply's HTTP status (an int, as received) or None when there was no usable reply to the proof. It is what an
    unauthenticated port said, so a caller may use it to pick a next step but never as evidence about the other side's state."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class NotSent(Exception):
    """A transport failure before any byte of the real request was written. `cause` is the OSError, ValueError or HTTPException."""

    def __init__(self, cause):
        super().__init__(str(cause))
        self.cause = cause


class MaybeSent(Exception):
    """A failure once the real request began to leave: it may have acted, and nothing here retries it. `cause` as for NotSent."""

    def __init__(self, cause):
        super().__init__(str(cause))
        self.cause = cause


class ProofKey(str):
    """sha256(bearer) as 64 lowercase hex: the key of the DERIVED_DIRECTIONS. Built only by derive() from a bearer, or by of_verifier()
    from a verifier a server already keeps (a guest row's sha256, a canon session's verifier), which is that same hash. The type is what
    keeps a bearer from being used raw and a key from being hashed twice."""

    @classmethod
    def of_verifier(cls, verifier):
        if isinstance(verifier, ProofKey) or not (isinstance(verifier, str) and PROOF.fullmatch(verifier)):
            raise ValueError("a verifier is 64 lowercase hex")
        return cls(verifier)


def derive(bearer):
    if isinstance(bearer, ProofKey) or not (isinstance(bearer, str) and bearer):
        raise TypeError("derive takes the bearer string, never a key")
    return ProofKey(hashlib.sha256(bearer.encode("utf-8")).hexdigest())


def new_nonce():
    return secrets.token_bytes(16).hex()


def mac(token, direction, sender, recipient, port, nonce):
    """The proof, 64 lowercase hex. Every part is ASCII that cannot hold NUL (ids match registry.ID, the direction is one of
    DIRECTIONS, the port is decimal, the nonce is 32 hex), so the NUL join is unambiguous. `token` is a ProofKey for a derived
    direction and a plain str for the other four; the wrong kind is a TypeError."""
    if direction not in DIRECTIONS or not NONCE.fullmatch(nonce):
        raise ValueError("a proof needs a known direction and a 32-hex nonce")
    if isinstance(token, ProofKey) != (direction in DERIVED_DIRECTIONS):
        raise TypeError(f"direction {direction} " + ("needs a ProofKey" if direction in DERIVED_DIRECTIONS else "takes the raw token, not a ProofKey"))
    parts = (PROTOCOL, direction.encode("ascii"), sender.encode("ascii"), recipient.encode("ascii"), str(int(port)).encode("ascii"),
             nonce.encode("ascii"))
    return hmac.new(token.encode("ascii"), b"\0".join(parts), hashlib.sha256).hexdigest()


def challenge(body, extra=()):
    """The responder's check of a challenge body: exactly {nonce} (plus the named `extra` keys) with a 32-hex nonce. -> the nonce, or
    ValueError naming what is wrong (an unhandled key is refused by name, Project Canon 0.4)."""
    if not isinstance(body, dict):
        raise ValueError("a prove request is a JSON object")
    wanted = {"nonce", *extra}
    if set(body) != wanted:
        other, missing = sorted(set(body) - wanted), sorted(wanted - set(body))
        raise ValueError(f"a prove request takes exactly {sorted(wanted)}" + (f"; it does not handle {other}" if other else "")
                         + (f"; missing {missing}" if missing else ""))
    if not (isinstance(body["nonce"], str) and NONCE.fullmatch(body["nonce"])):
        raise ValueError("nonce must be 32 lowercase hex")
    return body["nonce"]


def answer(token, direction, sender, recipient, port, nonce):
    """The responder's reply to a good challenge."""
    return {"proof": mac(token, direction, sender, recipient, port, nonce)}


def answer_many(keys, direction, sender, recipient, port, nonce):
    """The responder's reply when one name holds several live keys (a chair's generations): {"proofs": [hex, ...]}, one per key in the
    order given. None or more than MAX_PROOFS keys is a ValueError: the caller refuses out loud, a longer list is never cut."""
    if not 1 <= len(keys) <= MAX_PROOFS:
        raise ValueError(f"a proofs reply holds 1 to {MAX_PROOFS} keys, not {len(keys)}")
    return {"proofs": [mac(key, direction, sender, recipient, port, nonce) for key in keys]}


def _proved_any(raw, expected):
    """Strict {"proofs": [1..MAX_PROOFS x 64 hex]}; true when `expected` is among them. Every entry is compared, so timing does not say where."""
    try:
        doc = json.loads(raw)
    except ValueError:
        return False
    proofs = doc.get("proofs") if isinstance(doc, dict) and set(doc) == {"proofs"} else None
    if not (isinstance(proofs, list) and 1 <= len(proofs) <= MAX_PROOFS
            and all(isinstance(p, str) and PROOF.fullmatch(p) for p in proofs)):
        return False
    return any([hmac.compare_digest(p.encode("ascii"), expected.encode("ascii")) for p in proofs])


def _proved(raw, expected):
    try:
        doc = json.loads(raw)
    except ValueError:
        return False
    proof = doc.get("proof") if isinstance(doc, dict) and set(doc) == {"proof"} else None
    return isinstance(proof, str) and bool(PROOF.fullmatch(proof)) and hmac.compare_digest(proof.encode("ascii"), expected.encode("ascii"))


def request(port, *, token, direction, sender, recipient, prove_path, extra=None, method, path, query=None, body=None, headers=None,
            proof_timeout=local_http.PEER_TIMEOUT_S, timeout, mark=None, proofs=False, answer_cap=ANSWER_CAP,
            want_headers=False):
    """-> (status, body bytes) of the real request (plus its response headers when `want_headers`), sent only after the peer on `port` proved the pair's secret on the same socket.
    `extra` are the challenge's additional keys (the caller's room id for the event direction). `query` (a dict) is urlencoded onto
    `path` only after the bare origin has passed local_http.check, as local_http.get_local does. `mark(stage)` is called with
    "identity" once the proof verified, "opener_start" before the real request is written, "opener_end" once its headers are in (or it
    failed), "headers" when they came in whole and "body" once the reply is read, so a caller can stamp where time went. Raises ProofRefused (nothing sent), NotSent
    (a transport failure before the real request) or MaybeSent (after). The method, headers and body are the caller's, unchanged.
    `proofs=True` expects the {"proofs": [...]} reply (answer_many) and accepts when this caller's proof is among them; `answer_cap` is
    the most of the real reply read (a 200). `proof_timeout` and `timeout` are socket timeouts per operation, NOT a wall bound: a peer
    that trickles bytes inside them holds the call for longer than either figure."""
    mark = mark or (lambda stage: None)
    try:
        local_http.check(f"http://{local_http.HOST}:{port}{path}")
        local_http.check(f"http://{local_http.HOST}:{port}{prove_path}")
    except ValueError as exc:
        raise NotSent(exc) from None
    nonce = new_nonce()
    conn = http.client.HTTPConnection(local_http.HOST, port, timeout=proof_timeout)
    try:
        try:
            conn.connect()
            sock = conn.sock
            conn.auto_open = 0                       # a dropped connection is an error from here on, never a quiet new one
            conn.request("POST", prove_path, json.dumps({"nonce": nonce, **(extra or {})}).encode("utf-8"),
                         {"Content-Type": "application/json"})
            reply = conn.getresponse()
            cap = PROOFS_CAP if proofs else PROOF_CAP
            raw = reply.read(cap + 1)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise NotSent(exc) from None
        check = _proved_any if proofs else _proved
        if reply.status != 200 or len(raw) > cap or not check(raw, mac(token, direction, sender, recipient, port, nonce)):
            raise ProofRefused(f"port {port} did not prove it is {recipient}", reply.status)
        if reply.will_close or not reply.isclosed() or conn.sock is None or conn.sock is not sock:      # not consumed whole, or not the same open socket
            raise ProofRefused(f"port {port} did not leave its connection open after the proof; the request was not sent")
        mark("identity")
        sock.settimeout(timeout)
        mark("opener_start")
        try:
            conn.request(method, f"{path}?{urllib.parse.urlencode(query)}" if query else path, body, headers or {})
            response = conn.getresponse()
        except (OSError, ValueError, http.client.HTTPException) as exc:
            mark("opener_end")
            raise MaybeSent(exc) from None
        mark("opener_end")
        mark("headers")
        try:
            data = response.read(answer_cap if response.status == 200 else ERROR_CAP)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise MaybeSent(exc) from None
        mark("body")
        return (response.status, data, response.headers) if want_headers else (response.status, data)
    finally:
        conn.close()
