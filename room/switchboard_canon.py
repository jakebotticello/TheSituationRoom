"""The switchboard's canon MCP route (orch#53, P21-35 S1b/S2a): POST /mcp carries JSON-RPC to room.canon_mcp.

Registered only when the `canon` flag is on (off by default). Its auth is "loopback": the exact Host check and the loopback bind, and
a request carrying any Origin header is refused before the body is read (switchboard.Handler._caller). That admits a local process
such as a client's stdio forwarder or an IDE, and no browser page. This one handler is the whole gate; it answers by this matrix
(the session id is Mcp-Session-Id, the credential is Authorization: Bearer):

    no sid, no credential     read tool or other call: runs, no stamp.        session tool: 400
    credential, no sid        as the row above; a sid is never derived from the credential.
    unknown or expired sid    404 for everything but initialize (the client re-initializes)
    known sid, no credential  read tool or other call: runs, no stamp.        session tool: 403
    known sid, wrong one      403 and the session is kept, for every call
    known sid, right one      verified: the call runs and stamps only its own session

Session tools are boot, anchor, anchor_set, declare and undeclare. undeclare alone may name another sid (it retires any declared seat);
the tool records the verified caller. join, leave and the guest_* tools (switchboard_guest.py) are session tools too, and the
tool list ends with them.

`initialize` mints a session and returns its sid in the Mcp-Session-Id header and its credential once, in the result's
_meta.tsarCanonCredential. The credential is never logged or echoed; a forwarder strips it before the client sees it. A session
tool's `sid` argument must equal the verified sid. A notification is answered 202 with no body, as Streamable HTTP asks; a GET is a
405 from the router.
"""
import json
import re
import sys

from . import attest, canon_decls, canon_mcp, canon_serve, canon_session_tools, canon_sessions, canon_trust, resolve, switchboard_guest

JSON = {"Content-Type": "application/json"}
SESSION_TOOLS = frozenset({"boot", "anchor", "anchor_set", "declare", "undeclare"})
STORE = None


def _default_store():
    return canon_sessions.SessionStore(canon_serve.MACHINE / "canon_sessions.json",
                                       resolve.switchboard_secret_dir() / "canon_verifiers.json")


def _refuse(status, code, message, ident=None):
    return status, JSON, json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}).encode()


def _call_name(message):
    params = message.get("params") if isinstance(message, dict) and message.get("method") == "tools/call" else None
    name = params.get("name") if isinstance(params, dict) else None
    return (name, params.get("arguments")) if isinstance(name, str) else (None, None)


def _initialize(message):
    answer = canon_mcp.handle(message)
    if "result" not in answer:
        return 200, JSON, json.dumps(answer).encode()
    client = (message.get("params") or {}).get("clientInfo") if isinstance(message.get("params"), dict) else None
    name = client.get("name") if isinstance(client, dict) else None
    try:
        sid, credential = STORE.mint(name if isinstance(name, str) and name else "unknown")
    except (canon_sessions.StoreError, OSError) as exc:
        return _refuse(500, -32603, f"no session was issued: {exc}", answer["id"])
    switchboard_guest.note_client(sid, message)         # the incoming initialize's key names, for a later join's reply
    answer["result"]["_meta"] = {"tsarCanonCredential": credential}
    return 200, {**JSON, "Mcp-Session-Id": sid}, json.dumps(answer).encode()


def mcp_route(request, caller):
    try:
        message = json.loads(request.body)
    except ValueError:
        return _refuse(400, -32700, "not JSON")
    if isinstance(message, dict) and message.get("method") == "initialize":
        return _initialize(message)
    ident = message.get("id") if isinstance(message, dict) else None
    name, arguments = _call_name(message)
    guest_tool = switchboard_guest.owns(name)
    session_tool = name in SESSION_TOOLS or guest_tool
    sid = request.headers.get("Mcp-Session-Id")
    scheme, _, credential = (request.headers.get("Authorization") or "").partition(" ")
    credential = credential if scheme == "Bearer" else ""
    verified = None
    if sid:
        try:
            state = STORE.check(sid, credential)
        except canon_sessions.StoreError as exc:
            return _refuse(500, -32603, f"the session store is unreadable: {exc}", ident)
        if state == "unknown":
            return _refuse(404, -32001, "unknown or expired session: initialize again", ident)
        if state == "bad" or (state == "none" and session_tool):
            return _refuse(403, -32001, "this session needs its credential", ident)
        verified = sid if state == "ok" else None
    elif session_tool:
        return _refuse(400, -32001, f"{name} needs a session: initialize and send Mcp-Session-Id with its credential", ident)
    if session_tool and name != "undeclare" and isinstance(arguments, dict) \
            and any(arguments.get(k) not in (None, "", verified) for k in ("sid", "session_id")):      # undeclare retires any declared sid
        return _refuse(200, -32602, "sid names another session", ident)
    if guest_tool:                                   # P23-81 S2: join, leave and guest_*; a verified session is certain here
        token = canon_sessions.CURRENT.set(verified)     # a guest call is activity: the same stamp refreshes last_seen, so the TTL is idle time
        try:
            STORE.stamp(name)
        except canon_sessions.StoreError as exc:
            return _refuse(500, -32603, f"the session store is unreadable: {exc}", ident)
        finally:
            canon_sessions.CURRENT.reset(token)
        return 200, JSON, json.dumps(switchboard_guest.call(message, verified, request, STORE)).encode()
    token = canon_sessions.CURRENT.set(verified)
    try:
        answer = canon_mcp.handle(message)
    finally:
        canon_sessions.CURRENT.reset(token)
    if answer is not None and message.get("method") == "tools/list" and "result" in answer:
        answer["result"]["tools"] += switchboard_guest.tools_list()
    return (202, {}, b"") if answer is None else (200, JSON, json.dumps(answer).encode())


PROVE_PATH = "/mcp/prove"
SID = re.compile(r"[A-Za-z0-9_-]{1,64}")
PROVE_REFUSED = "no proof can be given for that session"


def prove_route(request, caller):
    """POST /mcp/prove (G81 Track D, attest.CANON_SESSION): a forwarder asks this port to prove it holds the session's verifier BEFORE
    the session's credential is sent, on the connection the credential then uses. Exactly {nonce, sid}; `sid` only SELECTS the live
    session whose verifier keys the proof. An unknown, expired or malformed sid gets the one fixed 403. The proof shows this peer holds
    the verifier minted at that session's initialize: it is continuity, not first-contact authenticity. No bearer, no stamp, no write."""
    from . import switchboard       # imported here: switchboard imports this module
    try:
        body = json.loads(request.body.decode("utf-8"))
        nonce = attest.challenge(body, ("sid",))
    except (UnicodeDecodeError, ValueError) as exc:
        return switchboard._json(400, {"error": str(exc)})
    sid = body["sid"]
    try:
        key = STORE.proof_key(sid) if isinstance(sid, str) and SID.fullmatch(sid) else None
    except canon_sessions.StoreError as exc:
        return switchboard._json(500, {"error": f"the session store is unreadable: {exc}"})
    if key is None:
        return switchboard._json(403, {"error": PROVE_REFUSED})
    return switchboard._json(200, attest.answer(key, attest.CANON_SESSION, sid, "switchboard", request.server.server_address[1], nonce))


PROVE_INIT_PATH = "/mcp/prove-init"


def prove_init_route(request, caller):
    """POST /mcp/prove-init (G81 Track D S2, attest.CANON_INIT): a forwarder asks this port to prove it holds the canon trust key BEFORE
    its initialize (or any call with no session) is sent, on the connection that request then travels. Exactly {nonce}. The key is read
    from its file on each call; a missing, unreadable or malformed file is a 503 naming the class, never a regenerated key. No bearer, no write."""
    from . import switchboard       # imported here: switchboard imports this module
    try:
        nonce = attest.challenge(json.loads(request.body.decode("utf-8")))
    except (UnicodeDecodeError, ValueError) as exc:
        return switchboard._json(400, {"error": str(exc)})
    try:
        key = canon_trust.read()
    except canon_trust.TrustError as exc:
        return switchboard._json(503, {"error": str(exc)})
    return switchboard._json(200, attest.answer(key, attest.CANON_INIT, "forwarder", "switchboard", request.server.server_address[1], nonce))


def add_routes(register):
    global STORE
    try:
        canon_trust.ensure()
    except canon_trust.TrustError as exc:         # the routes stay registered; prove-init answers 503 until the file is fixed by hand
        print(f"switchboard canon: {exc}", file=sys.stderr, flush=True)
    STORE = _default_store()
    canon_serve.STAMP[0] = STORE.stamp
    canon_session_tools.bind(STORE)
    canon_decls.bind(canon_decls.Decls())
    canon_decls.bind_sessions(STORE)
    canon_serve.DECL_STAMP[0] = canon_decls.stamp
    register("POST", "/mcp", mcp_route, auth="loopback")
    register("POST", PROVE_PATH, prove_route, auth="none")
    register("POST", PROVE_INIT_PATH, prove_init_route, auth="none")
