"""The switchboard, step 1 (oc#302, P21-1): one machine-level process that lists the registered rooms and what each runs.

    GET /api/health -> {service, version, installed, boot_id, pid, started, flags}
    GET /api/rooms  -> {installed, rooms: [{id, port, up, boot_id, code_ref, secret_fence, error}]} (+ boot_failure {reason, since} on a
                       down row whose room left a last-failed-boot record, P49-39)

`installed` is room.install's selected version, {ref, error}: said once, apart from each room's own code_ref, so a room
running an older version than the one installed is visible. ref None with no error means nothing is installed. `flags` is this
boot's snapshot of the four fixed switchboard flags, {name: {on, source}}, for the Steward page's settings card: the values only,
never the file's path or text.

Those two reads need no token: the one diagnostic exception (REV room:403902). Every other route is registered on the router
(contract §0): `register(method, path, handler, *, auth)`, auth "none" | "machine" | "room" | "loopback" (POST /mcp only: the canon MCP,
open to a local process on the exact Host, refused to any request carrying an Origin header). A handler is
`(request, caller) -> (status, headers, body bytes)`; `caller` is None, Machine or Room(id) and comes only from a credential
check, never a header or field the caller names. "room" fails closed while nothing is issued: 401 naming the kind. "machine" takes no
credential (P21-60/62): a live frame-owned connection (room/peer.py), plus this page's exact Origin on a write.
The management writes are switchboard_rooms'. A request body is read only for an authenticated non-GET, at most MAX_BODY. The
unauthenticated diagnostics expose no profile path and no secret; the machine-admin `GET /api/projects` also returns each room's
canon foundation, which the owner edits. It runs no loop: a room is probed only when asked, once, with a short timeout. Nothing in any
room calls it, so a room never waits on it.

The Projects page (P21-2), the empty console (P21-67), the Steward page (orch#66) and GitHub accounts are fixed files, served by exact path after the Host check and outside the router (ASSETS): they
hold no token and no secret, and any other path is a 404 from the router, so a traversal names nothing. The page holds no token: it
loads in the cockpit frame, whose connection is the machine proof.

`up` means the port answered /api/identity AS the registered room id. A different room id, an unreadable answer or a hang
is up=false with the error named. `code_ref` is the room's launch-tree HEAD (launch metadata, not proof of loaded bytes);
a room that predates it reads "unknown".
"""
import concurrent.futures
import dataclasses
import json
import os
import pathlib
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import boot_failure, coderef, credential_watch, install, local_http, machine_config, parked, peer, registry, resolve, room_stop, room_tasks, service
from . import switchboard_creds, switchboard_port
from . import flags as flag_file

HOST = local_http.HOST
PORT = switchboard_port.PORT
PROBE_TIMEOUT_S = 1
STEWARD_PROBE_S = 5         # absence needs a refusal, which Windows gives only after about 2 s (2.05 s measured, 10-21-26)
SERVICE = "tsar-switchboard"
AUTH_KINDS = ("none", "machine", "room", "loopback")
PROVE_PATH = switchboard_port.PROVE_PATH                                  # a proof challenge, never a bearer (switchboard_prove.py)
CANON_PROVE_PATH = "/mcp/prove"                                           # a canon session's proof challenge, never a bearer (switchboard_canon.py)
CANON_PROVE_INIT_PATH = "/mcp/prove-init"                                 # a forwarder's first-contact challenge, keyed by the canon trust key
PROVE_PATHS = frozenset({PROVE_PATH, CANON_PROVE_PATH, CANON_PROVE_INIT_PATH})
DIAGNOSTIC = frozenset({("GET", "/api/health"), ("GET", "/api/rooms")} | {("POST", path) for path in PROVE_PATHS})   # the only routes allowed auth="none"
LOOPBACK = frozenset({("POST", "/mcp")})                                  # the only route allowed auth="loopback" (the canon MCP)
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")      # the verbs Handler binds; register refuses any other
FLAG_SOURCES = ("file", "env", "default")                # where flags.load says a value came from; health says "unknown" for anything else
MAX_BODY = 65536
ASSET_DIR = pathlib.Path(__file__).resolve().parent.parent / "web" / "switchboard"
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),          # the Projects page: exact GET paths, nothing else is served
          "/console": ("console.html", "text/html; charset=utf-8"),   # the empty console shown with no room running (P21-67)
          "/steward": ("steward.html", "text/html; charset=utf-8"),     # the Steward page: its agent's window and its settings (orch#66)
          "/steward.mjs": ("steward.mjs", "text/javascript; charset=utf-8"),
          "/github-accounts": ("github-accounts.html", "text/html; charset=utf-8"),
          "/github-accounts.mjs": ("github-accounts.mjs", "text/javascript; charset=utf-8"),
          "/appearance.mjs": ("appearance.mjs", "text/javascript; charset=utf-8"),
          "/queue.mjs": ("queue.mjs", "text/javascript; charset=utf-8"),     # the Telegram queue card's renderer (steward.mjs imports it)
          "/switchboard.mjs": ("switchboard.mjs", "text/javascript; charset=utf-8"),
          "/preview.mjs": ("preview.mjs", "text/javascript; charset=utf-8"),     # the preview setup card (switchboard.mjs imports it)
          "/switchboard.css": ("switchboard.css", "text/css; charset=utf-8")}


def asset_headers():
    """The page's headers. frame-ancestors lists EXACTLY the builtin Steward's origin and the registered rooms', read per request so
    a newly registered room frames the Projects page with no restart (P21-67 E); an unreadable registry leaves the Steward's alone,
    said on stderr."""
    steward = f"http://{HOST}:{service.PORT}"       # a product origin, never a registry row (P23-2 plan r3 §1.7)
    try:
        ancestors = " ".join([steward, *(f"http://{HOST}:{int(row['port'])}" for row in registry.listing().values())])
    except (registry.RegistryError, KeyError, TypeError, ValueError) as exc:
        sys.stderr.write(f"switchboard: frame-ancestors are the Steward's alone, the registry will not list rooms: "
                         f"{type(exc).__name__}: {exc}\n")
        ancestors = steward
    return {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                       f"base-uri 'none'; form-action 'none'; frame-ancestors {ancestors}"}


def _rooms_routes(register, flags):
    from . import switchboard_rooms         # imported here: switchboard_rooms imports this module
    switchboard_rooms.add_routes(register)


def _preview_routes(register, flags):
    from . import switchboard_preview       # imported here: switchboard_preview imports switchboard_rooms
    switchboard_preview.add_routes(register)


def _letters_routes(register, flags):
    from . import switchboard_letters       # imported here: switchboard_letters imports this module
    switchboard_letters.add_routes(register, flags)


def _telegram_on(flags=None):
    """The `telegram` flag (the poller thread and the send route); with no flags given, the SWITCHBOARD_TELEGRAM=1 override alone. Off,
    room.telegram (and its config import) is never loaded here."""
    return flags["telegram"] if flags is not None else os.environ.get("SWITCHBOARD_TELEGRAM") == "1"


def _telegram_routes(register, flags):
    if _telegram_on(flags):
        from . import switchboard_telegram      # imported here: switchboard_telegram imports telegram, which imports config
        switchboard_telegram.add_routes(register)


def load_flags():
    """This switchboard's flags (room/flags.py): switchboard_secret\\flags.json, absent = all off, a bad file raises FlagsError."""
    return flag_file.load(resolve.switchboard_secret_dir() / flag_file.FILE, flag_file.SWITCHBOARD_KEYS)


def _universal_routes(register, flags):
    """The `universal` flag: GET /api/universal and /api/universal/body (P21-5). Off, neither route exists and neither module is loaded."""
    if flags["universal"]:
        from . import switchboard_universal, universal_apply     # imported here: universal_apply imports config
        switchboard_universal.register_routes(register, universal_apply.default_root())


def _canon_routes(register, flags):
    """The `canon` flag: POST /mcp, the product's canon MCP (orch#53). Off, the route does not exist and neither module is loaded."""
    if flags["canon"]:
        from . import switchboard_canon
        switchboard_canon.add_routes(register)


def _prove_routes(register, flags):
    """POST /api/switchboard/prove (R21 slice 2): always registered; with no verifier for the named caller it answers the fixed 403."""
    from . import switchboard_prove         # imported here: switchboard_prove imports this module
    switchboard_prove.add_routes(register)


def _steward_link_routes(register, flags):
    """GET and POST /api/steward/settings (orch#66): the Steward's settings. Always registered; the machine credential fails closed."""
    from . import switchboard_steward       # imported here: switchboard_steward imports this module
    switchboard_steward.add_routes(register, flags)


def _accounts_routes(register, flags):
    from . import switchboard_accounts
    switchboard_accounts.add_routes(register)


# each entry: a callable taking `register` and the boot's one flags snapshot; the route owner adds entries (contract §0)
ROUTE_MODULES = (_rooms_routes, _preview_routes, _letters_routes, _telegram_routes, _universal_routes, _canon_routes, _prove_routes,
                 _steward_link_routes, _accounts_routes)


@dataclasses.dataclass(frozen=True)
class Machine:
    """The caller proved the machine-admin credential."""


@dataclasses.dataclass(frozen=True)
class Room:
    """The caller proved this room's credential."""
    room_id: str


@dataclasses.dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: dict          # first value of each key
    headers: object
    server: object
    body: bytes = b""        # read only for a non-GET, after the credential check, at most MAX_BODY
    client_port: object = None       # the caller's TCP source port; a guest join maps it to its process (room/peer.py), nothing else reads it


class Router:
    def __init__(self):
        self.routes = {}

    def register(self, method, path, handler, *, auth):
        if method not in METHODS:
            raise ValueError(f"{method} {path}: method must be one of {METHODS}")
        if auth not in AUTH_KINDS:
            raise ValueError(f"{method} {path}: auth must be one of {AUTH_KINDS}, got {auth!r}")
        if auth == "none" and (method, path) not in DIAGNOSTIC:
            raise ValueError(f"{method} {path}: auth 'none' is only for {sorted(DIAGNOSTIC)}")
        if auth == "loopback" and (method, path) not in LOOPBACK:
            raise ValueError(f"{method} {path}: auth 'loopback' is only for {sorted(LOOPBACK)}")
        if (method, path) in self.routes:
            raise ValueError(f"{method} {path} is already registered")
        self.routes[(method, path)] = (handler, auth)

    def lookup(self, method, path):
        """-> (handler, auth), or (None, the methods that path does have): an empty list means no such path."""
        return self.routes.get((method, path)) or (None, sorted(m for m, p in self.routes if p == path))


def _with_marker(row, entry):
    """A port that refuses, or gives no answer in time, may belong to a parked room: add a valid marker as `parked`, or name an unusable
    one in `park_marker_error`. A marker is intent, never proof: the row keeps its own `error` and `unanswered`."""
    marker, why = parked.read(entry)
    if marker is not None:
        row["parked"] = {"since": marker["parked_at"], "by": marker["by"]}
    elif why is not None:
        row["park_marker_error"] = why
    return row


def room_row(entry, timeout=PROBE_TIMEOUT_S, listening=None):
    """One registered room's live row. Never raises: whatever the probe dies of is the row's error. `listening` is the OS's set of
    listening ports (peer.listening_ports): a port outside it is down without a probe, the answer a refusal gives, minus the ~2 s
    Windows takes to refuse. None probes the port."""
    row = {"id": entry["id"], "port": entry["port"], "up": False, "boot_id": None, "code_ref": None, "secret_fence": False,
           "error": None}
    if listening is not None and entry["port"] not in listening:
        return _with_marker(row, entry)
    try:
        identity = local_http.identity(entry["port"], timeout)
    except (OSError, ValueError) as exc:
        if isinstance(getattr(exc, "reason", exc), TimeoutError):      # Windows can take over a second to refuse a closed port
            row["error"] = f"port {entry['port']} gave no answer within {timeout} s"
            row["unanswered"] = True                                # unknown, not proof of anything: only a launch may pass it
            return _with_marker(row, entry)                         # Windows refuses in about 2 s: a stopped room usually lands here
        row["error"] = f"port {entry['port']} answered without a readable room identity: {exc}"
        return row
    if identity is None:
        failed = boot_failure.read(entry.get("room_home"))          # P49-39: the last refused boot, a field of its own (never `error`)
        if failed:
            row["boot_failure"] = failed
        return _with_marker(row, entry)                             # nothing listens: down, not an error
    if identity.get("room_id") != entry["id"]:
        row["error"] = f"port {entry['port']} reports room_id {identity.get('room_id')!r}, expected {entry['id']!r}"
        return row
    row.update(up=True, boot_id=identity.get("boot_id"), code_ref=identity.get("code_ref") or coderef.UNKNOWN,
               secret_fence=identity.get("secret_fence") is True)
    return row


def rooms(skip_unlistened=False):
    """Every registered room's live row, probed together. `skip_unlistened` (the room lists, never the fleet gate) skips the probe of a
    port nothing listens on."""
    entries = list(registry.listing().values())
    if not entries:
        return []
    listening = peer.listening_ports() if skip_unlistened else None
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(entries)) as pool:
        return list(pool.map(lambda entry: room_row(entry, listening=listening), entries))


def steward_row(host=None):
    """The builtin Steward's probe row, or None when it is genuinely absent (plan r3 §1.4): no Steward runtime can be executing in
    this process (no host composed, or host.absent()) AND its port refuses /api/identity. Anything else, a runtime starting,
    up or stopping, or a port that answers, hangs or errors, is a row the fleet gate judges like a room's. `owned` says the
    answer carries this process's own up runtime's boot: the builtin's credentials need it, so a squatter on the port that
    reports steward and fenced still only blocks (orch 577936)."""
    row = room_row({"id": service.ID, "port": service.PORT}, STEWARD_PROBE_S)
    refused = not row["up"] and row["error"] is None
    if refused and (host is None or host.absent()):
        return None
    own = host.own_boot() if host is not None else None
    return {**row, "builtin": True, "owned": own is not None and row["up"] and row["boot_id"] == own}


def prove_stopped(rows, entries=None, proof=room_tasks.proof_many, prove=room_stop.proved_stopped):
    """Add `stopped: True` (with `stopped_why` carrying the evidence) or `stopped_why: <reason>` to each registered row that is down
    with no error or only a missing answer, the only rows a proof applies to. The rows `/api/rooms` serves are not touched. One
    process and listener read serves every candidate; a read that fails gives every candidate its reason, never a quiet pass."""
    candidates = [row for row in rows if not row["up"] and (not row["error"] or row.get("unanswered"))]
    if not candidates:
        return rows
    entries = registry.load() if entries is None else entries
    known = [row for row in candidates if row["id"] in entries]
    try:
        batch = proof([entries[row["id"]] for row in known]) if known else None
        failure = None
    except Exception as exc:                  # noqa: BLE001 - a failed read is NOT PROVED for every candidate, named
        batch, failure = None, f"the stopped-room read failed ({type(exc).__name__}: {exc})"

    def judge(row):
        if batch is None:
            return False, failure or "the room is not in the registry"
        return prove(entries[row["id"]], row, batch)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(known))) as pool:
        verdicts = dict(zip((row["id"] for row in known), pool.map(judge, known)))
    out = []
    for row in rows:
        if any(row is candidate for candidate in candidates):
            proved, why = verdicts.get(row["id"], (False, "the room is not in the registry"))
            row = {**row, **({"stopped": True, "stopped_why": why} if proved else {"stopped_why": why})}
        out.append(row)
    return out


def fleet_rows(host=None, prove=prove_stopped):
    """The fleet gate's rows: every registered room's, plus the builtin Steward's unless it is genuinely absent. Probed together,
    so the Steward's longer refusal wait overlaps the rooms'. A registered room that is down carries the stopped-room proof
    (`stopped`, `stopped_why`); `prove` is injectable so a test never starts PowerShell."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        steward = pool.submit(steward_row, host)
        return [*prove(rooms()), *filter(None, [steward.result()])]


def _json(status, body):
    return status, {"Content-Type": "application/json"}, json.dumps(body).encode()


def _well_formed(answer):
    """A handler's answer is (int status 100-599, {str: str} headers, bytes body); anything else is the handler's defect."""
    return (isinstance(answer, tuple) and len(answer) == 3 and type(answer[0]) is int and 100 <= answer[0] <= 599
            and isinstance(answer[1], dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in answer[1].items())
            and isinstance(answer[2], bytes))


def health_route(request, caller):
    return _json(200, request.server.health())


def rooms_route(request, caller):
    try:
        return _json(200, {"installed": install.current(), "rooms": rooms()})
    except registry.RegistryError as exc:
        return _json(500, {"error": f"registry: {exc}"})


def page_origin(server):
    """The one Origin a machine write may carry: the Projects page's own, `http://127.0.0.1:<port>`."""
    return f"http://{HOST}:{server.server_address[1]}"


def frame_gate(handler):
    """-> (ok, why): the request's TCP connection is owned by a WebView2 process of the cockpit frame, read live (room/peer.py)."""
    pid = peer.owner_pid(handler.client_address[1], handler.server.server_address[1])
    return (False, "no single process owns this connection") if pid is None else peer.frame_owned(pid)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    keep_alive = False      # set per request: the proof route's body is read whole and the sender sends its bearer on this very socket

    def log_message(self, *args):                                   # a probe page is not a log line
        pass

    def _send(self, status, headers, data):
        self.send_response(status)
        headers = {**headers, "Content-Length": str(len(data))}
        for name, value in headers.items():
            self.send_header(name, value)
        if self.command != "GET" and not self.keep_alive:
            self.send_header("Connection", "close")                 # a request body this server never read must not poison the next
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host") in (f"{HOST}:{port}", f"localhost:{port}")

    def _machine_caller(self):
        """P21-60/62: the owner's machine routes need no token. A write needs the Projects page's exact Origin AND a connection owned by
        the cockpit frame (room/peer.py); a read needs the frame-owned connection, and a same-origin GET may omit Origin, but one that
        is sent must still be exactly this page's. Fail closed, naming the missing proof."""
        origin = self.headers.get("Origin")
        if origin != page_origin(self.server) and (self.command != "GET" or origin is not None):
            return None, _json(401, {"error": f"a machine write needs Origin {page_origin(self.server)}"
                                              if origin is None else "machine request refused: the Origin is not this page's"})
        ok, why = self.server.machine_gate(self)
        return (Machine(), None) if ok else (None, _json(401, {"error": f"machine request refused: {why}"}))

    def _caller(self, kind):
        """-> (caller, None), or (None, the 401 answer). The caller comes only from a credential check, or for "machine" from the
        frame proof in _machine_caller."""
        if kind == "machine":
            return self._machine_caller()
        if kind == "loopback":              # a local process, never a browser page: any Origin header, empty or "null" too, is refused
            return None, (None if self.headers.get("Origin") is None else _json(403, {"error": "this route takes no Origin header"}))
        creds = self.server.credentials
        if not creds.issued():
            return None, _json(401, {"error": f"no {kind} credential is issued: this route is closed"})
        scheme, _, token = (self.headers.get("Authorization") or "").partition(" ")
        if scheme != "Bearer" or not token:
            return None, _json(401, {"error": f"a {kind} credential is required"})
        room_id = creds.room(token)
        return (Room(room_id), None) if room_id else (None, _json(401, {"error": "room credential refused"}))

    def _asset(self, path):
        """-> the answer for one of the page's fixed files, or None when `path` is not one of them."""
        asset = ASSETS.get(path) if self.command == "GET" else None
        if asset is None:
            return None
        try:
            data = (ASSET_DIR / asset[0]).read_bytes()
        except OSError as exc:
            return _json(404, {"error": f"the Projects page file {asset[0]} is not readable: {type(exc).__name__}"})
        return 200, {"Content-Type": asset[1], **asset_headers()}, data

    def _dispatch(self):
        self.keep_alive = False                                     # per request: one handler object serves a whole connection
        if not self._host_ok():
            return self._send(*_json(421, {"error": "Host must be this machine's loopback address"}))
        try:
            parts = urllib.parse.urlsplit(self.path)
        except ValueError:
            return self._send(*_json(400, {"error": "malformed request target"}))
        page = self._asset(parts.path)
        if page:
            return self._send(*page)
        handler, auth = self.server.router.lookup(self.command, parts.path)
        if handler is None:
            allowed = auth                                          # no handler: the second item is the methods that path has
            if self.command == "POST" and parts.path in PROVE_PATHS:
                self._read_body()                                   # argued, not proven: a close with the prove body unread may reset the client's socket.
                                                                    # Its refusal is ignored on purpose (the 404/405 follows either way); no wall deadline.
            if not allowed:
                return self._send(*_json(404, {"error": f"no such route: {parts.path}"}))
            status, headers, data = _json(405, {"error": f"{self.command} is not allowed on {parts.path}"})
            return self._send(status, {**headers, "Allow": ", ".join(allowed)}, data)
        caller = None
        if auth != "none":
            caller, refusal = self._caller(auth)
            if refusal:
                return self._send(*refusal)
        query = {key: values[0] for key, values in urllib.parse.parse_qs(parts.query).items()}
        body = b""
        if self.command != "GET":
            body, refusal = self._read_body()
            if refusal:
                return self._send(*refusal)
            self.keep_alive = self.command == "POST" and parts.path in PROVE_PATHS     # the body is consumed whole: the socket stays usable
        try:
            answer = handler(Request(self.command, parts.path, query, self.headers, self.server, body, self.client_address[1]), caller)
        except Exception as exc:                                    # one bad handler must not take the switchboard down
            traceback.print_exc(file=sys.stderr)
            answer = _json(500, {"error": f"{parts.path} failed: {type(exc).__name__}"})
        if not _well_formed(answer):                                # checked before the first byte is sent
            answer = _json(500, {"error": f"{parts.path} returned a malformed answer"})
        try:
            self._send(*answer)
        except OSError as exc:                                      # after the status line there is no second answer: log, drop
            sys.stderr.write(f"switchboard: send of {self.command} {parts.path} failed: {type(exc).__name__}\n")
            self.close_connection = True

    def _read_body(self):
        """-> (bytes, None), or (b"", the 400/413 answer). Called for a non-GET after its auth, and for a POST to a prove path with no
        handler (the answer is dropped there). A wait for an advertised body has no deadline of its own."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return b"", _json(400, {"error": "bad Content-Length"})
        if length > MAX_BODY:
            return b"", _json(413, {"error": f"a request body is at most {MAX_BODY} bytes"})
        return self.rfile.read(length), None

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _dispatch


class Switchboard(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port=PORT, credentials=None, flags=None, machine_gate=None):
        self.machine_gate = machine_gate or frame_gate      # tests pass their own; nothing at run time does
        self.flags = flags or load_flags()      # once per boot, before the socket is bound: the routes and main's threads share this snapshot
        super().__init__((HOST, port), Handler)
        self.boot_id = uuid.uuid4().hex[:12]
        self.started = time.time()
        self.version = coderef.launch_ref()
        self.credentials = credentials or switchboard_creds.Store()      # with nothing issued, every machine and room route is closed
        self.time_zone = machine_config.load().get(machine_config.ZONE_KEY, machine_config.DEFAULT_ZONE)    # P49-23: bound at boot like a room's config.TIME_ZONE; the Steward page formats its times in it
        self.router = Router()
        self.router.register("GET", "/api/health", health_route, auth="none")
        self.router.register("GET", "/api/rooms", rooms_route, auth="none")
        for add_routes in ROUTE_MODULES:
            add_routes(self.router.register, self.flags)

    def health(self):
        flags = {name: {"on": self.flags[name] is True,
                        "source": self.flags.sources[name] if self.flags.sources[name] in FLAG_SOURCES else "unknown"}
                 for name in flag_file.SWITCHBOARD_KEYS}
        out = {"service": SERVICE, "version": self.version, "installed": install.current(), "boot_id": self.boot_id,
               "pid": os.getpid(), "started": self.started, "flags": flags, "time_zone": self.time_zone}
        host = getattr(self, "host", None)      # set only by room.host's composition: a standalone switchboard has none
        if host is not None:
            out["components"] = {"switchboard": {"state": "up"}, "steward": host.component()}
        return out

    def fleet_rows(self):
        """fleet_rows() judged against this process's own Steward, when room.host composed one."""
        return fleet_rows(getattr(self, "host", None))

    def push_client(self):
        """The Steward push client of the host composed into this process, or None: a standalone switchboard has no host."""
        host = getattr(self, "host", None)
        return host.push_client() if host is not None else None


def issue_credentials(credentials, probe=fleet_rows, say=credential_watch._say, arm=credential_watch.arm_boot):
    """One fleet issuance at boot (P21-60): say its lines and return them. A pass with a BLOCKED line arms the finite boot watcher,
    because room.install restarts the Steward around its rooms' restarts; a pass that only skips inconsistent stored pairs arms
    nothing, since retrying would not repair them. Never raises: a registry that will not read or a probe that
    dies is one named line, the class only, so a bad moment cannot stop the Steward from serving."""
    try:
        lines = credentials.ensure_fleet(probe())
    except Exception as exc:
        lines = [f"{switchboard_creds.BLOCKED}: issuance failed ({type(exc).__name__})"]
    for line in lines:
        say(line)
    if any(line.startswith(switchboard_creds.BLOCKED) for line in lines):
        try:
            arm(credentials, probe)
        except Exception as exc:                  # the Steward serves without its watcher; the next boot or page Start/Restart retries
            say(f"credentials boot: watcher not armed ({type(exc).__name__})")
    return lines


def rearm_creates(say=credential_watch._say, server=None):
    """P46-1: one finite watch per Create Room flow still running or waiting, so a restart never leaves one silently stalled. The boot step
    of a recovered flow arms the finite boot watcher with `server`'s credentials and probe. Never raises."""
    try:
        from . import create_flow, create_steps   # imported here: create_steps imports registry and room_tasks
        if server is not None:
            from . import switchboard_rooms       # imported here: switchboard_rooms imports this module
            create_steps.set_boot_arm(switchboard_rooms.boot_arm(server.credentials, server.fleet_rows, say))
        create_flow.rearm_all(create_steps.flow_for, create_steps.STORE, say=say)
        if server is not None:
            from . import switchboard_preview     # imported here: switchboard_preview imports switchboard_rooms
            switchboard_preview.rearm(server)     # a recorded setup intent whose start never settled gets its poller back (never raises)
    except Exception as exc:
        say(f"creates: not re-armed ({type(exc).__name__})")


def start(halt):
    """The switchboard bound and its boot work done: the flags line, the fleet issuance and, by flag, the letters and Telegram
    threads, which run until `halt` is set. -> the server, not yet serving. A raise releases what was started first."""
    server = Switchboard()
    try:
        print(flag_file.describe("switchboard", server.flags), flush=True)
        # the bound method reads server.host at each call, so a watcher this pass arms becomes host-aware once room.host composes one
        issue_credentials(server.credentials, probe=server.fleet_rows)
        rearm_creates(server=server)
        from . import switchboard_rooms         # imported here: switchboard_rooms imports this module
        switchboard_rooms.seed_bundled(server, say=credential_watch._say)       # P49-27: the TSaR room on this clone, once, paused; never raises
        from . import push_step                 # imported here: push_step imports steward_link
        push_step.bind_accounts(server.push_client)      # the Create form's account read: this host's up Steward client, else None
        from . import switchboard_letters       # imported here: switchboard_letters imports this module
        if switchboard_letters.enabled(server.flags):
            from . import switchboard_delivery
            switchboard_delivery.start(halt)
        if _telegram_on(server.flags):
            from . import switchboard_telegram
            switchboard_telegram.start(halt)
    except BaseException:
        stop(server, halt)
        raise
    return server


def stop(server, halt):
    """Stop the switchboard's threads and close its listener. A running serve_forever is its caller's to end first."""
    halt.set()
    server.server_close()


def main():
    halt = threading.Event()
    server = start(halt)
    try:
        server.serve_forever()
    finally:
        stop(server, halt)


if __name__ == "__main__":
    from room import switchboard as named           # under -m this file is __main__; switchboard_rooms checks the named module's Machine
    named.main()
