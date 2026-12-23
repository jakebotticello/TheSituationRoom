"""P23-3 S1 (The_Steward.md 2.2, 2.6, 2.5, 6; plans p23_3_plan.md, _v2, _v3): the link between the steward room and the rooms it watches.

Two tokens per enrolled pair, one per direction, each a file read on every check (no cache, no restart), under the rules of
switchboard_creds.read_token: too short, missing or unreadable is "not issued", and a token is never returned, logged or put in an error.

    <room_home>\\state\\steward_link_out.token         the room presents it on an event to the steward room
    <steward_home>\\state\\steward_link\\<room>.in      the steward room's verifier of that room's events (its file name binds the room)
    <steward_home>\\state\\steward_link\\<room>.out     the steward room presents it on a call to that room
    <room_home>\\state\\steward_link_in.token          the room's verifier of calls from the steward room

Links is the one writer of those files and runs only in the switchboard (one process, one lock, the registry and every home): ensure
issues a registered room's pair inside the fleet pass and never overwrites a paired set; revoke needs nothing running, deletes the
verifiers first and claims "revoked" only when both are gone. The steward-room id is steward.ROOM_ID, imported when used.

Receipt (once / record_outcome): one id in both logs. The intent is written first, in the transaction that decides it is new; the outcome
is written after the work. A repeat of the same action returns the outcome, or PENDING when none was recorded (a crash between them, or a
concurrent repeat): never a second run. The same id with a different action is CHANGED. This is intent/outcome bookkeeping, not
exactly-once machinery: a route reconciles a PENDING itself.
"""
import hashlib
import json
import os
import pathlib
import re
import secrets
import threading
import time
import typing

from . import approval_overrule, attest, db, local_http, registry, roomconfig, service, switchboard_creds as creds
from .writes import RoomError

LINK_DIR = "steward_link"
ROOM_IN = ("state", "steward_link_in.token")
ROOM_OUT = ("state", "steward_link_out.token")
RECEIPT_SOURCE = "receipt:steward"          # the colon cannot match registry.ID, so it never collides with a room id used as an inbound source
RECEIPT_ID = re.compile(r"[0-9a-f]{32}")
CALL_TIMEOUT_S = 5
# The response-stage budget of the read endpoints only (orch#154): a brief folds the room's whole log, 3 s warm on a big one, so 5 s cut
# a busy room off. say and seat_missing_role keep CALL_TIMEOUT_S, and the identity probe keeps local_http.PEER_TIMEOUT_S.
# Deferred: speed up steward_export.asks_section (HOME that function, TRIGGER a measured brief over 10 s after this ships).
READ_ENDPOINTS = ("brief", "state", "read", "overrule_preview")
READ_TIMEOUT_S = 15
LIFECYCLE_TIMEOUT_S = {"start": 480, "restart": 60, "stop": 480, "status": 20, "hide": 20, "configure": 20,
                       "unregister": 120, "create": 120, "move_home": 600, "move_home_undo": 600,
                       "create_status": 20, "gh_account": 45, "accounts": 20, "creates": 20, "discard": 180, "resume": 120,
                       "mode": 30}   # a mode (P23-267) is one identity proof and one link call (BUDGETS["mode"] 15) in the call; a stop (P46-23) is the seat drain (up to 180 s), the task stop, the seat reap and the six-check proof: not a worst-case bound, past it the receipt stays pending; creates lists and reads at most the records folder (P46-22); resume re-runs the create's own steps in the call, as create does (the watcher's wait is off the call); create_status reads one record file; gh_account is one gh call (gh_remote's 30 s ceiling plus the hop); accounts is one broker read (CALL_TIMEOUT_S 5 plus the hop); a discard is the eligibility reads plus unregister (120); the switchboard answers a restart only after its helper launches (two PowerShell calls); a start waits for the bind (room_tasks.START_TIMEOUT_S 420 + 60); a move_home is stop + proof + migrate + that start (~520 s healthy-slow, not a worst-case bound: an extreme path may answer unknown); a registry write is one file; unregister reads the task first; a create may scaffold a project and ensures a task
ROOM_PATH = "/api/steward/room"
COMPLETIONS = ("ok", "pending", "failed", "superseded", "unknown")      # a restart's completion verdict (switchboard_steward.completion)
SWITCHBOARD_PATHS = (ROOM_PATH,)      # the only switchboard routes a room presents its own credential to
REFUSED = "a steward link credential is required"        # the one body for every auth failure
NEW, SAME_DONE, PENDING, CHANGED = "new", "same_done", "pending", "changed"
OUTCOMES = ("ok", "partial", "refused")      # what record_outcome stores and a replay returns
DETAIL_MAX = 200                             # record_outcome keeps str(detail)[:DETAIL_MAX]; `detail` builds one that fits whole
ENDPOINTS = {"brief": ("GET", "/api/steward/brief"), "state": ("GET", "/api/steward/state"), "read": ("POST", "/api/steward/read"),
             "say": ("POST", "/api/steward/say"), "seat_missing_role": ("POST", "/api/steward/seat_missing_role"),
             "stop_oc": ("POST", "/api/steward/stop_oc"), "seat_op": ("POST", "/api/steward/seat_op"),
             "overrule_preview": ("POST", "/api/steward/overrule_preview"), "overrule": ("POST", "/api/steward/overrule"),
             "push": ("POST", "/api/steward/push"), "remote": ("POST", "/api/steward/remote"), "git": ("POST", "/api/steward/git"),
             "guest": ("POST", "/api/steward/guest")}
# S6b: a push builds a bundle (up to a minute) and waits on the broker's durable acknowledgment (10 s); a remote head read waits on one git ls-remote.
# S7b: a git op runs under steward_gitops.TIMEOUT_S (120 s) after a repo read, so its budget outlasts both
BUDGETS = {"push": 90, "remote": 30, "git": 150, "seat_op": 120,      # seat_op (P37-21): a start or recover spawns synchronously; a timeout may have acted, never replayed
           "push_decide": 30,                                           # G137 P3: one approval_decide through the room's push client (a response-stage budget, not a deadline)
           "mode": 15}                                                  # P23-267: one Mode.set, a file write under the room's own lock
# G137 P3: the owner's Approve/Deny on a room's push request. NOT in ENDPOINTS: only decide() reaches it (through call's private `_route`), so no
# MCP tool, Stew endpoint name or generic caller can name it. The target serves it behind the same link bearer as every /api/steward route.
DECIDE_PATH = "/api/steward/push_decide"
DECIDE_ACTIONS = ("approve", "deny")
# P23-267: the Steward's room_lifecycle op=mode. Like DECIDE_PATH it is NOT in ENDPOINTS: only set_mode() reaches it, so no generic caller names it.
MODE_PATH = "/api/steward/mode"
RECOVER_PATH = "/api/steward/recover_seat"
PROVE_CALL, PROVE_EVENT = "/api/steward/prove_call", "/api/steward/prove_event"      # attest.py's challenge routes, one per direction
CHAIR = roomconfig.CHAIR_ID             # the room's one chair grammar
ROOM_REF = re.compile(r"room:[0-9]{1,19}")
REQUEST_REF = re.compile(rf"rq-{roomconfig.CHAIR}-g[0-9]+-[0-9a-f]{{8}}")
FREE_TEXT = ("summary", "reason", "owner", "repo")      # the only event fields that carry prose; every other field is a checked identifier
ROLES = ("OC", "DESK", "VAL")
CLASSES = ("git", "seating", "conflict", "broker")
FIELD_BYTES = 2048
EVENT_KEYS = {"event_id", "kind", "room", "ts", "fields"}
ACCEPTED, UNKNOWN, DENIED, NOT_LINKED = "accepted", "unknown", "refused", "not-linked"     # a SendResult.state
REPLY_CAP = 4096


class StewardLinkError(RuntimeError):
    """A call that did not go, or went with no answer. `kind` is one of: unknown-endpoint, not-enrolled, no-room, wrong-room, unreachable,
    refused (nothing was sent), timeout (no answer inside the named stage's budget: a switchboard forward that may still be running, or a
    call's identity probe or response) or unknown (steward_recover's request was sent and no answer came, so it may have acted)."""

    def __init__(self, kind, message, maybe_sent=False):
        super().__init__(message)
        self.kind = kind
        self.maybe_sent = maybe_sent      # True only where the request had begun to leave: the far side may have acted (P23-267)


def _steward():
    from . import steward                  # engi6's P23-2 identity module; imported when used so this one loads without it
    return steward


def _same_home(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _tokens(paths):
    """{role: the file's token, or None when it is missing, short or unreadable}: the one read of the four files."""
    return {key: creds.read_token(path) for key, path in paths.items()}


def _paired(tokens):
    """Whole means all four present and each direction's two copies equal (events: steward_in = room_out; calls: room_in = steward_out)."""
    return (all(token is not None for token in tokens.values()) and creds._same(tokens["steward_in"], tokens["room_out"])
            and creds._same(tokens["room_in"], tokens["steward_out"]))


# ---- the writer (switchboard only) -----------------------------------------------------------------------------------
class Links:
    def __init__(self, store=None):
        self.store = store or creds.Store()

    def _pair(self, room_id, steward_id, gone_home=None):
        """-> (room home, steward home, the four paths). Registry read fresh; both registered, distinct, with distinct homes the store
        resolved itself. Any failure is a named CredentialError. `gone_home` (revoke only, for a room that left the registry before its link
        was proved gone): the room must NOT be registered, and its home is that absolute path, not a registry lookup; every other check holds."""
        if not (isinstance(room_id, str) and registry.ID.fullmatch(room_id)):
            raise creds.CredentialError("the room id is not a registered room id")
        if room_id == steward_id:
            raise creds.CredentialError("the steward room does not link to itself")
        try:
            registered = self.store.known()             # the registered rooms and the builtin Steward
        except Exception:
            raise creds.CredentialError("the room registry will not read; nothing was changed") from None
        if gone_home is not None:
            if room_id in registered:
                raise creds.CredentialError(f"room {room_id} is registered; revoke it without a home")
            if not (isinstance(gone_home, str) and os.path.isabs(gone_home)):
                raise creds.CredentialError(f"room {room_id}: the gone room's home is not an absolute path")
        for name in (steward_id,) if gone_home is not None else (room_id, steward_id):
            if name not in registered:
                raise creds.CredentialError(f"room {name} is not registered")
        room_home = pathlib.Path(gone_home) if gone_home is not None else self.store._home(room_id)
        steward_home = self.store._home(steward_id)
        if _same_home(room_home, steward_home):
            raise creds.CredentialError(f"rooms {room_id} and {steward_id} share a home")
        folder = steward_home / "state" / LINK_DIR
        return room_home, steward_home, {"steward_in": folder / f"{room_id}.in", "steward_out": folder / f"{room_id}.out",
                                         "room_in": room_home.joinpath(*ROOM_IN), "room_out": room_home.joinpath(*ROOM_OUT)}

    def state(self, room_id, steward_id=None):
        """-> {"room", "linked", "verifiers": {"steward", "room"}, "presenters": {"steward", "room"}}, each a bool: read back from the files, never a token.
        `linked` is `paired`'s read: all four tokens present AND each direction's two copies equal."""
        steward_id = steward_id or _steward().ROOM_ID
        _, _, paths = self._pair(room_id, steward_id)
        tokens = _tokens(paths)
        held = {key: token is not None for key, token in tokens.items()}
        return {"room": room_id, "linked": _paired(tokens),
                "verifiers": {"steward": held["steward_in"], "room": held["room_in"]},
                "presenters": {"steward": held["steward_out"], "room": held["room_out"]}}

    def paired(self, room_id, steward_id=None):
        """Whether the room's link is whole: the one read-back `state`, `ensure` and the Steward's `rooms` all use."""
        return self.state(room_id, steward_id)["linked"]

    def _write_pair(self, room_id, paths):
        """Write the four files, each by exclusive create. Takes no lock and checks no gate: the caller holds _FLEET and has judged the fleet.
        A failure removes what this call made and raises a named CredentialError."""
        events, calls = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        made = []
        try:
            for key, token in (("steward_in", events), ("room_in", calls), ("room_out", events), ("steward_out", calls)):
                self.store._write_new(paths[key], token)       # exclusive create: a file that appeared meanwhile is never overwritten
                made.append(key)
        except BaseException as exc:
            stuck = []
            for key in made:                                    # every file this call made is tried; one that will not go is named by role
                try:
                    paths[key].unlink(missing_ok=True)
                except OSError:
                    stuck.append(key)
            tail = f"; these could not be removed: {stuck} (revoke it to clear)" if stuck else "; nothing was changed"
            if isinstance(exc, FileExistsError):
                raise creds.CredentialError(f"room {room_id}: a steward link file appeared meanwhile{tail}") from None
            if isinstance(exc, OSError):
                raise creds.CredentialError(f"room {room_id}: the link was not written ({type(exc).__name__}){tail}") from None
            raise

    @staticmethod
    def _clear(paths):
        """Delete the four files, verifiers first, each tried. -> the roles that would not go. No lock: the caller holds _FLEET."""
        left = []
        for key in ("steward_in", "room_in", "room_out", "steward_out"):
            try:
                paths[key].unlink(missing_ok=True)
            except OSError:
                left.append(key)
        return left

    def ensure(self, room_id, steward_id=None):
        """P23-120: one registered room's link, made whole inside ensure_fleet's pass (the caller holds _FLEET and has judged the fleet; this
        takes no lock and calls no public enroll or revoke). -> one phrase: "present" (all four tokens, paired: nothing touched), "issued"
        (no file existed: a fresh pair), "repaired" (some file existed but the set was not paired: cleared, then a fresh pair; a link
        holds no history, so rotating a broken one is safe) or "skipped: <why>" (named, retried at the next pass; a partial clear is left as it is)."""
        steward_id = steward_id or _steward().ROOM_ID
        try:
            _, _, paths = self._pair(room_id, steward_id)
            if _paired(_tokens(paths)):
                return "present"
            fresh = not any(path.exists() for path in paths.values())
            if not fresh:
                left = self._clear(paths)
                if left:
                    return f"skipped: its old link would not clear ({', '.join(left)})"
            self._write_pair(room_id, paths)
        except creds.CredentialError as exc:
            return f"skipped: {exc}"
        return "issued" if fresh else "repaired"

    def revoke(self, room_id, steward_id=None, gone_home=None):
        """Delete the pair, verifiers first. Needs nothing running. -> {"room", "state": "revoked"|"partly revoked", "left": [roles]}: a
        file that will not go is named by role. Idempotent: no files is "revoked". Used by unregister. NOT an off switch: the next
        fleet pass (`ensure`) issues a still-registered room's link again. `gone_home` is _pair's: Discard's confirmation of a room that was
        unregistered before it ran."""
        steward_id = steward_id or _steward().ROOM_ID
        with creds._FLEET:
            _, _, paths = self._pair(room_id, steward_id, gone_home)
            left = self._clear(paths)
        verifiers_gone = not ({"steward_in", "room_in"} & set(left))
        return {"room": room_id, "state": "revoked" if verifiers_gone and not left else "partly revoked", "left": left}


# ---- the receivers' checks -------------------------------------------------------------------------------------------
def check_in(given, room_home):
    """Whether `given` is the token this room's verifier holds for calls from the steward room. Read on every check; no file, a short
    one or a non-string `given` is False."""
    issued = creds.read_token(pathlib.Path(room_home).joinpath(*ROOM_IN))
    return isinstance(given, str) and issued is not None and creds._same(given, issued)


def require(handler):
    """The gate of every /api/steward/* route a room serves except /event: -> this room's id, or RoomError 403 with the one
    fixed body for a missing, wrong, revoked or unenrolled credential. Call it before reading the body or any state."""
    from . import config
    auth = handler.headers.get("Authorization") or ""
    if not check_in(auth[7:] if auth.startswith("Bearer ") else "", config.ROOM_HOME):
        raise RoomError(403, REFUSED)
    return config.PROJECT


def verify_event(given, state_dir):
    """On the steward room: -> the room id whose `.in` verifier matches `given`, else None. Every file is compared (the time taken
    names no match); two matches, a name that is not a registered room id, or the steward room's own name is None."""
    folder = pathlib.Path(state_dir) / LINK_DIR
    try:
        files = sorted(folder.glob("*.in"))
    except OSError:
        return None
    if not isinstance(given, str):
        return None
    matches = []
    for path in files:
        issued = creds.read_token(path)
        if issued is not None and creds._same(given, issued):
            matches.append(path.name[:-3])
    if len(matches) != 1 or not registry.ID.fullmatch(matches[0]):
        return None
    try:
        registered = set(registry.load())
    except Exception:
        return None
    return matches[0] if matches[0] in registered and matches[0] != _steward().ROOM_ID else None


def rooms(state_dir, links=None):
    """The room ids this steward room holds a presenting token for, still in the registry. With `links` (a Links), only those whose link is
    whole by `paired`, the same read-back ensure uses; a pair that will not read is left out."""
    try:
        names = [p.name[:-4] for p in sorted((pathlib.Path(state_dir) / LINK_DIR).glob("*.out")) if creds.read_token(p) is not None]
        registered = set(registry.load())
    except Exception:
        return []
    return [name for name in names if name in registered and (links is None or _whole(links, name))]


def _whole(links, room_id):
    try:
        return links.paired(room_id)
    except creds.CredentialError:          # one room's unresolvable home leaves only that room out
        return False


def room_rows(state_dir, links):
    """Every registered room as the Steward's `rooms` tool serves it: the switchboard's public health row (the shape /api/rooms serves with
    no credential) plus `state`, `linked` and the stopped proof. state is up | stopped (all six live checks hold) | not-listening
    (the port refused, but stopped is not proved) | unknown (no answer in time) | error (the port answered as something else).
    `stopped_why` carries the proof or its failure; stopped never asserts operator intent. `linked` is all four tokens present and paired (`links.paired`, the
    readback ensure uses); a room whose pair is broken is still listed, with linked false. An unreadable registry or link folder is a
    StewardLinkError, never an empty list or an all-unlinked one: `rooms()` swallows both, so it is not used here."""
    from . import switchboard                  # imported when used: switchboard imports the steward modules
    try:
        rows = switchboard.prove_stopped(switchboard.rooms())
        presenting = {p.name[:-4] for p in (pathlib.Path(state_dir) / LINK_DIR).glob("*.out") if creds.read_token(p) is not None}
        registered = set(registry.load())
    except (registry.RegistryError, OSError) as exc:
        raise StewardLinkError("registry", f"the room registry or link folder will not read: {exc}") from None
    linked = {name for name in presenting if name in registered and _whole(links, name)}
    return [{"id": row["id"], "port": row["port"], "state": "up" if row["up"] else "stopped" if row.get("stopped") is True
             else "unknown" if row.get("unanswered")
             else "error" if row["error"] else "not-listening", "boot_id": row["boot_id"], "code_ref": row["code_ref"],
             "secret_fence": row["secret_fence"], "error": row["error"], "linked": row["id"] in linked,
             "stopped": row.get("stopped") is True, "stopped_why": row.get("stopped_why")} for row in rows]


# ---- the steward's call client ---------------------------------------------------------------------------------------
CLOCK = time.monotonic
_in_flight = 0
_flight_lock = threading.Lock()


def call(room_id, endpoint, body=None, receipt_id=None, state_dir=None, stamps=None, *, _route=None):
    """-> (status, parsed json, receipt_id). `endpoint` is one of ENDPOINTS (never a path); the token stays in here. The bearer leaves
    only after the registered port answers as `room_id`. A receipt id is minted when none is given and sent as X-Steward-Receipt.
    `stamps`, when given, is filled with this call's phases (orch#170), milliseconds from the call's start, so a slow brief says where it
    waited: `concurrent` (calls in flight here, this one included), `identity_ms` (probe answered), `opener_start_ms` and `opener_end_ms`
    (the request opened: response headers in, or the opener's failure), `body_ms` (reply read), `end_ms` (the call left, raised or not)
    and, on a failure, `error_stage`: preflight (the registry lookup), identity, opener or body (absent on success). A stage that never ran has no key.
    `_route` is decide()'s alone: a (method, path) this module holds outside ENDPOINTS; every other caller names an endpoint."""
    global _in_flight
    stamps = {} if stamps is None else stamps
    began = CLOCK()
    with _flight_lock:
        _in_flight += 1
        stamps["concurrent"] = _in_flight
    try:
        return _call(room_id, endpoint, body, receipt_id, state_dir, stamps, began, _route)
    finally:
        with _flight_lock:
            _in_flight -= 1
        stamps["end_ms"] = round((CLOCK() - began) * 1000)


def _call(room_id, endpoint, body, receipt_id, state_dir, stamps, began, route=None):
    from . import config
    if route is None and endpoint not in ENDPOINTS:
        raise StewardLinkError("unknown-endpoint", f"{endpoint!r} is not a steward endpoint")
    method, path = route or ENDPOINTS[endpoint]
    if body is not None and not isinstance(body, dict):
        raise StewardLinkError("refused", f"the body for {endpoint} must be an object")
    if method == "GET" and body:
        raise StewardLinkError("refused", f"{endpoint} takes no parameters yet; it does not handle {sorted(map(str, body))}")
    receipt_id = receipt_id or secrets.token_hex(16)
    if not RECEIPT_ID.fullmatch(receipt_id):
        raise StewardLinkError("refused", "the receipt id is 32 lowercase hex")
    if not (isinstance(room_id, str) and registry.ID.fullmatch(room_id)):
        raise StewardLinkError("no-room", "the room id is not a room id")
    token = creds.read_token(pathlib.Path(state_dir or config.STATE) / LINK_DIR / f"{room_id}.out")
    if token is None:
        raise StewardLinkError("not-enrolled", f"room {room_id} is not enrolled")
    stamps["error_stage"] = "preflight"      # cleared once the call returns; whatever raises first leaves its stage
    try:
        port = registry.get(room_id)["port"]
    except (KeyError, registry.RegistryError):
        raise StewardLinkError("no-room", f"room {room_id} is not registered") from None
    stamps["error_stage"] = "identity"       # the proof itself (R21: the port proves the pair's secret before the bearer is written)
    data = None if method == "GET" or body is None else json.dumps(body).encode("utf-8")
    budget = BUDGETS.get(endpoint) or (READ_TIMEOUT_S if endpoint in READ_ENDPOINTS else CALL_TIMEOUT_S)
    stages = {"identity": ("identity_ms", None), "opener_start": ("opener_start_ms", "opener"), "opener_end": ("opener_end_ms", None),
              "headers": (None, "body"), "body": ("body_ms", None)}

    def mark(stage):
        stamp, error_stage = stages[stage]
        if stamp:
            stamps[stamp] = _since(began)
        if error_stage:
            stamps["error_stage"] = error_stage
    try:
        status, raw = attest.request(
            port, token=token, direction=attest.STEWARD_CALL, sender=_steward().ROOM_ID, recipient=room_id, prove_path=PROVE_CALL,
            method=method, path=path, body=data, timeout=budget, mark=mark,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "X-Steward-Receipt": receipt_id})
    except attest.ProofRefused:
        raise StewardLinkError("wrong-room", f"port {port} did not answer as room {room_id}") from None
    except attest.NotSent as exc:            # nothing left: no bearer was written
        if isinstance(getattr(exc.cause, "reason", exc.cause), ConnectionRefusedError):
            raise StewardLinkError("unreachable", f"room {room_id} is not running") from None
        if _timed_out(exc.cause):
            raise StewardLinkError("timeout", f"room {room_id} gave no proof within {local_http.PEER_TIMEOUT_S} s (probe); "
                                              "nothing was sent") from None
        raise StewardLinkError("unreachable", f"room {room_id} did not answer") from None
    except attest.MaybeSent as exc:          # the request had begun to leave: it may have acted
        if _timed_out(exc.cause):
            raise StewardLinkError("timeout", f"room {room_id} gave no answer within {budget} s ({endpoint} response); " + (
                "a read, nothing was changed" if endpoint in (*READ_ENDPOINTS, "remote") else
                "the request was sent and may have acted, never replayed automatically"), maybe_sent=True) from None
        raise StewardLinkError("unreachable", f"room {room_id} did not answer (the request had begun to leave)", maybe_sent=True) from None
    del stamps["error_stage"]
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    return status, parsed, receipt_id


def decide(room_id, request, action, receipt_id=None):
    """G137 P3: the owner's Approve or Deny on one room's push request, sent over that room's own link to its fixed DECIDE_PATH. -> (status,
    parsed json, receipt_id) as call. The room finds its own Desk ask for the request and decides through its own push client; the Steward
    holds no grant authority. A bad action or request id is refused here, before any token is read. A timeout may have acted: never replayed."""
    if action not in DECIDE_ACTIONS:
        raise StewardLinkError("refused", f"action is one of {list(DECIDE_ACTIONS)}")
    if not (isinstance(request, str) and RECEIPT_ID.fullmatch(request)):
        raise StewardLinkError("refused", "the request id is 32 lowercase hex")
    return call(room_id, "push_decide", {"request": request, "action": action}, receipt_id, _route=("POST", DECIDE_PATH))


def set_mode(room_id, mode, receipt_id):
    """P23-267: ask one linked room to set its OWN mode (live, away or dormant) over its link, to the fixed MODE_PATH. -> (status, parsed json,
    receipt_id) as call. The room writes through Mode.set, so its lock, `mode` event and SSE are the ones a local change has; the Steward writes
    nothing in that room's home. An unknown mode or receipt id is refused here, before any token is read. A timeout may have acted: never replayed."""
    from . import mode as room_mode
    try:
        room_mode.check(mode)
    except ValueError as exc:
        raise StewardLinkError("refused", str(exc)) from None
    if not (isinstance(receipt_id, str) and RECEIPT_ID.fullmatch(receipt_id)):
        raise StewardLinkError("refused", "the receipt id is 32 lowercase hex")
    return call(room_id, "mode", {"mode": mode}, receipt_id, _route=("POST", MODE_PATH))


def _since(began):
    return round((CLOCK() - began) * 1000)


def _timed_out(exc):
    """Whether a transport failure is a timeout, raw or wrapped by urllib as a URLError's reason (forward's test). A reset, a refusal or an
    unreadable reply is not one, and a timeout never says the room is down."""
    return isinstance(getattr(exc, "reason", exc), TimeoutError)


# ---- the room's call to the steward room -----------------------------------------------------------------------------
def recover_steward_seat(receipt_id=None):
    """orch#138: a linked room asks the steward room to recover the steward OC seat. -> (status, parsed json, receipt_id). The fixed path and
    an empty body; this room's own outbound token (the steward learns the caller from it) leaves only after the registered steward port answers
    as the steward room, and is never returned or put in an error. Raises StewardLinkError (not-enrolled, no-room, wrong-room, unreachable,
    refused for the steward room itself or a bad receipt id; all of those before the request leaves) or kind "unknown" when the request was
    sent and no answer came: the recovery may have acted, and the same receipt_id reads its outcome."""
    from . import config
    steward = _steward()
    receipt_id = receipt_id or secrets.token_hex(16)
    if not RECEIPT_ID.fullmatch(receipt_id):
        raise StewardLinkError("refused", "the receipt id is 32 lowercase hex")
    if steward.is_steward_room():
        raise StewardLinkError("refused", "this is the steward room")
    token = creds.read_token(config.ROOM_HOME.joinpath(*ROOM_OUT))
    if token is None:
        raise StewardLinkError("not-enrolled", "this room has no steward link")
    try:
        port = service.lookup(steward.ROOM_ID)["port"]
    except (KeyError, registry.RegistryError):
        raise StewardLinkError("no-room", "the steward room will not resolve") from None
    try:
        status, raw = attest.request(
            port, token=token, direction=attest.STEWARD_EVENT, sender=config.PROJECT, recipient=steward.ROOM_ID, prove_path=PROVE_EVENT,
            extra={"caller": config.PROJECT}, method="POST", path=RECOVER_PATH, body=b"{}", timeout=CALL_TIMEOUT_S,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "X-Steward-Receipt": receipt_id})
    except attest.ProofRefused:
        raise StewardLinkError("wrong-room", f"port {port} did not answer as the steward room") from None
    except attest.NotSent as exc:            # nothing left: no bearer was written
        if isinstance(getattr(exc.cause, "reason", exc.cause), ConnectionRefusedError):
            raise StewardLinkError("unreachable", "the steward room is not running") from None
        raise StewardLinkError("unreachable", "the steward room did not answer") from None
    except attest.MaybeSent:                 # the request had begun to leave: the recovery may have acted
        raise StewardLinkError("unknown", "the steward room gave no answer after the request was sent, so the recovery may have acted; "
                                          "retry the same receipt_id to read the outcome") from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    return status, parsed, receipt_id


# ---- the room's side of the switchboard call -------------------------------------------------------------------------
def forward(body, path, timeout=CALL_TIMEOUT_S):
    """A room hands a request to the switchboard with its OWN outbound token, so the switchboard learns the caller from the
    credential: the Steward's room-lifecycle call. `path` is required and one of SWITCHBOARD_PATHS, never a caller's
    URL; `timeout` is the caller's internal ceiling (LIFECYCLE_TIMEOUT_S), never a chair's input. -> (status, parsed json). Raises
    StewardLinkError when the room has no credential or the switchboard does not answer; kind "timeout" means it may still be working."""
    from . import config, switchboard_port
    if path not in SWITCHBOARD_PATHS:
        raise StewardLinkError("unknown-endpoint", f"{path!r} is not a switchboard steward path")
    token = creds.read_token(config.ROOM_HOME.joinpath(*creds.ROOM_COPY))
    if token is None:
        raise StewardLinkError("not-enrolled", "this room has no switchboard credential (the operator issues one)")
    try:
        status, raw = switchboard_port.request(
            token, config.PROJECT, method="POST", path=path, body=json.dumps(body).encode("utf-8"), timeout=timeout,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    except attest.ProofRefused:
        raise StewardLinkError("wrong-room", f"port {switchboard_port.PORT} did not answer as the switchboard; nothing was sent") from None
    except attest.NotSent:                   # the credential never left
        raise StewardLinkError("unreachable", "the switchboard did not answer; nothing was sent") from None
    except attest.MaybeSent as exc:          # the request had begun to leave: it may have acted
        if _timed_out(exc.cause):
            raise StewardLinkError("timeout", f"the switchboard gave no answer within {timeout} s; the operation may still be running, or may have been refused as in flight") from None
        raise StewardLinkError("unreachable", "the switchboard did not answer") from None
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    return status, parsed if isinstance(parsed, dict) else {"error": "the switchboard answered something unreadable"}


# ---- receipts --------------------------------------------------------------------------------------------------------
def action_sha(action, target, body):
    """The server-side digest of what a receipt id stands for: the canonical action name, target and semantic body. The caller never
    supplies it."""
    return hashlib.sha256(json.dumps([action, target, body], sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _event_meta(tx, event_id):
    rows = tx.query("SELECT meta_json FROM events WHERE rowid = ?", (int(event_id.split(":", 1)[1]),))
    try:
        meta = json.loads(rows[0][0]) if rows else {}
    except ValueError:
        meta = {}
    return meta if isinstance(meta, dict) else {}


def _recorded(meta):
    """{outcome, detail} projected from an outcome event's meta; the raw meta is never returned. A missing or malformed record reads as
    outcome "unknown" with a named detail: the work is still done-or-not-known and the caller must reconcile, never rerun."""
    outcome, detail = meta.get("outcome"), meta.get("detail")
    if outcome not in OUTCOMES or not isinstance(detail, str):
        return {"outcome": "unknown", "detail": "the stored outcome is missing or unreadable"}
    return {"outcome": outcome, "detail": detail}


def once(log, store, receipt_id, action, sha):
    """-> (state, result|None). Decided in ONE transaction against the persisted log, so a restart or a concurrent repeat sees the same
    answer. NEW: the intent is recorded and the caller may act, then calls record_outcome. SAME_DONE: {outcome, detail}, the first recorded
    outcome ("unknown" when the stored one cannot be read). PENDING: an intent with no outcome; the caller reconciles, never reruns
    blindly. CHANGED: this id was used for a different action. Only SAME_DONE carries a result."""
    if not (isinstance(receipt_id, str) and RECEIPT_ID.fullmatch(receipt_id)):
        raise RoomError(400, "the receipt id is 32 lowercase hex")
    if not (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
        raise RoomError(400, "the action digest is 64 lowercase hex")

    def work(tx):
        keys = (f"{receipt_id}:intent", f"{receipt_id}:outcome")
        held = {row[0]: row[1] for row in tx.query(
            "SELECT delivery_id, event_id FROM inbound WHERE source = ? AND delivery_id IN (?, ?)", (RECEIPT_SOURCE, *keys))}
        if keys[0] not in held:
            ev = tx.event(frm="room", to=["room"], kind="system", arc=_arc(), body=f"steward receipt {receipt_id[:8]}: {action} intent",
                          meta={"event": "steward_intent", "receipt_id": receipt_id, "action": action, "action_sha": sha})
            tx.run("INSERT INTO inbound(source, delivery_id, event_id) VALUES (?,?,?)", (RECEIPT_SOURCE, keys[0], ev["id"]))
            return NEW, None, ev
        if _event_meta(tx, held[keys[0]]).get("action_sha") != sha:
            return CHANGED, None, None
        if keys[1] not in held:
            return PENDING, None, None
        return SAME_DONE, _recorded(_event_meta(tx, held[keys[1]])), None
    state, outcome, ev = log.transact(work)
    if ev is not None:
        db.publish(log, store, ev)
    return state, outcome


def detail(**fields):
    """A receipt detail: compact JSON within DETAIL_MAX, the 200 characters record_outcome keeps. It keeps the longest prefix of `reason` (the one
    unbounded field) that fits, so the record is never truncated mid-JSON. Escapes make a character cost 1 to 6, so the prefix is found by bisection.
    The one encoder every receipted action (seat, push) calls."""
    def dump(reason=None):
        return json.dumps(fields if reason is None else {**fields, "reason": reason}, separators=(",", ":"))
    if len(dump()) <= DETAIL_MAX:
        return dump()
    lo, hi = 0, len(fields["reason"])
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if len(dump(fields["reason"][:mid])) <= DETAIL_MAX else (lo, mid - 1)
    return dump(fields["reason"][:lo])


def record_outcome(log, store, receipt_id, outcome, detail=""):
    """Record the work's result for an intent `once` admitted. The first outcome stands; a second is ignored. -> True when this call
    wrote it. A missing intent is refused. "partial" is a mutation that took effect with leftovers (a removed row whose credential did not
    revoke): the caller puts the leftover first in `detail`, because only its first 200 characters are kept, and a replay returns it."""
    if outcome not in OUTCOMES:
        raise RoomError(400, "outcome is ok, partial or refused")

    def work(tx):
        keys = (f"{receipt_id}:intent", f"{receipt_id}:outcome")
        held = {row[0] for row in tx.query(
            "SELECT delivery_id FROM inbound WHERE source = ? AND delivery_id IN (?, ?)", (RECEIPT_SOURCE, *keys))}
        if keys[0] not in held:
            raise RoomError(409, "no intent is recorded for this receipt id")
        if keys[1] in held:
            return None
        ev = tx.event(frm="room", to=["room"], kind="system", arc=_arc(), body=f"steward receipt {receipt_id[:8]}: {outcome}",
                      meta={"event": "steward_action", "receipt_id": receipt_id, "outcome": outcome, "detail": str(detail)[:DETAIL_MAX]})
        tx.run("INSERT INTO inbound(source, delivery_id, event_id) VALUES (?,?,?)", (RECEIPT_SOURCE, keys[1], ev["id"]))
        return ev
    ev = log.transact(work)
    if ev is not None:
        db.publish(log, store, ev)
    return ev is not None


def _arc():
    from . import config
    return config.ROOM_ARC


# ---- the event receiver ----------------------------------------------------------------------------------------------
def _text(value, cap):
    return isinstance(value, str) and value.strip() != "" and len(value) <= cap


def _int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


# kind -> {field: validator}; every key is required and no other key is taken
FIELD_MAPS = {
    "jake_ask": {"ask_ref": lambda v: isinstance(v, str) and ROOM_REF.fullmatch(v), "steward_class": lambda v: v in CLASSES,
                 "chair": lambda v: isinstance(v, str) and CHAIR.fullmatch(v), "summary": lambda v: _text(v, 400)},
    "push_refused": {"event_ref": lambda v: isinstance(v, str) and ROOM_REF.fullmatch(v),
                     "chair": lambda v: v is None or (isinstance(v, str) and CHAIR.fullmatch(v)),
                     "owner": lambda v: _text(v, 64), "repo": lambda v: _text(v, 100), "reason": lambda v: _text(v, 300)},
    "role_unseated": {"role": lambda v: v in ROLES, "since": _int, "grace_s": _int},
    "silence": {"quiet_min": _int, "unclaimed_items": _int, "claimed_items": _int},
    "handoff": {"chair": lambda v: isinstance(v, str) and CHAIR.fullmatch(v), "request_ref": lambda v: isinstance(v, str) and REQUEST_REF.fullmatch(v)},
    "handoff_status": {"chair": lambda v: isinstance(v, str) and CHAIR.fullmatch(v),
                       "request_ref": lambda v: isinstance(v, str) and REQUEST_REF.fullmatch(v),
                       "status": lambda v: v in ("failed", "recovered", "reconciled", "superseded"),
                       "evidence_ref": lambda v: isinstance(v, str) and ROOM_REF.fullmatch(v)},
}
NO_WAKE = ("handoff",)          # recorded as a system event: bridge.unread skips it, so it refreshes a brief and wakes nothing


def _validate(source, body):
    if not isinstance(body, dict) or set(body) != EVENT_KEYS:
        raise RoomError(400, f"a steward event takes exactly {sorted(EVENT_KEYS)}")
    if not (isinstance(body["event_id"], str) and RECEIPT_ID.fullmatch(body["event_id"])):
        raise RoomError(400, "event_id must be 32 lowercase hex")
    kind = body["kind"]
    if kind not in FIELD_MAPS:
        raise RoomError(400, f"kind must be one of {sorted(FIELD_MAPS)}")
    if body["room"] != source:
        raise RoomError(403, "an event may only name the room its credential belongs to")
    if not _int(body["ts"]):
        raise RoomError(400, "ts must be a non-negative integer")
    fields = body["fields"]
    if not isinstance(fields, dict) or len(json.dumps(fields).encode("utf-8")) > FIELD_BYTES:
        raise RoomError(400, f"fields must be an object of at most {FIELD_BYTES} bytes")
    wanted = FIELD_MAPS[kind]
    if set(fields) != set(wanted):
        extra, missing = sorted(set(fields) - set(wanted)), sorted(set(wanted) - set(fields))
        raise RoomError(400, f"{kind} takes exactly {sorted(wanted)}" + (f"; it does not handle {extra}" if extra else "")
                        + (f"; missing {missing}" if missing else ""))
    for name, ok in wanted.items():
        if not ok(fields[name]):
            raise RoomError(400, f"{kind}.{name} is not valid")
    return kind, fields


def take_event(log, store, source, body):
    """Record one verified room's event (`source` came from verify_event) as a native say to the steward room's current OC holder, or a
    system event for a refresh-only kind. -> {"event_id", "stored": True, "duplicate": bool}. A replay records nothing. Holder missing or
    ambiguous is a named 409 with nothing recorded, so the sender keeps it as UNKNOWN."""
    from . import config
    kind, fields = _validate(source, body)
    fields = {k: approval_overrule.redacted(v) if k in FREE_TEXT else v for k, v in fields.items()}      # the backstop on prose before it is logged; a validated identifier is never rewritten
    try:
        tag = registry.tag_of(registry.load()[source])
    except KeyError:
        raise RoomError(404, f"room {source} is not registered here") from None
    except registry.RegistryError:
        raise RoomError(503, "the room registry will not read") from None
    meta = {"event": "steward_event", "via": "steward_link", "source_room": source, "kind": kind, "fields": fields,
            "event_id": body["event_id"]}
    if kind in NO_WAKE:
        ev = db.take_inbound(log, store, source, body["event_id"], frm=f"room@{tag}", to=["room"], kind="system", arc=config.ROOM_ARC,
                             body=f"{source} {kind}", meta=meta)
    else:
        holders = sorted(roomconfig.current().holders("OC", config.ROOM_ARC))
        if len(holders) != 1:
            raise RoomError(409, "the steward room has " + ("no OC holder" if not holders else "more than one OC holder")
                            + "; the event stays queued at its sender")
        ev = db.take_inbound(log, store, source, body["event_id"], frm=f"room@{tag}", to=holders, kind="say", arc=config.ROOM_ARC,
                             body=f"{source} {kind}: " + json.dumps(fields, sort_keys=True), meta=meta)
    return {"event_id": body["event_id"], "stored": True, "duplicate": ev is None}


# ---- the event sender ------------------------------------------------------------------------------------------------
class SendResult(typing.NamedTuple):
    """state: accepted | unknown | refused | not-linked. `link` is the first 16 hex of sha256(token), None when this room holds no token:
    correlation only, never authority. `detail` is a short fixed or receiver-named reason: no token, raw response or exception text."""
    state: str
    event_id: str
    detail: str
    link: str | None


def _verdict(status, raw, event_id):
    """-> (state, detail) of the steward room's answer to one POST. Only an echo of this event_id with stored true is accepted (a bare
    200 is not); a 409 (no single OC holder, nothing recorded) and a 5xx are unknown, checked before the general 4xx."""
    if len(raw) > REPLY_CAP:
        return UNKNOWN, "the steward room's answer was too long to read"
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = None
    if status == 200:
        if isinstance(parsed, dict) and parsed.get("event_id") == event_id and parsed.get("stored") is True:
            return ACCEPTED, "duplicate" if parsed.get("duplicate") is True else "stored"
        return UNKNOWN, "the steward room answered 200 without echoing this event"
    if status == 409:
        return UNKNOWN, "the steward room has no single OC holder; keep the event"
    if 400 <= status < 500:
        why = parsed.get("error") if isinstance(parsed, dict) else None
        return DENIED, approval_overrule.redacted(why)[:200] if isinstance(why, str) and why else f"the steward room refused it ({status})"
    return UNKNOWN, f"the steward room answered {status}"


def send_event(kind, fields, *, event_id=None, now=None):
    """One attempt to give the steward room one event; no queue, no file written. -> SendResult. The caller owns retry and episode
    identity: it keeps the first attempt's event_id and `ts` (pass `now`) so a retry is the byte-identical body the receiver dedups.
    A bad kind, field or event_id is a ValueError naming it, raised before any token is read; nothing is sent unless the registered
    steward port answers as the steward room."""
    from . import config
    if kind not in FIELD_MAPS:
        raise ValueError(f"kind must be one of {sorted(FIELD_MAPS)}")
    event_id = secrets.token_hex(16) if event_id is None else event_id
    ts = int(time.time()) if now is None else now
    if isinstance(fields, dict):
        fields = {k: approval_overrule.redacted(v) if k in FREE_TEXT and isinstance(v, str) else v for k, v in fields.items()}
    body = {"event_id": event_id, "kind": kind, "room": config.PROJECT, "ts": ts, "fields": fields}
    try:
        _validate(config.PROJECT, body)             # the receiver's own check, so this room never sends what it would 400
    except RoomError as exc:
        raise ValueError(str(exc)) from None
    steward = _steward()
    if steward.is_steward_room():
        return SendResult(NOT_LINKED, event_id, "this is the steward room", None)
    token = creds.read_token(config.ROOM_HOME.joinpath(*ROOM_OUT))
    if token is None:
        return SendResult(NOT_LINKED, event_id, "this room has no steward link", None)
    link = hashlib.sha256(token.encode("ascii")).hexdigest()[:16]
    try:
        port = service.lookup(steward.ROOM_ID)["port"]
    except (KeyError, registry.RegistryError):
        return SendResult(NOT_LINKED, event_id, "the steward room will not resolve", link)
    try:
        status, raw = attest.request(
            port, token=token, direction=attest.STEWARD_EVENT, sender=config.PROJECT, recipient=steward.ROOM_ID, prove_path=PROVE_EVENT,
            extra={"caller": config.PROJECT}, method="POST", path="/api/steward/event", body=json.dumps(body).encode("utf-8"),
            timeout=CALL_TIMEOUT_S, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    except attest.ProofRefused:
        return SendResult(NOT_LINKED, event_id, "nothing answers as the steward room", link)
    except attest.NotSent as exc:
        refused = isinstance(getattr(exc.cause, "reason", exc.cause), ConnectionRefusedError)
        return SendResult(NOT_LINKED, event_id, "nothing answers as the steward room" if refused else "the steward room did not answer", link)
    except attest.MaybeSent:
        return SendResult(UNKNOWN, event_id, "the steward room did not answer", link)
    state, detail = _verdict(status, raw, event_id)
    return SendResult(state, event_id, detail, link)
