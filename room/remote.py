"""The phone page's own door (P20-1, orch#297): a SECOND loopback socket that serves four routes, the Code Map's share
family, and nothing else.

    GET|HEAD /share/...           one frozen publication and its viewer's built files (codeboard_share.Shares.serve; P52-12,
                                  revw3 room:1305682): the handle in the path is the whole credential, no bearer
    GET  /remote                  the page (web/remote.html): static, no token in it, no data; the owner opens it, pastes their bearer
    GET  /api/remote/state        {now, boot_id, room_id, arc, default_chair, chairs[], roster[]}: the trimmed roster
    GET  /api/remote/conversation ?chair=&limit=1..50&before=room:N -> {chair, events[], older_before, more}
    POST /api/remote/say          {chair, body} -> {seq, id, to, kind}: the owner to ONE configured chair, kind say, text only

The boundary is WHICH SOCKET accepted the connection, never a header (REV room:1121477, OC room:1121774): this handler
does not subclass the cockpit's, forwards nothing and has no static serving, no token injection, no /events, no /mcp. Any other
path is a 404 and any other method a 405, whatever Host or forwarding header arrives. The room token never reaches it.

The bearer gates the DATA and the say. A device is minted from the cockpit (POST /api/remote on the main listener, strict
Origin): the bearer is shown once in that answer and state\\remote\\devices.json holds only its sha256, never the token.
The port is state\\remote\\port.json {"port": N}; absent means the listener is off. The cockpit sets or clears it (POST /api/remote
{op: port, port}); the socket is chosen at boot only, so a change takes effect at the next start. A bind that fails is a named error on the
room's error board and a line on stderr, never another port or a broader bind.
"""
import hashlib
import hmac
import json
import re
import secrets
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import codeboard_share, config, conversation, db, jsonstore, roomconfig
from .store import utc_now

HOST = "127.0.0.1"
NAME_RE = re.compile(r"[a-z][a-z0-9]{1,15}")
DEVICES_MAX = 8
LIMIT_DEFAULT, LIMIT_MAX = 30, 50
ROSTER_KEYS = ("chair", "role", "vendor", "model", "state", "arc")
EVENT_KEYS = ("id", "ts", "from", "to", "kind", "body")
CONVERSATION_PARAMS = ("chair", "limit", "before")
SAY_KEYS = {"chair", "body"}
PAGE_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class RemoteError(Exception):
    """A refusal with its status and a reason that names what was wrong."""

    def __init__(self, status, detail):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _dir():
    return config.STATE / "remote"


def devices_path():
    return _dir() / "devices.json"


def port_path():
    return _dir() / "port.json"


def valid_port(port):
    """True for a port the phone door may use: a real int (never a bool), 1024-65535, and not the cockpit's own."""
    return type(port) is int and 1024 <= port <= 65535 and port != config.PORT


def load_port():
    """-> the remote listener's port, or None when the file is absent (the listener is off). A file that is there and wrong
    raises ValueError by name: the caller reports it and starts nothing."""
    path = port_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} is unreadable: {type(e).__name__}: {e}") from e
    port = data.get("port") if isinstance(data, dict) and set(data) == {"port"} else None
    if not valid_port(port):
        raise ValueError(f'{path} must be exactly {{"port": N}} with N in 1024-65535 and not the cockpit\'s {config.PORT}')
    return port


def save_port(port):
    """Save the door's port (an int) or clear it (None: the listener is off at the next start). Writes only port.json and reads
    it back through load_port. -> the port that reads back. Nothing here opens, closes or rebinds a socket. RemoteError 400
    for a bad port; a write, clear or readback failure raises (OSError, ValueError, or RemoteError 500 on a mismatch)."""
    if port is not None and not valid_port(port):
        raise RemoteError(400, f"port must be null or a whole number in 1024-65535 that is not the cockpit's {config.PORT}")
    if port is None:
        port_path().unlink(missing_ok=True)
    else:
        jsonstore.write_atomic(port_path(), {"port": port})
    got = load_port()
    if got != port:
        raise RemoteError(500, f"asked for port {port!r} but port.json reads back {got!r}")
    return got


def _digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Devices:
    """The phones' bearers: name -> {sha256, fingerprint, added}. Nothing raw is ever written; revoke removes the entry."""

    def add(self, name):
        """Mint a bearer for `name`. -> {name, fingerprint, token}: the only time the token exists outside the phone."""
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise RemoteError(400, "a device name is 2-16 lowercase letters and digits, starting with a letter")
        token = secrets.token_urlsafe(32)
        row = {"sha256": _digest(token), "fingerprint": _digest(token)[:8], "added": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}

        def edit(data):
            rows = data.setdefault("devices", {})
            if name in rows:
                raise RemoteError(409, f"device {name} exists; revoke it first")
            if len(rows) >= DEVICES_MAX:
                raise RemoteError(409, f"at most {DEVICES_MAX} devices; revoke one first")
            rows[name] = row
        jsonstore.update(devices_path(), edit)
        return {"name": name, "fingerprint": row["fingerprint"], "token": token}

    def revoke(self, name):
        def edit(data):
            if name not in data.get("devices", {}):
                raise RemoteError(404, f"no device named {name!r}")
            del data["devices"][name]
        jsonstore.update(devices_path(), edit)

    def rows(self):
        """The cockpit's list: name, fingerprint, added. Never the digest."""
        return [{"name": n, "fingerprint": r.get("fingerprint"), "added": r.get("added")}
                for n, r in sorted(jsonstore.load(devices_path()).get("devices", {}).items())]

    def verify(self, token):
        """-> the device's name for a live bearer, else None. Every entry is compared, so timing names nothing."""
        digest, found = _digest(token), None
        for name, row in jsonstore.load(devices_path()).get("devices", {}).items():
            if hmac.compare_digest(digest.encode(), str(row.get("sha256")).encode()):
                found = name
        return found


class RemoteHandler(BaseHTTPRequestHandler):
    """The four routes. Independent of the cockpit's handler: a path or method not in ROUTES is refused here and goes nowhere."""
    server_version = "TSaRRemote"
    protocol_version = "HTTP/1.1"
    timeout = 30            # an idle or half-sent connection is dropped, not held on its thread forever

    def log_message(self, *_):
        pass

    def _send(self, status, payload, ctype="application/json; charset=utf-8", extra=None):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        for k, v in {"Content-Type": ctype, "Content-Length": str(len(raw)), "Cache-Control": "no-store",
                     "X-Content-Type-Options": "nosniff", **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _dispatch(self):
        try:
            parts = urlsplit(self.path)
            if parts.path.startswith(codeboard_share.PREFIX):
                return self._share(parts.path)
            route = ROUTES.get(parts.path)
            if route is None:
                raise RemoteError(404, "no such route")
            method, handler, gated = route
            if self.command != method:
                self.close_connection = True
                return self._send(405, {"error": "method not allowed", "detail": f"{parts.path} takes {method}"}, extra={"Allow": method})
            device = self._bearer() if gated else None
            return handler(self, parse_qs(parts.query, keep_blank_values=True), device)
        except RemoteError as e:
            self.close_connection = True      # a refusal can come before the body was read; unread bytes would poison the next request
            return self._send(e.status, {"error": "refused", "detail": e.detail})
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            return
        except Exception as e:  # noqa: BLE001: fail loud with the type and message, never a blank 500
            self.close_connection = True
            return self._send(500, {"error": type(e).__name__, "detail": str(e)})

    def _share(self, path):
        if self.command not in ("GET", "HEAD"):
            self.close_connection = True
            return self._send(405, {"error": "method not allowed", "detail": "a share takes GET or HEAD"}, extra={"Allow": "GET, HEAD"})
        if self.server.shares is None:
            raise RemoteError(404, "no such route")
        status, ctype, body, headers = self.server.shares.serve(path)
        self._send(status, body, ctype, headers)

    do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _dispatch

    def _bearer(self):
        """-> the device name. One refusal for a missing, wrong, malformed or revoked bearer alike."""
        head = self.headers.get("Authorization") or ""
        scheme, _, token = head.partition(" ")
        name = self.server.devices.verify(token.strip()) if scheme.lower() == "bearer" and token.strip() else None
        if name is None:
            raise RemoteError(401, "a live remote bearer is required")
        return name

    def _chair(self, chair):
        if not isinstance(chair, str) or not self.server.seating.configured(chair):
            raise RemoteError(400, f"{chair!r} is not a room chair; configured: {list(self.server.seating.chairs)}")
        return chair

    def _default_chair(self):
        cfg = roomconfig.current()
        holders = cfg.holders("OC", self.server.room.arc) if cfg is not None else ()
        return holders[0] if len(holders) == 1 else None

    # ---- the four routes --------------------------------------------------------------------------------------------
    def page(self, q, device):
        if q:
            raise RemoteError(400, "/remote takes no query")
        try:
            html = (config.WEB_DIR / "remote.html").read_bytes()
        except OSError as e:
            raise RemoteError(503, f"the remote page could not be read ({type(e).__name__})") from e
        self._send(200, html, "text/html; charset=utf-8", {"Content-Security-Policy": PAGE_CSP, "Referrer-Policy": "no-referrer"})

    def state(self, q, device):
        if q:
            raise RemoteError(400, "/api/remote/state takes no query")
        srv = self.server
        with srv.store.lock:
            roster = [{k: r.get(k) for k in ROSTER_KEYS} for r in srv.store.roster if r.get("origin") == "room" and r.get("chair")]
        self._send(200, {"now": utc_now(), "boot_id": srv.store.boot_id, "room_id": config.PROJECT,
                         "arc": srv.room.arc, "default_chair": self._default_chair(), "chairs": list(srv.seating.chairs), "roster": roster})

    def conversation(self, q, device):
        extra = sorted(set(q) - set(CONVERSATION_PARAMS))
        if extra:
            raise RemoteError(400, f"/api/remote/conversation takes {list(CONVERSATION_PARAMS)}, not {extra}")
        if any(len(v) != 1 for v in q.values()):
            raise RemoteError(400, "each parameter is given once")
        chair = q["chair"][0] if "chair" in q else self._default_chair()
        if chair is None:
            raise RemoteError(400, "chair is required: the room has no single OC to default to")
        self._chair(chair)
        try:
            limit = int(q["limit"][0]) if "limit" in q else LIMIT_DEFAULT
        except ValueError:
            limit = 0
        if not 1 <= limit <= LIMIT_MAX:
            raise RemoteError(400, f"limit is an integer from 1 to {LIMIT_MAX}")
        before = q["before"][0] if "before" in q else None
        if before == "":
            raise RemoteError(400, "before must be a room event id when given, not blank")
        try:
            events, older, more = conversation.page(self.server.room.log, self.server.room.arc, chair, limit, before)
        except conversation.NotInConversation as e:
            raise RemoteError(400, str(e)) from e
        self._send(200, {"chair": chair, "events": [{k: e.get(k) for k in EVENT_KEYS} for e in events], "older_before": older, "more": more})

    def say(self, q, device):
        if q:
            raise RemoteError(400, "/api/remote/say takes no query")
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise RemoteError(400, "bad Content-Length") from None
        if not 0 < n <= config.BODY_MAX_BYTES:
            raise RemoteError(400 if n <= 0 else 413, "empty body" if n <= 0 else f"body over {config.BODY_MAX_BYTES // 1024} KB")
        try:
            body = json.loads(self.rfile.read(n).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise RemoteError(400, f"body is not JSON: {e}") from e
        if not isinstance(body, dict) or set(body) != SAY_KEYS:
            raise RemoteError(400, f"/api/remote/say takes exactly {sorted(SAY_KEYS)}")
        chair, text = self._chair(body["chair"]), body["body"]
        if not isinstance(text, str) or not text.strip():
            raise RemoteError(400, "body is empty")
        size = len(text.encode("utf-8"))
        if size > config.JAKE_BODY_CAP:
            raise RemoteError(413, f"body is {size} bytes, over JAKE_BODY_CAP ({config.JAKE_BODY_CAP} bytes)")
        srv = self.server
        ev = db.record(srv.room.log, srv.store, frm="jake", to=[chair], kind="say", body=text.strip(), arc=srv.room.arc,
                       meta={"via": "remote", "device": device})
        with srv.store.lock:
            seq = srv.store.events[ev["id"]]["seq"]
        self._send(200, {"seq": seq, "id": ev["id"], "to": ev["to"], "kind": "say"})


# path -> (the one method, handler, needs the bearer)
ROUTES = {
    "/remote": ("GET", RemoteHandler.page, False),
    "/api/remote/state": ("GET", RemoteHandler.state, True),
    "/api/remote/conversation": ("GET", RemoteHandler.conversation, True),
    "/api/remote/say": ("POST", RemoteHandler.say, True),
}


class RemoteServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # on Windows SO_REUSEADDR lets a second bind on a taken port succeed silently; a collision must raise

    def __init__(self, port, store, room, seating, devices, shares=None):
        super().__init__((HOST, port), RemoteHandler)       # the host is a constant here: there is no argument to widen it
        self.store, self.room, self.seating, self.devices, self.shares = store, room, seating, devices, shares


class Listener:
    """The runtime's holder of the socket: close() ends the serve loop and releases the port."""

    def __init__(self, server):
        self.server = server
        self.port = server.server_address[1]
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="remote-listener", daemon=True)
        self._thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def start(store, room, seating, shares=None):
    """Start the listener if state\\remote\\port.json names a port. -> the Listener, or None (off, or failed: said by name on the
    room's error board and stderr, and the room boots on without it). No other port and no other host is ever tried."""
    try:
        port = load_port()
        if port is None:
            store.set_error("remote_listener", None)
            return None
        listener = Listener(RemoteServer(port, store, room, seating, Devices(), shares))
    except (OSError, ValueError) as e:
        text = f"{type(e).__name__}: {e}"
        store.set_error("remote_listener", text)
        sys.stderr.write(f"remote listener NOT started: {text}\n")
        return None
    store.set_error("remote_listener", None)
    return listener
