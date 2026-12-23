"""P21-56: the room's side of the narrow elevated runner (the elevated side is installed separately by the machine owner and is not part of the v1 release).

    nonce = submit(verb, args)        create inbox\\<nonce>.json (create-only: the inbox can be written, never read or listed)
    ok, code = start()                run the scheduled task TSaRElevatedRunner (the only way a request is acted on)
    result = read(nonce)              outbox\\<nonce>.json checked against the allowlist, or None while it is not there
    count_left() -> int               the runner's `_pending.json`: requests it has not drained yet

The runner holds no key and the room holds no way to make it do anything but a VERBS row. Identity: any process of the room user's can
write the inbox, so a submission row names the submitting chair as the TOOL's caller only, never as proof of who wrote a file.
"""
import json
import os
import pathlib
import re
import secrets
import subprocess

ROOT = pathlib.Path(r"C:\ProgramData\TSaRRunner")
TASK = "TSaRElevatedRunner"
NONCE = re.compile(r"[0-9a-f]{32}")
MAX_RESULT = 16 * 1024
START_TIMEOUT_S = 15
ERROR_CODES = ("none", "bad_name", "bad_body", "bad_schema", "unknown_verb", "too_big", "reparse", "verb_failed",
              "verb_incomplete")
ERROR_CLASSES = ("none", "pywin", "os", "other")
BASE = {"nonce": str, "verb": str, "ok": bool, "ts": int, "error_code": str, "error_class": str, "winerror": int}
_SERVICE = {"name": str, "registered": bool, "state": int, "start_type": int, "pid": int, "started": int}
_PIPE = {"name": str, "state": str, "sddl": str, "sids": list}
_SERVICE_NAMES = ("TSaRPushBroker", "TSaRPushClient")              # pinned equal to the elevated runner's SERVICES
_STATE = (int, type(None))                                         # CurrentState, or None when a service is unregistered
_STATE_PAIR = {name: _STATE for name in _SERVICE_NAMES}


class _RoomId:
    """A room id argument: a str, lowercase, starting with a letter, at most 32 characters (the elevated runner has
    the same rule). Anything else is not one."""
    PATTERN = re.compile(r"[a-z][a-z0-9_]{0,31}")

    def __contains__(self, value):
        return type(value) is str and self.PATTERN.fullmatch(value) is not None

    def __repr__(self):
        return "<room id>"


class _Pattern:
    """An argument that must fully match one pattern (a str and nothing else); the elevated runner has the same class."""

    def __init__(self, label, pattern):
        self.label, self.pattern = label, re.compile(pattern)

    def __contains__(self, value):
        return type(value) is str and self.pattern.fullmatch(value) is not None

    def __repr__(self):
        return f"<{self.label}>"


# broker_account's arguments (policy.NAME and policy.DEST) and its result vocabulary, pinned equal to the elevated runner's.
ACCOUNT_ID = _Pattern("account id", r"[A-Za-z0-9_-]{1,64}")
ACCOUNT_OWNER = _Pattern("github owner", r"(?!\.{1,2}\Z)[A-Za-z0-9_.-]{1,100}")
ACCOUNT_STATES = ("created", "present", "refused")
ACCOUNT_REFUSALS = ("none", "id_taken", "owner_taken", "bad_row", "pin_missing", "key_missing", "pub_bad", "account_failed")
ACCOUNT_VERB = "broker_account"
PUB_LINE = re.compile(r"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43} tsar-broker:([A-Za-z0-9_-]{1,64})")


def _pub_ok(value):
    """Empty (a refusal) or exactly one ed25519 public line carrying a broker comment; the caller matches the comment to its account."""
    return type(value) is str and (value == "" or PUB_LINE.fullmatch(value) is not None)


def _one_of(*values):
    return lambda value: type(value) is str and value in values


def _hex_or_empty(length):
    pattern = re.compile(f"[0-9a-f]{{{length}}}")
    return lambda value: type(value) is str and (value == "" or pattern.fullmatch(value) is not None)


# push_audit's fixed vocabularies, pinned equal to the elevated runner's.
AUDIT_SCOPE = "diagnostic snapshot: not a hold, and not proof that no earlier outcome is unknown"
AUDIT_STATUSES = ("pending", "accepted", "up-to-date", "refused", "rejected", "unknown", "failed", "other")
AUDIT_REASONS = ("approval_pending", "denied", "prompt_failed", "too_many_asks", "grant_expired", "grant_revoked",
                 "grant_changed", "bound_elsewhere", "not_in_registry", "no_registry", "workspace_unavailable",
                 "owner_not_enrolled", "account_not_enrolled", "bad_request", "not_a_commit", "bad_bundle",
                 "non_fast_forward", "github_receipt", "github_rejected", "no_receipt", "transport_timeout", "git_timeout",
                 "attempt_timeout", "broker_restarted", "broker_internal", "queue_full", "none", "malformed", "other")
AUDIT_GRANT_STATES = ("live", "ended", "revoked", "other")
AUDIT_GRANT_REASONS = ("expired", "restart", "service_stop", "room_reset", "scope_changed", "account_removed",
                       "admin_revoke", "none", "other")
AUDIT_READBACKS = ("observed", "unavailable", "none", "other")
_ATTEMPT = {"id": _hex_or_empty(32), "oid": _hex_or_empty(40), "admitted": int, "dispatched": int, "completed": int,
            "status": _one_of(*AUDIT_STATUSES), "reason": _one_of(*AUDIT_REASONS), "before_oid": _hex_or_empty(40),
            "after_oid": _hex_or_empty(40), "readback": _one_of(*AUDIT_READBACKS)}
_GRANT = {"id": _hex_or_empty(32), "approved": int, "expires": int, "state": _one_of(*AUDIT_GRANT_STATES),
          "reason": _one_of(*AUDIT_GRANT_REASONS)}


def _errors_shape(value):
    """{service name: winerror int}, any subset of the two services, nothing else."""
    return (isinstance(value, dict) and set(value) <= set(_SERVICE_NAMES)
            and all(type(k) is str and type(v) is int for k, v in value.items()))


# broker_reset_room's refusal vocabulary, pinned equal to the elevated runner's.
RESET_REFUSALS = ("none", "not_in_registry", "room_live", "credential_file", "service_stopped", "stop_unclean", "reset_failed")
RESET_VERB = "broker_reset_room"

# P45-16: broker_move_registry (point both service configs at the machine registry; fixed paths, no argument) and broker_registry_acl
# (read the ruled ACEs on that registry back and grant nothing). Vocabularies pinned equal to tools/runner/runner.py's by test_runner.
MOVE_VERB, ACL_VERB = "broker_move_registry", "broker_registry_acl"
MOVE_REFUSALS = ("none", "already_moved", "service_stopped", "config_unreadable", "configs_differ", "move_failed")
ACL_REFUSALS = ("none", "path_missing", "link", "read_failed")
MOVE_SCOPE = "machine registry"                    # the one fixed scope a move approval binds, as a room id binds a reset's
ADMIN_VERBS = (RESET_VERB, MOVE_VERB)              # the verbs that change a service or its credential: each spends one approved Desk ask
_SERVICE_PAIR = {"broker": bool, "client": bool}


def room_id_ok(value):
    return value in _RoomId()


def admin_scope(verb, args):
    """-> what an approval for `verb` is bound to: the room id of a reset (None when `args` carries no valid one), or the fixed scope of a move."""
    if verb == RESET_VERB:
        room = args.get("room") if isinstance(args, dict) else None
        return room if room_id_ok(room) else None
    return MOVE_SCOPE if verb == MOVE_VERB else None


class RunnerError(Exception):
    """A request the room will not send, or a result it will not believe. The message is the whole reason."""


# One verb = one row, mirroring the elevated runner's VERBS (the two are pinned together): the fixed argument schema
# ({name: allowed values}) and the verb's own result fields ({name: type | [row type] | (type, ...) | a predicate}).
VERBS = {
    "selftest": {"args": {}, "fields": {"elevated": bool, "pywin32": bool}},
    "service_query": {"args": {}, "fields": {"services": [_SERVICE]}},
    "pipe_sddl": {"args": {}, "fields": {"pipes": [_PIPE]}},
    "broker_services": {"args": {"op": ("stop", "start")},
                        "fields": {"op": str, "before": _STATE_PAIR, "after": _STATE_PAIR,
                                   "errors": _errors_shape, "push_outcome": str}},
    "broker_update": {"args": {},
                      "fields": {"commit": str, "dry_run": str, "applied": bool, "apply_report": str,
                                 "before": _STATE_PAIR, "after": _STATE_PAIR, "errors": _errors_shape}},
    # orch#41: the broker's audit for one room, read-only and diagnostic; every value a fixed code, a number or hex.
    "push_audit": {"args": {"room": _RoomId(), "n": ("1", "3", "8")},
                   "fields": {"scope": _one_of(AUDIT_SCOPE), "attempts": [_ATTEMPT], "unfinished": int, "grants": [_GRANT],
                              "outbox": {"room": int, "phone": int}, "bound": bool}},
    # P45-14: why a room is refused (four booleans, nothing read out), and the one reset, which the daemon tool gates on an
    # approved Desk ask and the elevated verb fences again on its own validated sources.
    "broker_registration": {"args": {"room": _RoomId()},
                            "fields": {"room": room_id_ok, "in_registry": bool, "digest_present": bool,
                                       "credential_file": bool, "listening": bool}},
    # J1 (orch 1023939): enroll the broker account for a GitHub owner and return its PUBLIC key line only; never a private key or a path.
    ACCOUNT_VERB: {"args": {"account_id": ACCOUNT_ID, "owner": ACCOUNT_OWNER},
                   "fields": {"account": lambda value: value in ACCOUNT_ID, "owner": lambda value: value in ACCOUNT_OWNER,
                              "state": _one_of(*ACCOUNT_STATES), "refusal": _one_of(*ACCOUNT_REFUSALS), "pub": _pub_ok}},
    RESET_VERB: {"args": {"room": _RoomId()},
                 "fields": {"room": room_id_ok, "reset": bool, "refusal": _one_of(*RESET_REFUSALS),
                            "before": _STATE_PAIR, "after": _STATE_PAIR, "errors": _errors_shape, "push_outcome": str}},
    MOVE_VERB: {"args": {}, "fields": {"moved": bool, "refusal": _one_of(*MOVE_REFUSALS), "before": _STATE_PAIR, "after": _STATE_PAIR,
                                        "errors": _errors_shape}},
    ACL_VERB: {"args": {}, "fields": {"refusal": _one_of(*ACL_REFUSALS), "folder": _SERVICE_PAIR, "file": _SERVICE_PAIR}},
}


def _shape(value, want):
    """Exactly `want`: a type (bool is not an int here), a tuple of allowed types, a one-row list schema checked on every
    row, a fixed-key dict schema, or a predicate function for a shape no fixed schema here expresses."""
    if isinstance(want, tuple):
        return any(_shape(value, w) for w in want)
    if isinstance(want, list):
        return isinstance(value, list) and len(value) <= 8 and all(_shape(row, want[0]) for row in value)
    if isinstance(want, dict):
        return isinstance(value, dict) and set(value) == set(want) and all(_shape(value[k], want[k]) for k in want)
    if callable(want) and not isinstance(want, type):
        return bool(want(value))
    return type(value) is want


def submit(verb, args=None, root=None, token=secrets.token_hex):
    """-> the nonce. The body is exact typed data; a verb or argument off its row is refused here, before anything is written."""
    root = root if root is not None else ROOT
    if verb not in VERBS:
        raise RunnerError(f"unknown verb {verb!r}; the runner has {sorted(VERBS)}")
    spec = VERBS[verb]["args"]
    if (args or {}) != {} and not spec or spec and (not isinstance(args, dict) or set(args) != set(spec)
                                                      or any(type(args[k]) is not str or args[k] not in spec[k] for k in spec)):
        raise RunnerError(f"{verb}: arguments must be exactly {spec}")
    nonce = token(16)
    body = {"v": 1, "verb": verb, "nonce": nonce, **({"args": args} if spec else {})}
    data = json.dumps(body, separators=(",", ":")).encode("ascii")
    try:
        fd = os.open(str(root / "inbox" / (nonce + ".json")), os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0))
    except OSError as e:
        raise RunnerError(f"the runner's inbox cannot be written ({e.strerror or type(e).__name__}); it is not installed") from None
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return nonce


def start(run=None):
    """-> (started, exit code). schtasks starts the task the registration gave the room's user READ+EXECUTE on; no output is read."""
    run = run or subprocess.run
    try:
        done = run(["schtasks.exe", "/run", "/tn", TASK], capture_output=True, timeout=START_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return False, -1
    return done.returncode == 0, done.returncode


def check(result, nonce):
    """The result inside the output allowlist, or RunnerError. Extra keys, wrong types and other nonces are refused by name."""
    if not isinstance(result, dict) or result.get("nonce") != nonce:
        raise RunnerError("result is not for this nonce")
    verb = result.get("verb")
    row = VERBS.get(verb) if verb else None
    if verb and row is None:
        raise RunnerError("result names a verb the room does not know")
    # verb_incomplete (orch 478796): the verb ran and reported its own fields, but did not fully succeed (ok is False
    # on purpose). Any other ok:false is a crash at the dispatch level (run_once's except), BASE only.
    carries_fields = bool(row) and (result.get("ok") or result.get("error_code") == "verb_incomplete")
    want = {**BASE, **(row["fields"] if carries_fields else {})}
    if not _shape(result, want):
        raise RunnerError("result is outside the output allowlist; it is not shown")
    if result["error_code"] not in ERROR_CODES or result["error_class"] not in ERROR_CLASSES:
        raise RunnerError("result carries an error value outside the fixed enum")
    return result


def read(nonce, root=None):
    """-> the checked result, or None when the runner has not written it. Reads the file named by the nonce and no other."""
    root = root if root is not None else ROOT
    if not isinstance(nonce, str) or not NONCE.fullmatch(nonce):
        raise RunnerError("nonce must be 32 lowercase hex characters")
    try:
        data = (root / "outbox" / (nonce + ".json")).read_bytes()[:MAX_RESULT + 1]
    except FileNotFoundError:
        return None
    except OSError as e:
        raise RunnerError(f"the runner's outbox cannot be read ({e.strerror or type(e).__name__})") from None
    if len(data) > MAX_RESULT:
        raise RunnerError("result is over its size bound; it is not shown")
    try:
        return check(json.loads(data.decode("utf-8")), nonce)
    except (UnicodeDecodeError, ValueError):
        raise RunnerError("result is not JSON; it is not shown") from None


def count_left(root=None):
    """Requests the runner has not drained (its `_pending.json`): 0 when the runner has no pending work and so never
    wrote the file. A file that exists but will not parse is a real incident, refused by name, never silently 0."""
    root = root if root is not None else ROOT
    path = root / "outbox" / "_pending.json"
    try:
        data = path.read_bytes()[:1024]
    except FileNotFoundError:
        return 0
    except OSError as e:
        raise RunnerError(f"_pending.json unreadable ({e.strerror or type(e).__name__})") from None
    try:
        left = json.loads(data)["count_left"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
        raise RunnerError(f"_pending.json is not the expected shape ({e})") from None
    if type(left) is not int or left < 0:
        raise RunnerError(f"_pending.json count_left is not a non-negative int: {left!r}")
    return left
