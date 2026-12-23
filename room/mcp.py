"""The room's MCP server, shape A: hosted by the daemon over HTTP at POST /mcp (p2 §3.5).

A chair gets it on its launch command (`--mcp-config`), never from a project `.mcp.json`, which
would need approval — a prompt. Tool names carry no dot (MCP grammar), so the spec's `room.say` is
the tool `say` on server `room`, which Claude exposes as `mcp__room__say`.

Auth is per chair: `Authorization: Bearer <chair token>` plus `X-Room-Chair: <chair>`. The daemon
mints each chair's token (Chairs.mint) and it persists in state\\, so a chair that outlives a daemon
restart keeps working — the same lesson as the browser token.

🔴 A refusal is `isError: true` AND text starting `ERROR:`. The librarian returns its failures with
`isError: false`, which makes every caller that trusts the flag believe a failure succeeded. The
room does not repeat that.
"""
import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import threading
import time

from . import guests as guests_mod
from pushbroker import fetch as broker_fetch, policy as broker_policy
from . import steward_judge as sj
from . import runner as runner_mod
from . import roles as role_table
from . import mode as room_mode      # P23-267: the tool's op=mode names the three modes by this one list
from . import agenthours, anchor, approval_overrule, arcid, batches, board, bridge, canon, cmdtab, codeboard_model, codeboard_tools, commands, config, db, dbmeasure, deletes, directives, fable, feed, hidden_seats, hoursbackfill, hourscache, hourscodex, huddle, ledger, ledger_room, letters_out, lifecycle, lists, memory, memsize, models, phase_check, progress, prune_rules, push_bundle, receipts, registry, requests, reviews, roomconfig, roots_census, seatedhours, second_read, seatreg, shim, steward, steward_emit, steward_export, steward_link, steward_push, steward_seat, steward_start, steward_topbar, telegram, titles, trash, transcript, vendors, walk, worktrees
from . import handoff_temp
from . import jake_say
from . import manual
from .desk import ASK_LOCK, DECISION, ITEM_RE, answered, ask_type as ask_type_of, item_tags, parse_ask, retag
from .spawn import chair_of, key, parse, prev    # the occupant formats have one owner (occ `_75` #1)
from .store import utc_now

PROTOCOL_FALLBACK = "2025-06-18"
BODY_CAP = 2000
READ_BYTES = 16_000                                   # an inbox or log page ends at whole events near this (oc#111)
CHAIR = roomconfig.CHAIR                              # the one name grammar: a chair, an instance, room, jake
CHAIR_RE = roomconfig.CHAIR_ID
PREV_RE = re.compile(CHAIR + r"\.prev")              # a chair's predecessor, while it holds the handoff lease
REVOKED = "_revoked"                                  # chair_tokens.json: tokens that grant nothing any more
FRAME_INPUT = ("click", "type", "key")                 # the frame ops that act on a page; type and key are the Steward room's only
FRAME_REF = re.compile(r"(?:room:)?([0-9]{1,12})")
_ADMIN_LOCK = threading.Lock()        # runner op submit of an admin verb (reset, move): checking an approval and spending it is one step
FRAME_WHY_CAP = 300
FRAME_AUTHORITY = "standing G90 order (owner message 879516 in tsar, G90 879949)"
CLAIMS = "_stop_claims"                               # and the receipts of stops claimed and not yet settled (oc#23)
RESERVED_KEYS = (REVOKED, CLAIMS)
ROLE_RE = re.compile(r"@[A-Za-z][A-Za-z0-9_]{0,31}")
SAY_KINDS = ("say", "report")
CAPPED_SAY = "[capped, not an order] "     # the room's stamp on a capped chair's say (oc g61 room:43560)
# The room tools a chair keeps at its hard stop (oc#182): Room.call closes the rest, and approve.CAP_OPEN the hook's.
CAP_OPEN_TOOLS = ("say", "note", "handoff", "inbox")
# Steward tools that are read-only for room state (orch#174): a client may run these in parallel. They still write audit summary rows.
READ_ONLY_TOOLS = ("rooms", "room_brief", "room_state", "room_read", "room_remote")
# Steward endpoints whose 200 answer carries its own `outcome` word and a receipt with only `id` (orch#176): not the logged family.
OUTCOME_ENDPOINTS = ("say", "seat_missing_role", "seat_op", "stop_oc", "push", "git", "overrule")
DISPOSITIONS = ("approve", "deny", "answered", "done", "deferred", "withdrawn")   # withdrawn: anyone's, with a reason
ADMIN_CLOSE = ("done", "answered", "deferred")


def _fingerprint(token):
    """A token's identity for a receipt, never the token: the first 16 hex of its sha256."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


class ToolError(Exception):
    """A tool call the room refuses. The message is what the seat reads."""


def _resolve(address):
    """roomconfig.resolve_address for a tool's address argument: an ambiguous seat label is the seat's refusal."""
    try:
        return roomconfig.resolve_address(address)
    except roomconfig.RoomConfigError as e:
        raise ToolError(str(e)) from e


class FrameImage:
    """Screenshot bytes take MCP image content, never the JSON receipt or room log."""

    def __init__(self, receipt, png):
        self.receipt, self.png = receipt, png


class Chairs:
    """Bearer tokens, one per (chair, generation), persisted in state\\chair_tokens.json (gitignored with state\\).
    A token is stored under `c1.g7`. A bare `c1` key is the chair-wide token from before generations, and it is
    generation 1's."""

    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        try:
            self._tokens = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self._tokens = {}

    def mint(self, chair, generation=None):
        """The token for this chair's generation, made once and kept. `generation=None` is the chair-wide token."""
        if not isinstance(chair, str) or not CHAIR_RE.fullmatch(chair):
            raise ToolError(f"bad chair id {chair!r}")
        k = key(chair, generation)
        with self._lock:
            tok = self._tokens.get(k) or secrets.token_urlsafe(32)
            self._tokens[k] = tok
            self._save()
        return tok

    def revoke(self, chair, generation):
        """A generation's token never grants anything again. It is kept aside, not forgotten, so a caller still
        holding it is told `409 stale occupant` by name instead of an anonymous 403. Generation 1 also revokes the
        chair-wide token, which is generation 1's."""
        with self._lock:
            if self._move_out(chair, generation):
                self._save()

    def revoke_all(self, chair):
        """Every LIVE key of a chair nobody holds, by the key itself, whatever generation it parses to. `revoke` names a
        generation's keys, so a key `generations()` counts as live g1 (a `c1.g0`) is one it never moves, and the seat can
        never be removed. -> the generations revoked, sorted."""
        with self._lock:
            keys = [k for k in self._live() if parse(k)[0] == chair]
            revoked = self._tokens.setdefault(REVOKED, {})
            for k in keys:
                revoked[k] = self._tokens.pop(k)
            if keys:
                self._save()
            return sorted({self._generation(k) for k in keys})

    @staticmethod
    def _keys_of(chair, generation):
        """Every key a generation's credential is stored under: `c1.g7`, and for generation 1 also the bare `c1` (the
        chair-wide token from before generations). The ONE owner: revoking and the stop receipt both read it."""
        return (key(chair, generation),) + ((chair,) if generation == 1 else ())

    def _move_out(self, chair, generation):
        """Under the lock: move this generation's live keys to REVOKED. -> {key: its token's fingerprint} for each moved."""
        live = self._live()
        gone = [k for k in self._keys_of(chair, generation) if k in live]
        revoked = self._tokens.setdefault(REVOKED, {})
        for k in gone:
            revoked[k] = self._tokens.pop(k)
        return {k: _fingerprint(revoked[k]) for k in gone}

    # ---- a stop's revocation, with its receipt (oc#23, cxc2 room:6116) ---------------------------------
    # A stop revokes first, so nothing acts while it runs, and a stop that fails gives back EXACTLY what it took. The
    # move and its receipt are ONE write here, so no crash can leave a revoked credential with nothing that says whose
    # it was. The receipt names the keys and a fingerprint of each token, never a token.

    def claim_stop(self, chair, generation):
        """Revoke this generation for a stop and record the receipt. -> the claim id (seating's `stopping` names it)."""
        claim = secrets.token_hex(8)
        with self._lock:
            moved = self._move_out(chair, generation)
            self._tokens.setdefault(CLAIMS, {})[claim] = {"chair": chair, "generation": generation, "keys": moved}
            self._save()
        return claim

    def restore_claim(self, claim, chair, generation):
        """The stop failed: give back exactly what that claim revoked, and settle it. Only a receipt for this chair and
        generation, and only a key still revoked with the same token and not live under that name. -> the keys restored.
        The caller holds the chair lock and has checked the stopping occupant is still current."""
        with self._lock:
            r = self._receipt(claim, chair, generation)
            if r is None:
                return []                               # not this stop's receipt: leave it for its own stop
            revoked, live, restored = self._tokens.setdefault(REVOKED, {}), self._live(), []
            for k, fp in r["keys"].items():
                tok = revoked.get(k)
                if tok is not None and k not in live and _fingerprint(tok) == fp:
                    self._tokens[k] = revoked.pop(k)
                    restored.append(k)
            del self._tokens[CLAIMS][claim]
            self._save()
            return restored

    def finish_claim(self, claim, chair, generation):
        """The stop proved itself (or the claim is void): its revocation stands and the receipt is settled. Only this
        chair and generation's receipt; any other is left untouched."""
        with self._lock:
            if self._receipt(claim, chair, generation) is not None:
                del self._tokens[CLAIMS][claim]
                self._save()

    def usable_receipt(self, claim, chair, generation):
        """Would restore_claim or finish_claim accept this receipt for this chair and generation? The same rule, read
        only, so a boot owns no receipt its stop could never settle (cxc2 room:6412)."""
        with self._lock:
            return self._receipt(claim, chair, generation) is not None

    def _receipt(self, claim, chair, generation):
        """Under the lock: the receipt `claim`, only if it is this chair and generation's and names no key but
        `chair.gN` (and the bare chair for g1). Else None, and nothing is consumed (cxc2 F1 on oc#23)."""
        r = (self._tokens.get(CLAIMS) or {}).get(claim)
        if not isinstance(r, dict) or r.get("chair") != chair or r.get("generation") != generation:
            return None
        keys = r.get("keys")
        return r if isinstance(keys, dict) and set(keys) <= set(self._keys_of(chair, generation)) else None

    def claims(self):
        """Every unsettled receipt: {claim id: {chair, generation, keys}}. A boot settles each one."""
        with self._lock:
            return json.loads(json.dumps(self._tokens.get(CLAIMS) or {}))

    def _save(self):
        """One atomic write: a crash leaves the old file or the new one, never half of either."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._tokens, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def _live(self):
        return {k: v for k, v in self._tokens.items() if k not in RESERVED_KEYS}

    def names(self):
        """Every chair the room has minted a token for: the room's own chairs, not relay seats."""
        return {parse(k)[0] for k in self._live()}

    @staticmethod
    def _generation(k):
        """A token key's generation: `c1.g7` is 7, and a bare `c1` (the chair-wide token from before generations) is 1."""
        return parse(k)[1] or 1

    def generations(self, chair):
        """Every generation of this chair whose token grants something now."""
        return {self._generation(k) for k in self._live() if parse(k)[0] == chair}

    def minted(self, chair):
        """True when the room ever minted a token for this chair, live or revoked (a seat rename needs none)."""
        with self._lock:
            revoked = self._tokens.get(REVOKED) or {}
            return any(parse(k)[0] == chair for k in (*self._live(), *revoked))

    def verify(self, chair, token):
        """The generation this token is the chair's LIVE credential for, or None. (Truthy, as it always was.)"""
        return self._match(chair, token, self._live())

    def live_tokens(self, chair):
        """G81 Track D: every LIVE token of this chair (exactly the set verify accepts: each `chair.gN` and the legacy bare `chair`), as a
        snapshot taken under the lock; [] for an unknown or malformed chair. The room proves with each (attest.CHAIR_CALL). No mint, no
        save and no other effect."""
        if not isinstance(chair, str) or not CHAIR_RE.fullmatch(chair):
            return []
        with self._lock:
            return [t for k, t in self._live().items() if parse(k)[0] == chair]

    def revoked(self, chair, token):
        """The generation a REVOKED token of this chair was, or None."""
        with self._lock:
            return self._match(chair, token, dict(self._tokens.get(REVOKED) or {}))

    def _match(self, chair, token, tokens):
        if not isinstance(chair, str) or not isinstance(token, str) or not token:
            return None
        keys = [(k, t) for k, t in tokens.items() if parse(k)[0] == chair]
        for k, expected in keys:
            if hmac.compare_digest(expected.encode("utf-8"), token.encode("utf-8")):
                return self._generation(k)
        return None


def steward_summary(log, store, arc, room, label, receipt, outcome, reason=None, stamps=None):
    """The Steward room's one safe-summary record of a link call: kind, receipt id and an outcome word, plus the caller's already redacted reason
    and the call's phase `timing` (integers and one stage word, so nothing of the call's content). Never a filter, a body or a raw error. A module
    function so the tool path (Room._steward_summary) and the push collector (steward_pushpull) write the same record. -> whether it was written."""
    timing = f" timing: {' '.join(f'{k}={v}' for k, v in stamps.items())}" if stamps else ""   # the log tool shows a body, not meta
    try:
        db.record(log, store, frm="room", to=["room"], kind="system", arc=arc,
                  body=f"steward {label} of {room} {receipt[:8]}: {outcome}{timing}",
                  meta={"event": "steward_call", "room": room, "kind": label, "receipt_id": receipt, "outcome": outcome,
                        **({"reason": reason} if reason else {}), **({"timing": dict(stamps)} if stamps else {})})
        return True
    except Exception:                      # noqa: BLE001: the call's own result stands; the caller is told this log missed it
        return False


# Every argument's TYPE is checked by the functions below or by the tool itself before it reaches a callee, so a wrong
# type is the documented ERROR refusal, never an exception from deeper down that escapes as a transport error.
def _echoes(endpoint, receipt, answer, named=None):
    """Whether a 200 from a linked room is the reply that endpoint gives: its own receipt id echoed back, a read's `logged` an explicit
    bool, a say's outcome one of the three the room records. `named` (push and remote): the destination, commit and ref the Steward asked
    for, which the answer must repeat. Anything else is an unknown result, never a success."""
    echo = answer.get("receipt") if isinstance(answer, dict) else None
    if not isinstance(echo, dict) or echo.get("id") != receipt:
        return False
    if endpoint in ("push", "remote"):
        return _push_echoed(endpoint, answer, named or {})
    if endpoint == "git":                                  # S7b: the op repeated, a ran result with git's exit code, an ambiguous one with its reason
        if any(answer.get(k) != v for k, v in (named or {}).items()):
            return False
        if answer.get("op") == "fetch":
            if answer.get("outcome") == "unknown":
                return isinstance(answer.get("reason"), str)
            try:
                held = broker_fetch.summary(answer.get("fetch"))
            except broker_policy.Refused:
                return False
            if (answer.get("outcome") == "ran") != (held["import_status"] == "verified"):
                return False
        return (answer.get("outcome") == "ran" and answer.get("exit") == 0) or (answer.get("outcome") == "ambiguous" and isinstance(answer.get("reason"), str))
    if endpoint == "say":
        return answer.get("outcome") in ("ok", "refused", "unknown") and isinstance(answer.get("detail"), str)
    if endpoint == "seat_missing_role":
        outcome = answer.get("outcome")
        if outcome == "unknown":                          # a recorded result that cannot be read: explicit, with its reason, never a success
            return isinstance(answer.get("reason"), str)
        if outcome not in steward_seat.OUTCOMES or outcome == steward_seat.REFUSED:      # a refusal is never a 200
            return False
        if any(answer.get(k) != v for k, v in (named or {}).items()):         # P37-19: a vendor pick is repeated back, or it is unknown
            return False
        return (isinstance(answer.get("seat"), str) and bool(answer["seat"])
                and (outcome not in (steward_seat.RECOVERED, steward_seat.RELEASED) or answer.get("how") in ("resume", "fresh")))
    if endpoint == "seat_op":                              # P37-21: the seat and op the Steward named, the op's own outcome word, a stop/recover's generation
        if answer.get("outcome") == "unknown":
            return isinstance(answer.get("reason"), str)
        named = named or {}
        return (all(answer.get(k) == v for k, v in named.items()) and isinstance(answer.get("seat"), str) and bool(answer["seat"])
                and named.get("op") in steward_seat.SEAT_OP_WORD and answer.get("outcome") == steward_seat.outcome_word(named["op"], named)
                and (named.get("op") != "start" or type(answer.get("generation")) is int))      # a start is proved by the generation it started
    if endpoint in ("overrule_preview", "overrule"):       # orch#262: the call the Steward named, its chair, and the retry mode; an issue also its event and by
        answer_ok = (all(answer.get(k) == v for k, v in (named or {}).items()) and isinstance(answer.get("chair"), str) and bool(answer["chair"])
                     and answer.get("mode") == "retry")
        if endpoint == "overrule_preview":
            return answer_ok and answer.get("state") == "denied" and answer.get("available") is True and isinstance(answer.get("call"), dict)
        return (answer_ok and answer.get("outcome") == "issued" and answer.get("state") == "issued" and answer.get("by") == "steward"
                and isinstance(answer.get("id"), str) and re.fullmatch(r"room:\d+", answer["id"]) is not None)
    if endpoint == "stop_oc":                              # acceptance only: stopping == the named generation, abandoned (a flight's, any whole number) iff abandoned
        if answer.get("outcome") == "unknown":
            return isinstance(answer.get("reason"), str)
        wanted, abandoned = (named or {}).get("generation"), answer.get("abandoned")
        return (isinstance(answer.get("seat"), str) and bool(answer["seat"]) and answer.get("generation") == wanted
                and "abandoned" in answer and answer.get("stopping") == wanted
                and answer.get("outcome") == (steward_seat.ABANDONED if type(abandoned) is int else steward_seat.STOPPING)
                and (abandoned is None or type(abandoned) is int))
    return isinstance(echo.get("logged"), bool) and "data" in answer


def _push_echoed(endpoint, answer, named):
    """S6b: a push answer repeats the destination, commit and ref the Steward named, and a submitted one carries the broker's status and a 32-hex
    attempt id; an ambiguous one a reason. A remote answer repeats destination and ref and is a head (with a 40-hex oid), absent or failed."""
    from pushbroker.policy import OID
    if any(answer.get(k) != v for k, v in named.items()):
        return False
    if endpoint == "remote":
        status = answer.get("status")
        return (status in ("head", "absent", "failed") and (status != "head" or isinstance(answer.get("oid"), str) and bool(OID.fullmatch(answer["oid"])))
                and (status != "failed" or isinstance(answer.get("reason"), str)))
    if answer.get("outcome") == steward_push.AMBIGUOUS:
        return isinstance(answer.get("reason"), str)
    return (answer.get("outcome") == steward_push.SUBMITTED and answer.get("status") in steward_push.ACKED
            and isinstance(answer.get("attempt_id"), str) and re.fullmatch(r"[0-9a-f]{32}", answer["attempt_id"]) is not None)


COMPLETIONS = steward_link.COMPLETIONS


CREATE_ARGS = ("display_name", "project_dir", "canon_foundation", "arc", "scaffold", "start_now",
               "owner", "repo", "git_name", "git_email", "gh_confirm", "account", "roster", "desk_grants", "guest", "guest_thread", "oc_vendor")      # P46-13: the Create form's every field; a test pins this equal to switchboard_steward.CREATE_FIELDS
CREATE_STRINGS = ("canon_foundation", "arc", "owner", "repo", "git_name", "git_email", "account", "guest", "guest_thread", "oc_vendor")
CREATE_LISTS = ("roster", "desk_grants")
REGISTRY_ARGS = {"hide": ("hidden",), "configure": ("display_name", "canon_foundation"), "move_home_undo": ("home",), "mode": ("mode",),
                 "create": CREATE_ARGS, "discard": ("create_id",), "resume": ("create_id",)}      # the registry ops' own fields beside the common four; resume has no adopt (the owner's own pass)
CREATE_TARGET = "registry"      # a create names no existing room: its receipt digest and records carry this, and the echo carries the new id
CREATE_OUTCOMES = ("failed", "running", "waiting", "paused", "green")      # create_flow.outcome's words
NO_ROOM_OPS = ("create", "discard", "resume")      # a create names no room yet, and a discard or resume names the create it acts on: none carries `room`
ON_CREATE_OPS = ("discard", "resume")      # the ops that act on an existing create by its id
DISCARD_OUTCOMES = ("discarded", "discarded_partial", "discarded_interrupted")      # create_discard.view's final words; `discarding` is not an answer to a Discard
READ_OPS = {"create_status": ("op", "create_id"), "gh_account": ("op",), "accounts": ("op",), "creates": ("op",)}      # P46-13: reads that name no room and carry no receipt
CREATES_CAP = 20      # create_flow.RECENT_CAP: the most rows a `creates` answer may carry


def _create_types(want):
    """P46-13: a create's optional fields are checked for TYPE only, before any call; their content is create_core's check step, whose refusals are
    the cockpit form's own. Only the three fields this tool took before (canon_foundation, arc, scaffold) may still be null; a given key
    that is not the right type, null included, is refused, so no field reaches create_core as a value it would read as something else."""
    nullable = ("canon_foundation", "arc", "scaffold")
    bad = [key for key in CREATE_STRINGS if key in want and type(want[key]) is not str and not (want[key] is None and key in nullable)]
    bad += [key for key in ("scaffold", "start_now") if key in want and type(want[key]) is not bool and not (want[key] is None and key in nullable)]
    bad += [key for key in CREATE_LISTS if key in want and not (isinstance(want[key], list) and all(type(item) is str for item in want[key]))]
    confirm = want.get("gh_confirm")      # remote_step reads it as {login}: the account gh_account answered
    if "gh_confirm" in want and not (isinstance(confirm, dict) and set(confirm) == {"login"} and isinstance(confirm["login"], str)
                                     and 1 <= len(confirm["login"]) <= 39):
        bad.append("gh_confirm")
    if bad:
        raise ToolError(f"room_lifecycle: create fields {sorted(bad)} have the wrong type: canon_foundation, arc, owner, repo, git_name, git_email, account, "
                        "guest, guest_thread and oc_vendor are strings (oc_vendor: claude or codex); scaffold and start_now are true or false; roster and desk_grants are lists of strings; "
                        "gh_confirm is {login: <the gh_account login>}")


def _lifecycle_want(op, a):
    """The mutation's argument check: only the common four (a create has no `room`) plus the op's own fields, each of which is digested,
    sent and echo-checked. -> {field: value} for a registry op, {} otherwise. A create's optional fields are in `want` only when given."""
    common = ("op", "reason", "receipt_id") if op in NO_ROOM_OPS else ("op", "room", "reason", "receipt_id")
    _only(a, (*common, *REGISTRY_ARGS.get(op, ())), f"room_lifecycle {op}")
    if op in ON_CREATE_OPS:
        if not (isinstance(a.get("create_id"), str) and steward_link.RECEIPT_ID.fullmatch(a["create_id"])):
            raise ToolError(f"room_lifecycle: {op} takes create_id, 32 lowercase hex, from the create's answer")
        return {"create_id": a["create_id"]}
    if op == "create":
        want = {key: a[key] for key in CREATE_ARGS if key in a}
        if not (isinstance(want.get("display_name"), str) and isinstance(want.get("project_dir"), str)):
            raise ToolError("room_lifecycle: create takes display_name and project_dir (strings)")
        _create_types(want)
        return want
    want = {key: a.get(key) for key in REGISTRY_ARGS.get(op, ())}
    if op == "mode" and want["mode"] not in room_mode.MODES:      # a value that is not one of the three (a list or null included) is refused by name, before any receipt or call
        raise ToolError(f"room_lifecycle: mode takes mode: one of {list(room_mode.MODES)}, got {want['mode']!r}")
    if op == "hide" and type(want["hidden"]) is not bool:
        raise ToolError("room_lifecycle: hide takes hidden: true or false")
    if op == "move_home_undo" and not (isinstance(want["home"], str) and os.path.isabs(want["home"])):
        raise ToolError("room_lifecycle: move_home_undo takes home: the retired home (an absolute path) to move back to")
    if op == "configure" and not (isinstance(want["display_name"], str) and "canon_foundation" in a
                                  and (want["canon_foundation"] is None or isinstance(want["canon_foundation"], str))):
        raise ToolError("room_lifecycle: configure takes display_name and canon_foundation (an absolute path, or null to clear)")
    return want


def _unregister_leftover(result):
    """What an unregister that removed the row did not finish, first thing in the detail (a receipt keeps 200 characters): a credential
    copy that would not revoke, or steward-link files left behind. "" when nothing is left."""
    parts = []
    if isinstance(result.get("credential"), str) and result["credential"].startswith("NOT revoked"):
        parts.append(f"row removed; credential {result['credential']}")
    link = result.get("steward_link")
    if link.get("left") or link.get("state") != "revoked":      # the echo check has already proved link is a dict of the writer's shape
        parts.append(f"steward link {link.get('state')}, left {sorted(map(str, link['left']))}")
    return "; ".join(parts)[:200]


def _move_leftover(result):
    """A move whose rename and row flip landed but whose room did not come back as a new boot is PARTIAL, never green. "" when it did."""
    started = result.get("started")
    return "" if started == "ok" else f"home moved to {result.get('to')}; start: {started}"[:200]


def _reconcile(op):
    """How a caller settles a mutation whose result is unknown, without rerunning it. A create names no room to read, so it checks the
    registry listing; a row there is a candidate, not proof that this receipt made it."""
    if op == "create":
        return ("list the rooms with the rooms tool for this project_dir and arc; a matching row is a candidate, not proof this receipt "
                "made it, and more than one is ambiguous")
    if op == "discard":
        return "read create_status with the create_id (a discarded create answers from its retained receipt)"
    if op == "resume":
        return "read create_status with the create_id (the resume may have advanced some steps)"
    if op == "stop":
        return ("read rooms for the room: stopped true with its stopped_why is the fresh six-check state, which settles the room's current state only; "
                "this receipt stays pending and is never replayed (status carries no stopped proof)")
    if op == "mode":
        return ("read that room's mode with room_state (its export carries the mode; lifecycle status carries none); "
                "this receipt stays pending and is never replayed or reapplied")
    return "read status"


def _create_leftover(result):
    """A create whose row was written but whose scheduled task was not ensured, or whose flow outcome is failed (create_core answers 200 for
    both once the row exists), is PARTIAL: the room id and the create id lead the detail (a receipt keeps 200 characters) so a replay still
    names the room that exists and the record to read with create_status. "" when the task is in place and the flow has not failed."""
    if not result.get("task_error") and result["outcome"] != "failed":
        return ""
    failed = next((step for step in result["steps"] if step.get("state") == "failed"), {})
    why = f"task not ensured: {result['task_error']}" if result.get("task_error") else f"{failed.get('step')} failed: {failed.get('reason')}"
    return f"created {result['room']['id']}; create {result['create_id']}; {why}"[:200]


def _discard_leftover(result):
    """A discard whose final receipt names residuals is PARTIAL: the create id and the outcome word lead, then the first residual's owner and next
    action as the receipt carries them (a receipt keeps 200 characters). The record is gone, so a new Discard only returns this same receipt:
    there is nothing to repeat, only the owner's action. "" when the discard left nothing."""
    if not result["residuals"]:
        return ""
    first = result["residuals"][0]
    return f"create {result['create_id']} {result['outcome']}; {first['owner']}: {first['next']}"[:200]


def _discard_echoed(answer, want):
    """A discard's reply repeats the create id and carries create_discard.view's FINAL shape (`discarding` is not an answer to a Discard); a
    reply names no room, boot or op, so those are null."""
    return (answer.get("create_id") == want["create_id"] and answer.get("boot_id_before") is None and answer.get("op_id") is None
            and _discard_view_ok(answer["result"], want["create_id"], DISCARD_OUTCOMES))


def _resume_leftover(result):
    """A resume whose flow reads failed is PARTIAL: the create id, then the failed step and its reason (a receipt keeps 200 characters), so a replay
    still names the record to read with create_status. "" when the flow did not fail."""
    if result["outcome"] != "failed":
        return ""
    failed = next((step for step in result["steps"] if step.get("state") == "failed"), {})
    reason = approval_overrule.redacted(failed.get("reason"))      # the failing call's own text may carry a credentialed URL or a token; only it is masked, never the create id beside it
    return f"create {result['create_id']} resumed; {failed.get('step')} failed: {reason}"[:200]


def _resume_echoed(answer, want):
    """A resume's reply repeats the create id and carries THIS create's flow view with its steps (never a retained Discard receipt, and never a view
    flagged `discarding`: the route refuses a create already being discarded, and one that began between its check and the run comes back flagged
    with nothing resumed, which is unknown here, never an outcome); a reply names no room, boot or op, so those are null."""
    return (answer.get("create_id") == want["create_id"] and answer.get("boot_id_before") is None and answer.get("op_id") is None
            and _flow_view_ok(answer["result"], want["create_id"]) and "discarding" not in answer["result"])


def _create_echoed(answer, want):
    """A create's reply names the room the registry generated, so the id is checked for shape and for agreeing with the row, and the row's
    normalized fields for agreeing with the request. A field the caller left out is not compared against what the registry chose
    (the arc and the home), except that an omitted canon foundation is null or, when the answer says a scaffold was made, that project's own canon/foundation (the
    registry step's default), and nothing else. The flow's create_id, outcome and steps must be there
    in shape; the other fields' values are read back through create_status, not compared here."""
    result = answer["result"]
    row = result.get("room")
    if not (isinstance(row, dict) and answer.get("room") == row.get("id") and isinstance(row.get("id"), str)
            and registry.ID.fullmatch(row["id"]) and "task_error" in result
            and (result["task_error"] is None or isinstance(result["task_error"], str)) and isinstance(row.get("port"), int)):
        return False
    if not (isinstance(result.get("create_id"), str) and steward_link.RECEIPT_ID.fullmatch(result["create_id"])      # the flow's record id and word, a failed one included
            and result.get("outcome") in CREATE_OUTCOMES and isinstance(result.get("steps"), list)
            and all(isinstance(step, dict) for step in result["steps"])):
        return False
    try:
        if row.get("display_name") != want["display_name"].strip() or not registry.same_path(want["project_dir"], row.get("project_dir")):
            return False
    except registry.RegistryError:
        return False
    arc = want.get("arc")
    if (arc is not None and (row.get("arc") != arc or row["id"] != arc.lower())) or (arc is None and row.get("arc") != row["id"]):
        return False
    asked, echoed = want.get("canon_foundation") or None, row.get("canon_foundation")
    derived = os.path.join(want["project_dir"], "canon", "foundation")      # create_steps.Registry.prepare: a scaffolded project's own foundation when the request named none
    return ((_foundation_echoed(asked, echoed) or (asked is None and result.get("scaffold") is not None and _foundation_echoed(derived, echoed)))
            and (not isinstance(want.get("scaffold"), bool) or (result.get("scaffold") is not None) == want["scaffold"]))      # an omitted key lets the folder decide, so either answer is the request's


def _gh_account_echoed(result):
    """A gh_account answer is exactly a usable login (gh_remote's own pattern) and where the credential comes from; nothing else rides on it."""
    return (set(result) == {"login", "credential"} and isinstance(result["login"], str) and re.fullmatch(r"[A-Za-z0-9_-]{1,39}", result["login"]) is not None
            and result["credential"] in ("environment", "stored"))


def _accounts_echoed(result):
    """An accounts answer is an object of only `accounts`: a list of rows that are exactly string label and owner (the push accounts the Create form's
    dropdown lists). Nothing else rides on it, so a token, fingerprint or raw broker field is an unexpected echo."""
    rows = result.get("accounts")
    return (set(result) == {"accounts"} and isinstance(rows, list)
            and all(isinstance(row, dict) and set(row) == {"label", "owner"} and all(type(value) is str for value in row.values()) for row in rows))


def _creates_echoed(result):
    """A creates answer is exactly `creates` and `skipped`: at most CREATES_CAP rows of exactly create_id (32 hex), room_id (string or null), project_dir
    (string), a known outcome word and a finite ts, newest first, and a non-negative integer skipped. No form, step or other text rides on it."""
    rows, skipped = result.get("creates"), result.get("skipped")
    ok = (set(result) == {"creates", "skipped"} and isinstance(rows, list) and len(rows) <= CREATES_CAP
          and type(skipped) is int and skipped >= 0)
    return ok and all(isinstance(row, dict) and set(row) == {"create_id", "room_id", "project_dir", "outcome", "ts"}
                      and isinstance(row["create_id"], str) and steward_link.RECEIPT_ID.fullmatch(row["create_id"])
                      and (row["room_id"] is None or isinstance(row["room_id"], str)) and isinstance(row["project_dir"], str)
                      and row["outcome"] in CREATE_OUTCOMES and type(row["ts"]) in (int, float) and math.isfinite(row["ts"])
                      for row in rows) and all(a["ts"] >= b["ts"] for a, b in zip(rows, rows[1:]))


def _create_status_echoed(result, create_id):
    """A create_status answer is, for THIS create, either the flow's record view (a known outcome word, its steps as a list of objects, and when a
    discard stopped part-way a `discard` receipt view of the same shape) or, once a Discard dropped the record, the retained receipt view."""
    if result.get("create_id") != create_id:
        return False
    if "steps" not in result:
        return _discard_view_ok(result, create_id, (*DISCARD_OUTCOMES, "discarding"))
    return (_flow_view_ok(result, create_id)
            and ("discard" not in result or (isinstance(result["discard"], dict) and _discard_view_ok(result["discard"], create_id, (*DISCARD_OUTCOMES, "discarding")))))


def _flow_view_ok(result, create_id):
    """create_flow.view's shape for THIS create: the id, a room id that is present and a string or null, a known outcome word and the steps as a list of objects."""
    return (result.get("create_id") == create_id and "room_id" in result and (result["room_id"] is None or isinstance(result["room_id"], str))
            and result.get("outcome") in CREATE_OUTCOMES and isinstance(result.get("steps"), list)
            and all(isinstance(step, dict) for step in result["steps"]))


def _discard_view_ok(view, create_id, words):
    """create_discard.view's shape: the create id, an outcome among `words`, a room id string or null, residuals as objects of string what, owner and
    next, kept as strings; and, for a final word, `discarded` exactly when nothing is left and `undone` an object carrying the room word
    (every final path of create_discard sets one). A `discarding` view has no undone yet."""
    ok = (view.get("create_id") == create_id and view.get("outcome") in words and (view.get("room_id") is None or isinstance(view["room_id"], str))
          and isinstance(view.get("residuals"), list)
          and all(isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("what", "owner", "next")) for r in view["residuals"])
          and isinstance(view.get("kept"), list) and all(isinstance(k, str) for k in view["kept"]))
    return ok and (view["outcome"] == "discarding" or ((view["outcome"] == "discarded") == (not view["residuals"])
                                                       and isinstance(view.get("undone"), dict) and isinstance(view["undone"].get("room"), str)))


def _foundation_echoed(asked, echoed):
    """A cleared canon foundation echoes null; a set one echoes the same place under the registry's normalization. Anything else, a
    different or malformed path included, is unknown."""
    if asked is None or echoed is None:
        return asked is None and echoed is None
    try:
        return registry.same_path(asked, echoed)
    except registry.RegistryError:
        return False


def _lifecycle_echoed(op, room, receipt, answer, want=None):
    """Whether a 2xx from the switchboard's steward-room route is the reply to THIS request: op, room, receipt id repeated, the boot id seen
    before present, and the op's own result shape (a restart's launched op_id, a start's room, a hide's requested
    flag, a configure's stripped name and cleared-or-set foundation with its next-ignition effect). Else unknown."""
    if not isinstance(answer, dict) or (answer.get("op"), answer.get("receipt_id")) != (op, receipt) \
            or (op not in NO_ROOM_OPS and answer.get("room") != room) \
            or "boot_id_before" not in answer or not isinstance(answer.get("result"), dict):
        return False
    result = answer["result"]
    if op == "create":      # no room was named: the reply names the one the registry generated
        return _create_echoed(answer, want)
    if op == "discard":     # a create was named: the reply repeats its id with the receipt view
        return _discard_echoed(answer, want)
    if op == "resume":      # a create was named: the reply repeats its id with that create's flow view
        return _resume_echoed(answer, want)
    if op == "restart":
        return result.get("restarting") is True and isinstance(answer.get("op_id"), str) and steward_link.RECEIPT_ID.fullmatch(answer["op_id"]) is not None
    row = result.get("room")
    if op == "stop":      # the reply must carry the six-check proof; a 2xx without it is unknown, never a stop
        return isinstance(row, dict) and row.get("id") == room and result.get("stopped") is True and isinstance(result.get("proof"), str) and bool(result["proof"])
    if op == "hide":
        return isinstance(row, dict) and row.get("id") == room and row.get("hidden") is want["hidden"]
    if op == "mode":      # the room's own stored read-back: the mode asked for, read from its file (source state), never a default or an error read
        stored = result.get("mode")
        return (isinstance(row, dict) and row.get("id") == room and isinstance(stored, dict)
                and stored.get("mode") == want["mode"] and stored.get("source") == "state")
    if op == "configure":
        return (isinstance(row, dict) and row.get("id") == room and row.get("display_name") == want["display_name"].strip()
                and _foundation_echoed(want["canon_foundation"], row.get("canon_foundation"))
                and result.get("canon_effect") == "next ignition")
    if op in ("move_home", "move_home_undo"):      # the row now at the reported home, with a from that differs, and the tasks and start words
        try:
            return (isinstance(row, dict) and row.get("id") == room and isinstance(result.get("from"), str) and isinstance(result.get("to"), str)
                    and not registry.same_path(result["from"], result["to"]) and registry.same_path(row.get("room_home"), result["to"])
                    and (op == "move_home_undo" or registry.same_path(result["to"], registry.default_home(room)))
                    and (op == "move_home" or registry.same_path(result["to"], want["home"]))
                    and isinstance(result.get("tasks"), dict) and isinstance(result.get("started"), str))
        except registry.RegistryError:
            return False
    if op == "unregister":      # the removed row, and the credential and link results in the writers' own vocabulary; anything else is unknown
        credential, link = result.get("credential"), result.get("steward_link")
        return (isinstance(row, dict) and row.get("id") == room
                and (credential in ("revoked", "absent") or (isinstance(credential, str) and credential.startswith("NOT revoked")))
                and isinstance(link, dict) and link.get("room") == room and link.get("state") in ("revoked", "partly revoked")
                and isinstance(link.get("left"), list))
    return isinstance(row, dict)


def _only(args, allowed, tool):
    if not isinstance(args, dict):
        raise ToolError(f"{tool}: arguments must be an object")
    unknown = sorted(set(args) - set(allowed))
    if unknown:
        raise ToolError(f"{tool} does not take {unknown}; it takes {sorted(allowed)}")


def _addresses(to, tool, sender=None):
    """The `to` list, checked. A role (`@DESK`) is resolved by the ROOM from the frozen config, never by the sender:
    one nobody holds, or only the sender holds, is refused, because recording it would be a success that reaches
    nobody. The event keeps `@DESK` as sent; who it reaches is decided again when each inbox is read."""
    to = [to] if isinstance(to, str) else to
    if not isinstance(to, list) or not to or not all(isinstance(a, str) for a in to):
        raise ToolError(f"{tool}: `to` must be an address or list of addresses (room, jake, @ROLE, or a chair/instance)")
    cfg = roomconfig.current()
    arc = cfg.arc_of(chair_of(sender)) if sender else None
    normalized = [_resolve(a) for a in to]
    for a in to:
        if not ROLE_RE.fullmatch(a):
            continue
        if roomconfig.TEAM_ADDRESS.fullmatch(a):         # P51: a team takes a say; an ask is answered by a chair or a role, so it never does
            if tool == "ask":
                raise ToolError(f"{tool}: {a} is a team address; a say reaches a team, an ask goes to a chair or a role")
            if not resolved([a], sender)[a]:
                raise ToolError(f"{tool}: no other chair is on that team on {arc or config.ROOM_ARC}, so {a} reaches nobody")
            continue
        if not roomconfig.ROLE_ADDRESS.fullmatch(a):
            raise ToolError(f"{tool}: {a} is not a role; the room's roles are "
                            f"{', '.join('@' + r for r in roomconfig.ROLES)}")
        held = resolved([a], sender)[a]           # the same "who this reaches" the audit records
        if not held:
            scope = bridge.role_arc(a[1:], arc or config.ROOM_ARC)
            who = "only you" if cfg.holders(a[1:], scope) else "no chair"
            raise ToolError(f"{tool}: {who} hold{'s' if who == 'no chair' else ''} {a[1:]}, so {a} reaches nobody")
    for a in normalized:       # oc#208: a bare role name matches the chair grammar and reaches nobody; two builds stalled on "VAL"
        if a in roomconfig.ROLE_ALIASES and a not in cfg.chairs:
            raise ToolError(f"{tool}: {a} is a role, not an address; use @{a}")
    bad = [a for a, name in zip(to, normalized)
           if not (CHAIR_RE.fullmatch(name) or PREV_RE.fullmatch(name) or ROLE_RE.fullmatch(name))]
    if bad:
        raise ToolError(f"{tool}: not an address: {bad}; use room, jake, @ROLE, a chair/instance, or <chair>.prev")
    return to


def _refuse_unavailable(tool, to):
    """`cinder` is an address this build does not carry: a say or ask to it is refused by name, never recorded as a message to a
    chair nobody holds (D12). A literal here, on purpose: the refusal must not depend on a config word."""
    if "cinder" in to:
        raise ToolError(f"{tool}: cinder is not available")


def qualified_targets(to, tool, guests=None, occupancy=None):
    """Validate qualified locality without invoking a Room handler or producing effects."""
    qualified = [a for a in to if roomconfig.split_address(a)[1]]
    if not qualified:
        return
    cfg = roomconfig.current()
    guest_names = guests.names() if guests else frozenset()
    removed = hidden_seats.load()
    for address in qualified:
        name = _resolve(address)
        if name in removed or (name not in cfg.chairs and name not in guest_names):
            raise ToolError(f"{tool}: {address} is not a local chair or live guest")
        if name in guest_names and not guests.live(name):
            raise ToolError(f"{tool}: {address} is a revoked guest and reads nothing")
        if name in cfg.chairs and occupancy is not None and occupancy.relay_seated(name):
            raise ToolError(f"{tool}: {address} is relay-seated, not a local destination")


def resolved(to, sender=None):
    """{"@DESK": ["cc1"], ...} for the roles and teams (`@team_<id>`) in `to`, as the room resolved them at send: the audit, never the route."""
    cfg = roomconfig.current()
    sender_chair = chair_of(sender) if sender else None
    arc = cfg.arc_of(sender_chair) if sender_chair else None
    out = {a: [h for h in cfg.holders(a[1:], bridge.role_arc(a[1:], arc or config.ROOM_ARC))
               if h != sender_chair]
           for a in to if roomconfig.ROLE_ADDRESS.fullmatch(a)}
    for a in to:
        if team := roomconfig.TEAM_ADDRESS.fullmatch(a):
            out[a] = [h for h in cfg.team_holders(team["id"], arc or config.ROOM_ARC) if h != sender_chair]
    return out


def desk_may_answer_oc(ask, desk_lease):
    """cc1#8: the ONE test of whether a DESK holder's answer stands for OC's on `ask`, used by this module's answer gate and
    by approve.py's counting of answers. Only an @OC ask, in an arc where the Desk holds an active lease, and never an ask
    that carries a config-surface grant: that one is the owner's."""
    return bool(any(role_table.selector_address(a) == "@" + role_table.with_behavior("receives_escalations")[0]
                    for a in ask.get("to") or []) and not (ask.get("meta") or {}).get("config_grant")
                and desk_lease is not None and desk_lease(ask.get("arc") or config.ROOM_ARC))


def _meta(files, to, sender):
    meta = {"relay_files": files} if files else {}
    roles = resolved(to, sender)
    if roles:
        meta["resolved_at_send"] = roles
    return meta or None


def _refs(a, tool):
    refs = a.get("refs", [])
    if not isinstance(refs, list) or not all(isinstance(r, str) and r for r in refs):
        raise ToolError(f"{tool}: refs must be a list of event ids like room:12")
    return refs


def _opt_str(a, key, tool):
    v = a.get(key)
    if v is not None and not isinstance(v, str):
        raise ToolError(f"{tool}: {key} must be a string")
    return v


TAB_ADVICE = ("before ending this turn, if you opened browser tabs (Chrome or Brave), close only yours with the tools you have; "
              "a failed cleanup does not block the handoff")


def _with_tab_advice(result):
    """A successful handoff answer plus the close-your-tabs advisory, which reaches the old session while it can still act
    (orch#228 A2). Advice only: nothing waits on it, and a non-dict answer passes through untouched."""
    return dict(result, close_tabs=TAB_ADVICE) if isinstance(result, dict) else result


def _body(body, tool, cap=BODY_CAP):
    if not isinstance(body, str) or not body.strip():
        raise ToolError(f"{tool}: body is empty")
    n = len(body.encode("utf-8"))
    if n > cap:
        raise ToolError(f"{tool}: body is {n} bytes, over the {cap}-byte cap. Shorten it; "
                        "attachments are not built yet")
    return body


def _et_hm(ts):
    """'2026-09-21T11:30:05Z' -> '07:30' on the WH clock; the raw value if it does not parse."""
    try:
        from datetime import datetime, timezone
        from . import config
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(config.ET).strftime("%H:%M")
    except (TypeError, ValueError):
        return str(ts)


NUM = (int, float)
ALARM_FIELDS = {"event": str, "chair": str, "generation": int, "role": str}
SNAPSHOT_FIELDS = {"path_slug": str, "path_digest": str, "offset": int, "read": str, "size_now": int, "bytes_sampled": int,
                   "partial_tail": int, "inputs": int, "assistant": int, "enqueue": int, "first_input_ts": str,
                   "prompt_seen": bool, "activity_seen": bool, "reason": str, "error": str, "taken_at": NUM, "armed_at": NUM,
                   "generation": int, "session": str}


def _allowed(src, fields):
    """The listed keys of `src` whose value is None or exactly the listed type (so a bool is never an int, and 0, False and None
    stay apart); anything unlisted, mistyped or a string over 200 characters is left out."""
    out = {}
    for k, t in fields.items():
        v = src.get(k)
        if k in src and (v is None or type(v) in (t if isinstance(t, tuple) else (t,))) and not (isinstance(v, str) and len(v) > 200):
            out[k] = v
    return out


def _alarm(meta):
    """G11: a wake_not_submitted event's own fields and its alarm-time snapshot, from the allowlists above; None for any other event.
    Nothing else in meta is served, and a missing snapshot stays missing."""
    if not isinstance(meta, dict) or meta.get("event") != "wake_not_submitted":
        return None
    out = _allowed(meta, ALARM_FIELDS)
    if isinstance(meta.get("snapshot"), dict):
        out["snapshot"] = _allowed(meta["snapshot"], SNAPSHOT_FIELDS)
    return out


def _compact(ev, alarms=False):
    out = {k: ev.get(k) for k in ("id", "seq", "ts", "turn", "arc", "from", "to", "kind", "subject", "body", "refs")}
    if alarms and (alarm := _alarm(ev.get("meta"))) is not None:
        out["alarm"] = alarm
    # oc#111 item 4: a subject that is the body's own first line (derived as db.py:84 derives it) is sent once, not
    # twice. A label the caller set (an approval ask's, oc#53) differs from the body and stays.
    body = out["body"] or ""
    if not out["subject"] or out["subject"] == next((ln.strip().lstrip("#").strip() for ln in body.split("\n")
                                                     if ln.strip()), "")[:200]:
        del out["subject"]
    if ev.get("attachments"):
        out["attachments"] = ev["attachments"]    # The owner's files: each a local `path` the chair Reads (room/attachments.py)
    return out


def _page(evs, limit, alarms=False):
    """Up to `limit` whole events, oldest first, while the page stays under READ_BYTES (oc#111 item 4). The first is
    always taken, however big: a body is never cut, since no tool serves the rest of one."""
    page, size = [], 0
    for ev in evs[:limit]:
        out = _compact(ev, alarms)
        size += len(json.dumps(out))
        if page and size > READ_BYTES:
            break
        page.append(out)
    return page


def window(a, name):
    since, limit = a.get("since", 0), a.get("limit", 50)
    if not isinstance(since, int) or since < 0 or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ToolError(f"{name}: since must be an integer >= 0 and limit 1..200")
    return since, limit


def log_page(store, a, arc=None):
    """The stream by seq, for a chair (`arc` None: every arc) or a guest (its own arc, oc#229). A seq is a cursor of ONE boot
    (store.py: it restarts at 0 and replays the log, then the relay, at every boot), so a `since` from another boot pages
    unrelated events (oc room:7357: `since=7322` served relay files from 9-14). The cursor goes out with its boot_id, and a
    `since` must come back with it."""
    since, limit = window(a, "log")
    boot = _opt_str(a, "boot", "log")
    if since and boot != store.boot_id:
        was = f"cursor from boot {boot}" if boot else "since without boot"
        raise ToolError(f"log: {was}, room is now {store.boot_id}: that cursor means nothing here. since=0 "
                        f"starts at this boot's oldest event, so narrow with q, from or kind, then page with "
                        f"since=<cursor> and boot={store.boot_id}; a page can be empty with more=true, so keep paging")
    if not any(k in a for k in ("since", "from", "kind", "q")):
        return _log_tail(store, limit, arc, alarms=True)      # oc U7: a bare call is "what just happened", never the whole replay
    evs, scanned_to, scan_more = store.events_scan(
        since, limit=limit + 1, arc=arc, frm=_resolve(_opt_str(a, "from", "log")), kind=_opt_str(a, "kind", "log"),
        q=_opt_str(a, "q", "log"))
    page = _page(evs, limit, alarms=True)     # one past the limit, so a cut page is known rather than guessed
    if len(evs) > len(page):                  # the limit or the byte cap cut it: resume after the last match returned
        return {"boot_id": store.boot_id, "events": page, "cursor": page[-1]["seq"], "more": True}
    # Every match found is in the page. The scan's window is the whole read: its end is the cursor, the head read before the walk
    # when it reached the head, so an empty complete page skips nothing that lands during it. A partial scan may be empty.
    return {"boot_id": store.boot_id, "events": page, "cursor": scanned_to, "more": scan_more}


def _log_tail(store, limit, arc=None, alarms=False):
    """The newest `limit` events, oldest first. The byte cap trims the OLD end, so the freshest event always survives
    (a first-N cut would drop it). `cursor` is the newest seq: since=<cursor>&boot=<boot_id> pages forward as usual.
    `older` says earlier events exist; since=0 replays from the oldest, or narrow with q, from or kind."""
    end = store.seq                           # read BEFORE the walk: an empty tail may not skip what lands during it
    evs = store.events_before(end + 1, limit=limit + 1, arc=arc)
    older = len(evs) > limit
    evs = evs[-limit:]
    page, size = [], 0
    for ev in reversed(evs):
        out = _compact(ev, alarms)
        size += len(json.dumps(out))
        if page and size > READ_BYTES:
            break
        page.append(out)
    page.reverse()
    return {"boot_id": store.boot_id, "events": page, "cursor": page[-1]["seq"] if page else end,
            "more": False, "tail": True, "older": older or len(page) < len(evs),
            "oldest_seq": page[0]["seq"] if page else None}


def board_show(store, arc, a):
    """`board` op show: read only. The arc's board, the same fold the cockpit draws."""
    owner, last = _resolve(_opt_str(a, "owner", "board")), a.get("last", 0)
    if type(last) is not int or last < 0:
        raise ToolError(f"board: last must be an integer >= 0, got {last!r}")
    return board.show(board.build_board(board.events(store), store.roster), arc, owner, last)


_BOARD_ADD = threading.Lock()


def board_write(log, store, who, arc, a, generation=None, oc=False):
    """A board change, in the log (Phase 4 row 3), for a chair or a guest (oc#229): `who` is the verified principal. The
    rules are board.check's: a defer or skip without a home and a trigger is refused by name. `oc`: that chair holds OC on
    this arc, the only holder of a temp_blocker (P23-269 S3a); board.temp_rules judges the temp fields against the stored row.
    A guest's caller refuses them before it gets here."""
    op, key = a.get("op"), _opt_str(a, "key", "board")
    reads = [k for k in ("owner", "last", "arc") if k in a]
    if reads:
        raise ToolError(f"board: {', '.join(reads)} belong to show; {op} does not take them")
    wrong = [f for f in board.FIELDS + board.TEMP_FIELDS if f in a and not isinstance(a[f], str)]
    if wrong:
        # board.check drops a non-string field, so without this the item would be recorded WITHOUT it, silently.
        raise ToolError(f"board: {', '.join(wrong)} must be text")
    item = {f: a[f] for f in board.FIELDS + board.TEMP_FIELDS if f in a}
    try:
        if op == "add":
            if key:
                raise board.BoardError("add makes a new item: the room names its key")
            extra = board.temp_rules(op, item, None, who, oc)
            with _BOARD_ADD:      # the count and the append are one step: two adds from one chair never share a key (P37-3 F5)
                key = board.next_key(store, who)
                ev = board.record(log, store, who, arc, op, key, item, owner=who, generation=generation, **extra)
        else:
            # a key whose item lives in another arc is unknown here: this arc's chair never moves another project's item (P37-3 F4).
            # The item's arc is its project AS build_board folds it (the first event's, moved only by an authoritative add or import),
            # never any one event's: a local move an old write left on a foreign key must not make it ours (revw 856668, 856962).
            found = None
            if op in board.OPS and key:
                found = next((it for b in board.build_board(board.events(store))["boards"] for it in b["items"] if it["key"] == key), None)
                if found is None or found.get("project") != arc:
                    raise board.BoardError(f"{op}: unknown board key {key!r}")
            extra = board.temp_rules(op, item, found, who, oc)
            ev = board.record(log, store, who, arc, op, key, item, owner=who, generation=generation, **extra)
    except board.BoardError as e:
        raise ToolError(f"board: {e}") from e
    return {"id": ev["id"], "op": op, "key": key, **extra}


def _ask_item(item):
    """One ask item, returned canonical: 'D1: text', or 'D1: text\\n  options: a | b', the one extra line desk.parse_ask
    reads as buttons (P46-15 part 2). Options keep their order; fewer than two, an empty one or a repeat is refused by name."""
    head, _, extra = item.partition("\n")
    if not extra:
        return item
    tag = head.split(":", 1)[0]
    if not extra.startswith("  options:") or "\n" in extra:
        raise ToolError(f"ask: item {tag} may carry one extra line, '  options: a | b'; refused {extra[:60]!r}")
    options = [o.strip() for o in extra[len("  options:"):].split("|")]
    if len(options) < 2 or not all(options) or len(set(options)) < len(options):
        raise ToolError(f"ask: item {tag} options need at least two different, non-empty choices; refused {extra[:60]!r}")
    return f"{head}\n  options: {' | '.join(options)}"


def ask_items(a):
    """An ask's `items`, checked: a non-empty list of 'D1: text' or 'A1: text' lines, each with at most one `options:` line
    (`_ask_item`). A chair's ask and a guest's share it."""
    items = a.get("items")
    if not isinstance(items, list) or not items:
        raise ToolError("ask: items is empty")
    bad = [i for i in items if not (isinstance(i, str) and ITEM_RE.match("- " + i.partition("\n")[0]))]
    if bad:
        raise ToolError(f"ask: items must look like 'D1: text' or 'A1: text'; refused {bad[:3]}")
    return [_ask_item(i) for i in items]


def rows_view_checked(store, arc, a):
    """`rows`: the arguments checked, then `arc`'s note and change rows (ledger.rows_view). A chair's and a guest's."""
    pick, role, kind = a.get("chair"), a.get("role"), a.get("kind", "all")
    history, limit = a.get("history", False), a.get("limit", 20)
    if any(v is not None and not isinstance(v, str) for v in (pick, role)) or not isinstance(history, bool) \
            or not isinstance(limit, int) or isinstance(limit, bool):
        raise ToolError("rows: chair and role are strings, history a boolean, limit an integer")
    if kind not in ("all", "note", "change"):
        raise ToolError("rows: kind must be all, note or change")
    return ledger.rows_view(store, arc, pick, role, kind, history, limit)


def note_write(log, store, principal, mine, generation, arc, a, cap, roles=(), extra=None, oc=False):
    """oc#96: one note, as a system line (ledger.record). The rules are ledger.check's, under `cap`; supersedes and retire take
    only `mine`'s own notes. `principal` is the row's `from`; `extra` is stamped into its meta (a guest's marker). `oc`: the
    caller holds OC, the only holder who may flag denied calls for the owner (jake_needed), resolved all or none before the write."""
    try:
        meta, refs = ledger.check(a, cap)
        if "canon" in meta and not oc:       # the promotion cutoff hides every earlier ruling and the owner's word from the handoff view (P37-3 F3)
            raise ledger.LedgerError("canon marks an OC's promotion into canon; ask the arc's OC")
        if meta.get("supersedes"):
            ledger.owned(store, mine, arc, meta["supersedes"])
        if "jake_needed" in meta:
            if not oc:
                raise ledger.LedgerError("jake_needed is for an OC chair; ask the OC to flag the call")
            meta["jake_needed"] = approval_overrule.flag_targets(log, arc, meta["jake_needed"])
    except (ledger.LedgerError, ValueError) as e:
        raise ToolError(f"note: {e}") from None
    ev = ledger.record(log, store, principal, mine, generation, arc, dict(meta, **(extra or {})), refs, roles)
    return {"id": ev["id"], "note": "none" if meta.get("none") else "retired" if meta.get("retire") else "ruling"}


def roster_view(store):
    """(the roster rows the cockpit draws, the hidden ones with their reasons): a row seats.py hides (another arc's seat, a
    test chair, a quiet undeclared seat) is not a chair here either, so `status` and the tiles never disagree (cc1 room:8373)."""
    roster = list(store.roster or [])
    return ([{k: r.get(k) for k in ("chair", "arc", "status", "state", "activity", "presence", "generation", "unread",
                                    "handoff", "declared", "team", "team_label", "lead", "idle_busy", "idle_suspended")} for r in roster if not r.get("hidden")],
            [{"chair": r.get("chair"), "why": r.get("hidden_why")} for r in roster if r.get("hidden")])


class Room:
    """The tool surface. One instance per daemon; `chair` comes from the verified request."""

    TOOLS = {
        "phase": {"description": "Read the DB phase ledger (show/history, optional as-of cursor). show alone takes phase_id and/or item_id and returns just that phase or item with its evidence. Only the verified current OC on this room's arc may import, add_phase, remove_phase, renumber, add_item, update, hold, add_milestone, close_milestone, cutover or render. An update takes item_id, set (any of name, description, acceptance, board_keys, phase_id, state, home, trigger), expected_row_version (the row's version from ledger_query, required, instead of expected_version) and, when it changes acceptance or phase_id on a checked or deferred row, evidence_effect invalidate|keep; ledger_update is the same op for the reconcile lease. Moving a deferred row back to open (state open) keeps the deferral in history. Mutations require expected_version (update: expected_row_version), evidence (what you checked) and authority room refs: a message of the owner's, a note on this arc (mcp__room__note returns its id) or a goals or orders directive event, as [\"room:N\"]; a refusal names the current version. request_id is optional: the room makes one and echoes it, and a given one dedupes a retry. Required per op. add_phase: phase_id (top level or inside fields), fields {name, description optional}. add_item: phase_id, item_id P<phase>-N, fields {name, description, acceptance, board_keys like orch#380}. update: item_id, set, expected_row_version. hold: phase_id, held. add_milestone: phase_id (the start: an existing phase after the newest milestone's start), fields {name}; the first milestone op writes out the implicit open Milestone 1 (id 1, from phase 0) and the answer echoes the whole stored list; a milestone owns the phases from its start to the next one's. close_milestone: milestone (its id), closed true|false; a closed milestone stays selectable and is never the default. remove_phase: phase_id (an empty, unheld phase only). renumber: phase_id, new_phase_id (an empty, unheld phase moved to a free number; items never move with it). cutover: dispositions. An evidence_effect that does not apply is ignored and echoed as not applied. A ledger with no phases and no rulings is cut over by its first write. Until the one cutover op is done an uncut ledger refuses every phase write but the cutover (import and render are outside that rule). The cutover (dispositions: [{phase_id, action}], [] when no status changes) names exactly each phase whose status the rows change: one the rows pass that no legacy ruling did takes pass|hold; one a legacy ruling passed that the rows do not (open or no rows) takes reopen|hold. After it a phase passes by itself, as a system pass row, when it has rows and every one is checked or deferred and it is not held, and an edit that breaks that reopens it with a system row; hold (phase_id, held true|false) keeps a phase open. API.passed contains effective current passes only. The old amend, check, defer, undefer, pass and reopen ops have ended and refuse by name. Import names a reviewed scratch manifest and hash; rendering names a DB version.",
                  "properties": {"op": {"type": "string", "enum": ["show", "history", "import", "add_phase", "remove_phase", "renumber", "add_item", "update", "hold", "cutover", "render",
                                                                        "add_milestone", "close_milestone"]},
                                 "new_phase_id": {"type": "integer"}, "milestone": {"type": "integer"}, "closed": {"type": "boolean"},
                                 "cursor": {"type": "integer"}, "phase_id": {"type": "integer"},
                                 "item_id": {"type": "string"}, "fields": {"type": "object"}, "set": {"type": "object"},
                                 "evidence_effect": {"type": "string", "enum": ["invalidate", "keep"]},
                                 "expected_row_version": {"type": "integer"}, "held": {"type": "boolean"},
                                 "dispositions": {"type": "array", "items": {"type": "object"}},
                                 "expected_version": {"type": "integer"}, "request_id": {"type": "string"},
                                 "authority": {"type": "array", "items": {"type": "string"}},
                                 "evidence": {"type": "string"}, "home": {"type": "string"}, "trigger": {"type": "string"},
                                 "manifest": {"type": "string"}, "manifest_sha256": {"type": "string"}, "version": {"type": "integer"}},
                  "required": ["op"]},
        "push": {"description": "Submit one immutable commit to a GitHub repo's main (fast-forward only) through the protected broker. Optional ref: an enrolled branch such as refs/heads/site, which then needs expect, {head: <40-hex>} (the branch must be exactly there) or {absent: true} (the branch must not exist yet); the update is compare-and-swap and never a rewrite. Current commits behavior and Git Push required. With no live grant for this room the broker asks the owner on Telegram and the push is refused until they tap; resubmit after. A durable pending attempt is not push success; completion arrives in broker mirrors. Nothing falls back to a direct push.",
                 "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}, "commit_oid": {"type": "string"},
                                "ref": {"type": "string"}, "expect": {"type": "object"}},
                 "required": ["owner", "repo", "commit_oid"]},
        "remote": {"description": "Read a GitHub repo's remote head through the protected broker, on its own key: no grant, no Telegram tap, never "
                                  "the owner's ssh agent. op head, for this room's repo and ref: a full name such as refs/heads/main (default refs/heads/main), or an enrolled branch. Answers: head with "
                                  "oid, absent (the ref is not on the remote), or failed with a reason; a failed read is never absent. Changes "
                                  "nothing, so a retry is safe. op status, with no other argument: this room's own push standing, read-only, from the "
                                  "push client's cache and the room's store, no broker call: {state, age_s (the broker poll's age), data: {grant (destination, "
                                  "approved_utc, expires_utc) or null, pending[]}, asks, attempts[], omitted}. Each attempt: attempt_id, state (the broker's status), "
                                  "meaning (pushed only for accepted/up-to-date; waiting; grant decision; not pushed), reason, destination, commit_oid, age_s; "
                                  "a pending attempt is not complete. attempts[] is newest first and always retains every waiting attempt, filling any remaining budget (20 in all) with decided ones; "
                                  "omitted counts the decided attempts that cut left out (0 when none). Head needs owner and repo. Head needs a current commits behavior and Git Push; status needs only a current seated chair of this room.",
                   "properties": {"owner": {"type": "string"}, "repo": {"type": "string"}, "op": {"type": "string", "enum": ["head", "status"]},
                                  "ref": {"type": "string"}},
                   "required": ["op"]},
        "say": {"description": "Send a message. to: room | jake | @ROLE (the room resolves it; refused if it reaches "
                               "nobody but you) | huddle (the owner and the chairs they ticked, minus you; a non-member is refused) "
                               "| a chair or relay instance | phone (the owner's Telegram chat; an OC only, alone) | desktop (a Windows toast on the owner's desktop; an OC only, alone; refused while the frame is not polling). "
                               f"A local chair or live guest also accepts name@{config.ROOM_TAG}; one name@<another room's tag> alone is "
                               "queued as a letter through the switchboard (never delivered on the echo); @ROLE@tag is refused. "
                               "A say to jake is refused as a routine wrap-up (SOP #1: your turn-end reply already shows in his "
                               "Conversation pane) unless it cites a message of his to you in refs, or carries alert=true (an urgent "
                               "alert; to jake only). A decision goes through ask.",
                "properties": {"to": {"type": ["string", "array"]}, "body": {"type": "string"},
                               "kind": {"type": "string", "enum": list(SAY_KINDS)},
                               "refs": {"type": "array", "items": {"type": "string"}},
                               "alert": {"type": "boolean"},
                               "command_id": {"type": "string"}},
                "required": ["to", "body"]},
        "ask": {"description": "Ask for a decision. items: lines like 'D1: text' or 'A1: text'; an item may add one line "
                               "'\\n  options: a | b' (two or more different choices), which the Desk shows as buttons. "
                               f"Local direct addresses accept name@{config.ROOM_TAG}; qualified roles/foreign tags refuse. "
                               "A decision ask to jake is renumbered on his Desk; the return's tags are the ones to answer by. "
                               "steward_class (git, seating, conflict or broker), on an ask to jake that falls in the Steward's mandate, "
                               "also tells the Steward; an ask without it stays the owner's alone.",
                "properties": {"to": {"type": ["string", "array"]},
                               "items": {"type": "array", "items": {"type": "string"}},
                               "refs": {"type": "array", "items": {"type": "string"}},
                               "steward_class": {"type": "string", "enum": list(steward_link.CLASSES)}},
                "required": ["to", "items"]},
        "answer": {"description": "Answer an ask by its id (room:N). The first answer closes it; a later one is refused. "
                                  "tag (D1, A2) answers one item of it instead. disposition withdrawn removes any open ask "
                                  "(the reason as body; oc is told). Your OWN ask you may only withdraw, except as below. An "
                                  "ask to jake is the owner's: a current OC or DESK holder may close a decision ask for the owner, its "
                                  "own included (done, answered or deferred, the reason as body), never an approval ask.",
                   "properties": {"ref": {"type": "string"}, "tag": {"type": "string"},
                                  "disposition": {"type": "string", "enum": list(DISPOSITIONS)},
                                  "body": {"type": "string"}},
                   "required": ["ref", "disposition"]},
        "inbox": {"description": "Your UNREAD messages, relay mail included, oldest first. Each call returns the next "
                                 "page and marks it read. A page ends at whole messages near 16 KB; `more` says "
                                 "whether more are waiting. A subject that repeats the body's first line is left out. "
                                 "For history, use log.",
                  "properties": {"limit": {"type": "integer"}}, "required": []},
        "anchor": {"description": "OC only: the current universal docs (the machine config's list) and operative project canon sources in this tool "
                                  "result, as the anchor card where its sources are unchanged and whole where a source "
                                  "changed, is unapplied, or this is every third anchor (index plus all five subject bodies). "
                                  "Each doc says card or full, its current SHA256 and "
                                  "whether it changed since your boot manifest. A changed doc is served, not refused. "
                                  "`manual` is your instruction-manual list (P57-3), whole and current, with the entries file's "
                                  "sha256 in its heading; read it too and name it in your report.",
                   # A full (third) anchor is ~66 KB; Claude Code spills a tool result past its default size to a file the OC
                   # cannot read (orch#109, measured with a stub MCP, room:620944). 200000 returned it inline and whole.
                   "meta": {"anthropic/maxResultSizeChars": 200000},
                   "properties": {}, "required": []},
        "log": {"description": "Read the room's stream. Filters: since, from, kind, q, limit. With NONE of since, from, "
                               "kind or q you get the NEWEST page (tail: true, `older` says earlier events exist). The "
                               "result's cursor is a "
                               "seq of THIS boot (boot_id): to page on, pass since=<cursor> AND boot=<boot_id>. A "
                               "cursor from another boot is refused, since seq restarts at every boot. since=0 starts "
                               "at this boot's OLDEST event (the whole log is replayed first): narrow with q, from or "
                               "kind rather than paging up from there. A call examines a bounded stretch of the log, so "
                               "a page can be EMPTY with more=true: keep paging with the cursor. A page ends at whole "
                               "events near 16 KB; `more` says there is a next page.",
                "properties": {"since": {"type": "integer"}, "boot": {"type": "string"}, "from": {"type": "string"},
                               "kind": {"type": "string"}, "q": {"type": "string"},
                               "limit": {"type": "integer"}}, "required": []},
        "status": {"description": "The roster: who is seated, busy or idle, and their backlog. db=true adds a one-shot, "
                                  "read-only measurement of the room's log (counts, payload bytes and rowid/ts range per event "
                                  "name and kind, file and WAL sizes): a scan under a deadline, one at a time, cached for 5 minutes. "
                                  "mem=true adds a one-shot, read-only sizing of this process's retained memory (bytes per index "
                                  "key and per meta.event, the Store's arrays, each fold, a gc census, the unattributed rest); "
                                  "aggregates only, a few seconds of CPU, ask rarely. "
                                  "threads=true adds this process's live threads: name, native_id and daemon flag only, so a "
                                  "per-thread CPU reading can be joined by native_id. "
                                  "desk=true adds the Desk fold's shadow tally (desk_fold, desk_shadow), their two error lines, "
                                  "and now and cursor to bind the sample; counters only, no ask text. "
                                  "idle=true adds the idle watch's cached complete scan: first blocker, continuous eligibility "
                                  "timer and stop claim (acceptance is not a proven asynchronous stop). No policy evaluation.",
                   "properties": {"db": {"type": "boolean"}, "mem": {"type": "boolean"}, "threads": {"type": "boolean"},
                                  "desk": {"type": "boolean"}, "idle": {"type": "boolean"}},
                   "required": []},
        "memory_roots": {"description": "On-demand stage-1 sizing of fixed daemon data roots. Aggregates only, "
                                        "5 seconds/250000 edges and objects, short nonblocking owner locks. "
                                        "Lower bounds with first-root attribution; overlaps Store accounting. "
                                        "JSON values excluded. No status/mem, GC or historical residual reconciliation.",
                         "properties": {}, "required": []},
        "board": {"description": "The project board, in the room log. op: add (lede, summary) | done | defer | "
                                 "skip (both need home and trigger) | claim | verify, each naming the item's key but add; "
                                 "or show, which only reads: your arc's board by section (owner, last, arc optional). "
                                 "temp_path (an outside path this item leaves; the OC's temp_blocker says why) keeps done and skip refused while it exists.",
                  "properties": {"op": {"type": "string", "enum": [*board.OPS, "show"]}, "key": {"type": "string"},
                                 **{f: {"type": "string"} for f in board.FIELDS + board.TEMP_FIELDS},
                                 "owner": {"type": "string"}, "last": {"type": "integer"}, "arc": {"type": "string"}},
                  "required": ["op"]},
        "title": {"description": "Set your OWN chair's title: one line, at most 120 characters; \"\" clears it. It is the "
                                 "chair's, so your successor inherits it. Returns the stored value.",
                  "properties": {"title": {"type": "string"}}, "required": ["title"]},
        "wrap": {"description": "Only for a predecessor holding a handoff lease: end the lease. Your credential stops "
                                "working and your process is stopped.",
                 "properties": {}, "required": []},
        "review": {"description": "Record a review request or its result (oc#72). op request: review_id, subject, paths "
                                  "[{path, sha}] (the sha256 of the bytes to be reviewed), reviewer/model optional; each "
                                  "path is then DUE. op result: the same review_id, status pass|object|declined, and the "
                                  "paths [{path, sha}] it covers, each one the request named; ref optional (room:N). "
                                  "op due (only op): read-only, the due rows for your arc (seat is the requester, "
                                  "request the request's room id).",
                   "properties": {"op": {"type": "string", "enum": ["due", "request", "result"]},
                                  "review_id": {"type": "string"}, "subject": {"type": "string"},
                                  "paths": {"type": "array", "items": {"type": "object"}},
                                  "status": {"type": "string", "enum": ["pass", "object", "declined"]},
                                  "reviewer": {"type": "string"}, "model": {"type": "string"},
                                  "ref": {"type": "string"}},
                   "required": ["op"]},
        "fable":{"description": "QCA only (oc#186, oc#188): decide the Fable review queue; the room runs the reviewer, never "
                                 "a chair. op list: the code and canon main's moves changed that no review or decline of its "
                                 "current bytes discharges, each with sha, seat (its author) and decided (an open decision's id). op "
                                 "approve: path and sha as list shows them, and optionally focus (one line, at most 300 "
                                 "characters, for the reviewer); the room reviews those bytes headless and says the review "
                                 "to you and the author. op decline: path, sha and reason; the room records it. A failure, "
                                 "or bytes that moved, comes back to you and OC uncredited. op read: path and sha of a "
                                 "credited review; the room serves its whole text (48 KiB at most) to rule from.",
                  "properties": {"op": {"type": "string", "enum": ["list", "read", *fable.OPS]}, "path": {"type": "string"},
                                 "sha": {"type": "string"}, "reason": {"type": "string"}, "focus": {"type": "string"}},
                  "required": ["op"]},
        "memory": {"description": "Seats' memories go through the room (oc#190); no chair writes the memory folder. op "
                                  "propose (any chair): name (lowercase slug, the file <name>.md), description (one line), "
                                  "type user|feedback|project|reference, body, index (its MEMORY.md line, "
                                  "`- [Title](<name>.md) — hook`), replaces (the same name, to overwrite that file). The "
                                  "room checks it, pins the file's bytes and says it to OC. op rule (OC only): id, verdict "
                                  "accept|reject, why. op write (DESK only, not OC): id; the room writes the accepted "
                                  "bytes and the index line, and reads both back. A file written without its line is "
                                  "partial; write it again and only the line is written. op list: every proposal and its "
                                  "state.",
                   "properties": {"op": {"type": "string", "enum": ["propose", "rule", "write", "list"]},
                                  "id": {"type": "string"}, "verdict": {"type": "string", "enum": ["accept", "reject"]},
                                  "why": {"type": "string"},
                                  **{f: {"type": "string"} for f in memory.FIELDS}},
                   "required": ["op"]},
        "seat": {"description": "Change the room's seats, live, no restart (oc#50). A Team Lead (LEAD) holding a team may add, start, stop "
                                "and recover ENG seats of its OWN team and arc (an add joins its team and takes neither models nor arc; "
                                "no force stop, no cancel_handoff, nothing else). Otherwise only an OC chair's tool, and only seats "
                                "whose roles are ENG, QCA, REV, DESK or VAL; never OC, never your own seat, and the room keeps "
                                "one OC. op add: vendor, roles, tree own|project; vendor may be left out when the primary "
                                "role has a room.toml new_seat default, which also gives the model when models is left "
                                "out and the vendor is the default's; name is optional and the room assigns "
                                "the primary role's bare stem when it is not a registered or reserved name, otherwise the "
                                "lowest free suffix from 2 (own: the seat's own "
                                "work folder; project: the repo), models {vendor: model id} optional (oc#40: each id "
                                "must be in the room's catalog; none gives the role's or the vendor's default). op remove: name, "
                                "optional exact observed generation (releases a dead occupant on PROOF its process is gone, "
                                "with no spawn, then removes) "
                                "(a vacant seat only; a name that is no seat but a declared relay participant is hidden "
                                "from the roster and refused as a say/ask recipient, its declaration and history kept, "
                                "an unknown name is 404). op restore: name of such a removed relay participant "
                                "(a declaration refresh or an add never lifts it). A name that is a guest: remove unseats it (its "
                                "credential stops, the name stays) and restore seats it again under the same name with a new "
                                "token, for the owner's join prompt; a revoked guest is never restored, and the guest tool's op revoke burns a name for good, an unseated one too (P46-38). op roles: name and its whole new roles list; the first is the seat's "
                                "primary role, which its display label shows, so keep the order unless you mean to change "
                                "it (oc#180). op models: name and its "
                                "whole new models table {vendor: model id} (replaced, not merged; an occupied seat is fine, "
                                "and it takes effect at the seat's next spawn). op start: name of a vacant existing "
                                "managed seat; launches a fresh generation. op stop: name, exact observed generation, "
                                "optional force bool; default refuses busy/in-flight/approval-pending, force may stop "
                                "those but never a handoff or another generation. op busy: name, generation and busy bool; "
                                "LEAD marks its own team's ENG seat exempt from idle timeout, OC may manage the mark on its arc; "
                                "busy=false clears it. This does not change vendor state. op recover: name, exact observed generation, "
                                "action fresh|resume (oc#218); releases a seat only on PROOF its process is gone (never on "
                                "silence or state), then starts it; a refusal names why. op cancel_handoff: name; withdraws that seat's handoff request that has not activated, else stops its "
                                "unactivated candidate; with neither it is a 409, and it never closes a lease. Stop is asynchronous; remove waits "
                                "until vacancy is proved. op permission: an OC may grant or revoke any sealed permission "
                                "on another seat, never its own. A role's default permissions are seeded when a seat "
                                "gains the role and taken off when it loses it, and stay revocable per seat. op mods: "
                                "name and mods true|false; launches a Claude seat with the room-receipts mod at its next "
                                "spawn (off by default; a running occupant is unchanged). op mail: name and mail "
                                "hook|native; how the seat's mail arrives at its NEXT launch (native needs a Claude seat "
                                "with mods on; a running occupant keeps the mode it launched with). op stream: name and "
                                "stream true|false; runs a Claude seat as a daemon-owned stream-json process, not a pane "
                                "(Wake C); off by default, and live at the next room restart. op rename: name and to; "
                                "gives a vacant seat that was never started a new name, keeping every other field "
                                "(refused by name for any other seat; not an OC's own or OC-role seat). op team: name and "
                                "team (a team id, or null to take the seat off its team); add also takes team. Only an "
                                "ENG or LEAD seat is on a team, on its own arc, one LEAD per team.",
                 "properties": {"op": {"type": "string", "enum": ["add", "remove", "restore", "roles", "models", "start", "stop", "recover", "cancel_handoff", "permission", "mods", "mail", "stream", "rename", "team", "busy"]},
                                "name": {"type": "string"}, "to": {"type": "string"},
                                "generation": {"type": "integer"},
                                "action": {"type": "string", "enum": ["fresh", "resume"]},
                                "force": {"type": "boolean"},
                                "busy": {"type": "boolean"},
                                "vendor": {"type": "string", "enum": list(models.vendors())},   # registered (oc#40)
                                "roles": {"type": "array", "items": {"type": "string"}},
                                "tree": {"type": "string", "enum": list(seatreg.TREES)},
                                "models": {"type": "object"},
                                "permission": {"type": "string"}, "enabled": {"type": "boolean"}, "mods": {"type": "boolean"}, "stream": {"type": "boolean"},
                                "mail": {"type": "string", "enum": list(roomconfig.MAILS)},
                                "team": {"type": ["string", "null"]}},
                 "required": ["op"]},
        "team": {"description": "OC only (P51): the room's team record, on your own arc. A team is a label, an assignment and an "
                                "optional orch_ref (a room ref), and its arc is fixed when it is made; who is on it is each seat's own "
                                "team (the seat tool's op team, or team on an add), and `@team_<id>` reaches them. op create: team "
                                "(an id: lowercase, at most 16), label, assignment, orch_ref optional. op update: team and any of "
                                "label, assignment, orch_ref; the arc never changes. op remove: team; refused while any seat is on "
                                "it. op show: team, or nothing for every team on your arc. The answer is the stored record and its "
                                "members.",
                 "properties": {"op": {"type": "string", "enum": list(seatreg.TEAM_OPS)}, "team": {"type": "string"},
                                "label": {"type": "string"}, "assignment": {"type": "string"},
                                "orch_ref": {"type": ["string", "null"]}},
                 "required": ["op"]},
        "hours": {"description": "OC only (P54-3d slice 1): the Claude hours audit, read-only, on your own arc. op audit: the daemon "
                                 "reads the chairs' Claude transcripts (turn_duration lines only: no message content is parsed or "
                                 "kept) against the room's forward-credited turns and returns counts and sums: the sessions found "
                                 "and missing, turns and hours per chair and ET day, repeats dropped, fallback-keyed turns, "
                                 "and an audit_id (a digest of the eligible turns, the forward uuids skipped and the cut). Figures "
                                 "are OBSERVED TRANSCRIPT TURN TIME counted on the ET day each turn ENDED; they may include "
                                 "duplicates when fallback_keyed is above 0 and are not an exact chair-day total; a missing file "
                                 "or chair is a gap, never zero. cut (an ISO "
                                 "instant, default now minus 5 minutes, or the cut an unfinished scan began under) is echoed; a turn "
                                 "after it belongs to the forward path. "
                                 "detail true lists each session. max_seconds (1-300, default 30) is checked between files, so a call can "
                                 "run past it while one file reads: when it is spent "
                                 "or a file will not read, the answer is complete false, labelled PARTIAL, with no audit_id; call "
                                 "again and it carries on, because each complete, stable file read is saved (turn fields only, no content) in one "
                                 "derived cache file that is rebuilt if missing or unusable. scan.cache_hits, files_read, "
                                 "bytes_read and read_seconds say how it went. A session whose file is not at its chair's seated folder "
                                 "is looked for by exact file name in the immediate folders under the projects root (a listing, no file "
                                 "opened); one found is read and reported relocated, and one not found is absent at known paths, other "
                                 "locations unknown, dated by the room's first record naming it. forward lists the room's claude_turn "
                                 "rows per chair and ET day (rows emitted, not proven card credit). Nothing is credited and the log is not written. "
                                 "op codex (P54-3e) reads only the log: the Codex turn rows in the card's own terms (credited, "
                                 "dropped by reason, finished with no valid duration, started and never finished) beside the "
                                 "card's stored Codex hours; detail true adds the per-day table; it takes no cut or max_seconds. "
                                 "op seated (P54-3 step 0) is a read-only measurement of seated minus idle from the whole room log, on "
                                 "its own read-only connection under a deadline: per vendor and ET day, seated, active and idle hours; "
                                 "per-signal coverage; each chair's wake-only runs; the sensitivity to the window T (t_minutes, default "
                                 "5; shown at 2, 5, 10, 15 and 30), to the full duration of Codex turns, and to the claude_turn rows "
                                 "from 12-11. quiet_from and quiet_to (ISO instants) add that window's active hours per T. max_seconds "
                                 "(1-300, default 60) bounds the scan; an unfinished scan says complete false. Nothing is credited or stored.",
                  "properties": {"op": {"type": "string", "enum": ["audit", "codex", "seated"]}, "cut": {"type": "string"}, "detail": {"type": "boolean"},
                                 "max_seconds": {"type": "integer"}, "t_minutes": {"type": "integer"},
                                 "quiet_from": {"type": "string"}, "quiet_to": {"type": "string"}},
                  "required": ["op"]},
        "claims": {"description": "OC only (P55-21): a chair's unresolved batch claims, on your own arc. An open claim blocks that chair's new "
                                  "batches, across generations, until its bound answer settles it or a recorded decision releases it. op list: "
                                  "chair; one row per open claim: batch_id, claim_id, stage, bound, age_s and the mail ids. op release: chair, "
                                  "batch_id and decision, a room:N ref on this arc to a note of yours or to a say or answer from the owner; releases exactly that one "
                                  "open claim, so its ids wait again and the next batch offers them fresh. Look at the row first: a bound "
                                  "attempt may still answer and replay the same ids. decided_by is you, from the room's own check, never an "
                                  "argument. The answer is released true with the batch_released event id, or the refusal by name. No sweep.",
                   "properties": {"op": {"type": "string", "enum": ["list", "release"]}, "chair": {"type": "string"},
                                  "batch_id": {"type": "string"}, "decision": {"type": "string"}},
                   "required": ["op", "chair"]},
        "vendor": {"description": "OC only, the current occupant (P11-14, Codex): vendor CLI updates. op check: pinned/installed "
                                  "version, npm's latest (or unknown) and the registered candidates. op register: version "
                                  "(a side install under the machine config's codex_home) -> a candidate id. op update: candidate "
                                  "(an id) files ONE rollout job: preflight, the oc#217 probe, a canary seat, then batches "
                                  "(DESK alone, OC last) through the room's handoff lifecycle; it stops on any failure. op "
                                  "status: the job. Nothing here installs a binary.",
                   "properties": {"op": {"type": "string", "enum": ["check", "register", "update", "status"]},
                                  "version": {"type": "string"}, "candidate": {"type": "string"}},
                   "required": ["op"]},
        "worktree": {"description": "DESK only (oc#148): bind a builder worktree to the chair that builds in it, so a diff-line "
                                    "comment the owner writes reaches that chair. op root: this room's worktrees root; cut every "
                                    "worktree directly under it (an unmarked room's is <project>/_scratch/wt, a marked room's is the "
                                    "sibling <project>-wt) and call root before you cut. op bind: path (the Project map's Git tab key "
                                    "for that worktree, e.g. _scratch/wt/x under an unmarked root or its absolute path under a "
                                    "sibling, or relative to the repo, e.g. ../<project>-wt/x) and chair; call it right after you "
                                    "cut the worktree. A worktree not directly under the root is refused, naming the root. op "
                                    "unbind: path. op list: every worktree with a live binding. A path git does not list "
                                    "and the main checkout are refused, and a worktree removed and cut again at the same "
                                    "path is unbound until you bind it again.",
                     "properties": {"op": {"type": "string", "enum": ["bind", "unbind", "list", "root"]},
                                    "path": {"type": "string"}, "chair": {"type": "string"}},
                     "required": ["op"]},
        "list": {"description": "Hand the owner a titled, numbered list in their cockpit's Lists tab (oc#177): each item a bold lede, "
                                "an optional description and up to 6 link buttons. A link's url is an http/https address "
                                "OR a local file or folder (a drive path C:\\...); local ones open for the owner in Explorer or "
                                "their default document app, anything that is not a document is only shown in Explorer. URLs "
                                "and drive paths written in the lede or description become links too. op publish: title and "
                                "items [{lede, description, links: [{label, url}], key}] (link + link_label still work "
                                "for one button), and an id to replace one of your own "
                                "open lists in this arc (OC may replace any); without an id it makes a new list and "
                                "returns its id. Each item's key is yours (unique in the list) or minted and returned; "
                                "the owner's complete/defer/dismiss marks follow the key, so a republish keeps a mark only for a key "
                                "it still holds. op close: id. op show: the arc's open lists with each item's key and "
                                "state (complete|defer|dismiss|open) and, once marked, its marked_at time, or one list by id. The arc is always yours.",
                 "properties": {"op": {"type": "string", "enum": ["publish", "close", "show"]},
                                "id": {"type": "string"}, "title": {"type": "string"},
                                "items": {"type": "array", "items": {"type": "object"}}},
                 "required": ["op"]},
        "cmds": {"description": "Hand the owner commands to run in their own terminal, in the cockpit's Commands tab (P23-80): each "
                                "command shows exactly as you wrote it with its own Copy button, and a batch has Copy all. The "
                                "room never runs them. The arc's OC only. op post: title and items [{text, label}], a single "
                                "command is a batch of one; text is kept byte for byte (tabs, newlines and trailing spaces "
                                "included), at most 4000 UTF-8 bytes, 20 commands, 30,000 bytes a batch. An id replaces one "
                                "active batch in this arc; without one it makes a new batch and returns its id. 10 batches can "
                                "be active, so the 11th post is refused by name until you clear one: nothing ages out. op clear: "
                                "id. op show: the arc's active batches. Never put a credential or token in a command: the text "
                                "is stored in the room log and served on the cockpit's tokenless read. The arc is always yours.",
                 "properties": {"op": {"type": "string", "enum": ["post", "clear", "show"]},
                                "id": {"type": "string"}, "title": {"type": "string"},
                                "items": {"type": "array", "items": {"type": "object"}}},
                 "required": ["op"]},
        "progress": {"description": "Show the owner a titled card of 1 to 10 progress rings in the cockpit's Progress tab (P36-32). The "
                                    "arc's OC only. op set: title and rings [{label, current, goal}]; current is a finite number "
                                    "of 0 or more and goal a finite number above 0, or 0 when current is 0 (an empty phase, drawn as a "
                                    "neutral ring); the card replaces the arc's current one. Each "
                                    "ring fills current / goal, shown as a whole-number percentage clamped to 0-100 (half up): a "
                                    "current over its goal shows 100 and the echo flags it `over`. op clear drops the card. op show "
                                    "reads it back with each ring's shown pct. The card is read-only for the owner. The arc is always yours.",
                     "properties": {"op": {"type": "string", "enum": ["set", "clear", "show"]},
                                    "title": {"type": "string"},
                                    "rings": {"type": "array", "items": {"type": "object"}}},
                     "required": ["op"]},
        "directive": {"description": "P22-3/4: the owner's Standing Orders and the OC's Current Goals, the two boards in the "
                                     "cockpit's right-hand pane that every OC generation's boot carries whole. op list is open to "
                                     "every chair (its own arc's boards); the writes below are the arc's OC only. board orders|goals. "
                                     "op add: text (<= 400 chars), optional key; a goal may take owner (the chair on that build path). "
                                     "op edit: key and text and/or owner. op remove: key. op done: key (a goal; it leaves your list and boot, and shows struck through on the owner's card until their Completed check removes it). "
                                     "op list: both boards, with the render's size against the bound. A write that would push the "
                                     "boot payload over the bound is refused with the size; remove or finish something first. "
                                     "The owner edits the same boards from the cockpit, and you are told when they do. The arc is always yours.",
                      "properties": {"op": {"type": "string", "enum": [*directives.OPS, "list"]},
                                     "board": {"type": "string", "enum": list(directives.BOARDS)},
                                     "key": {"type": "string"}, "text": {"type": "string"}, "owner": {"type": "string"}},
                      "required": ["op"]},
        "trash": {"description": "Recoverable delete, for a seat holding the Delete permission (no other grant): move one exact path from the room's "
                                 "project (main, or your own bound worktree) into the main checkout's trash/. The reply echoes "
                                 "both paths. .git, canon/ and room/ in main (open to a Delete holder), nested repos, live "
                                 "config files, the room's secrets and another chair's worktree are refused. A source outside the "
                                 "project under the Temp folder is staged only as TEMP/val-<hex> or "
                                 "TEMP/claude/<seg>/<session>/scratchpad/bt-<name>, and only when no link sits on or in it, nothing "
                                 "in it (or its whole scratchpad) was written in the last hour and the room holds no such session; "
                                 "the reply carries files, bytes, newest write and a recount. With prune=true "
                                 "instead of a source: count the regular files that have sat in trash/ over 30 days (a file's "
                                 "age is its mtime, stamped when it is moved in); a dry run only, execute=true is refused. "
                                 "Links, junctions and directories are never touched. Permanent deletion "
                                 "of trash/ entries is the owner's one answer: op=request (a Delete holder that is not the Desk asks "
                                 "its Desk) or op=empty (the Desk files it) with names, a list of trash/ entry names or \"all\". "
                                 "The owner approves on their Decision Desk or their phone; the receipt names what went and what did not. "
                                 "Standing cleanup: op=rule (the Desk) with folder (one exact project-relative folder), days, glob "
                                 "(a file-name pattern), every_h, cap_files, cap_bytes files a rule the owner approves once; it then runs on "
                                 "its cadence, a run over its cap deletes nothing, every receipt names the rule hash. op=revoke with "
                                 "id ends a rule. Never a .git, a link, a git-tracked file or the repo root.",
                  "properties": {"source": {"type": "string"}, "prune": {"type": "boolean"},
                                 "op": {"type": "string", "enum": ["request", "empty", "rule", "revoke"]},
                                 "id": {"type": "string"}, "folder": {"type": "string"}, "glob": {"type": "string"},
                                 "days": {"type": "integer"}, "every_h": {"type": "integer"},
                                 "cap_files": {"type": "integer"}, "cap_bytes": {"type": "integer"},
                                 "names": {"anyOf": [{"type": "string", "enum": ["all"]}, {"type": "array", "items": {"type": "string"}}]}},
                  "required": []},
        "screen": {"description": "OC only: read a successor's or predecessor's pane as text (its last ~4 KB, escapes cut: "
                                  "the words, not the layout), e.g. a candidate that has not booted. chair and its "
                                  "generation: a candidate or predecessor only, never a chair's current occupant. "
                                  "Read-only; never typed into.",
                   "properties": {"chair": {"type": "string"}, "generation": {"type": "integer"}},
                   "required": ["chair", "generation"]},
        "frame_windows": {"description": "List live TSaR frame windows and their exact HWND and URL targets.",
                          "properties": {}, "required": []},
        "frame_screenshot": {"description": "View one named TSaR frame window as a PNG image.",
                             "properties": {"target": {"type": "object"}}, "required": ["target"]},
        "frame_click": {"description": "Click WebView client coordinates in one named foreground TSaR frame window. Refused on a "
                                       "password or one-time-code field, or anything in an iframe. In the Steward room, why and "
                                       "ref (a message from the owner in this room's log) are required.",
                        "properties": {"target": {"type": "object"}, "x": {"type": "integer"},
                                       "y": {"type": "integer"}, "why": {"type": "string"}, "ref": {"type": "string"}},
                        "required": ["target", "x", "y"]},
        "frame_type": {"description": "Steward room only: type up to 500 printable characters into the focused text field of one "
                                      "named foreground TSaR frame window. Refused if the focus is not a plain text field, is a "
                                      "password or one-time-code field or sits in an iframe, or if one call's text contains the "
                                      "word that issues the owner's overrule (per call only: text assembled across calls is not "
                                      "checked, and assembling it is not permitted). why and ref (a message from the owner in this "
                                      "room's log) are required; the typed text is never logged, only its length.",
                       "properties": {"target": {"type": "object"}, "text": {"type": "string"}, "why": {"type": "string"},
                                      "ref": {"type": "string"}}, "required": ["target", "text", "why", "ref"]},
        "frame_key": {"description": "Steward room only: press Enter, Tab, Escape, Backspace or an arrow key in the focused text "
                                     "field of one named foreground TSaR frame window, with the same refusals and the same why "
                                     "and ref as frame_type. No chords.",
                      "properties": {"target": {"type": "object"}, "key": {"type": "string"}, "why": {"type": "string"},
                                     "ref": {"type": "string"}}, "required": ["target", "key", "why", "ref"]},
        "walk": {"description": "Walk your room's own site on a phone: a headless Chrome at a true 390x844 viewport (dpr 3, "
                                "touch, iPhone UA) on a fresh profile, never the owner's. Needs Browser. url: https on a host in "
                                "your room's walk list. steps, in order, each {op, ...}: goto{url}, click{sel}, type{sel, "
                                "text}, press{key: Enter|Tab|Escape|Backspace|Arrow*}, scroll{y | sel}, wait{ms | sel}, "
                                "read{sel, what: text|html|box}, shot{name, full?}. The walk stops at the first failed "
                                "step. Returns each step's result, the viewport, console errors, the screenshot paths "
                                "(_scratch/walk/<you>/) and every refusal: a page off the list, a non-public address, a "
                                "popup. Clicks are real: what a walk submits on a live site is your room OC's call. One walk "
                                f"per room at a time, at most {walk.TIMEOUT_S} s, {walk.MAX_STEPS} steps, {walk.MAX_SHOTS} shots.",
                 "properties": {"url": {"type": "string"}, "steps": {"type": "array", "items": {"type": "object"}},
                                "device": {"type": "string", "enum": list(walk.DEVICES)}},
                 "required": ["url"]},
        "handoff": {"description": "Hand YOUR chair to a successor. doc or next, one of them; an OC gives next, after a "
                                   "note this generation. doc: your handoff document, "
                                   "in your own work folder or in _scratch/handoff/ named <your chair>_*.md; "
                                   "a lifecycle order gives the exact <chair>_<full session id>.md name there. "
                                   "Older orders naming handoff_<session, 8>.md at the tree root still file. At most 8 KiB. next (at most "
                                   "1.5 KiB): your next steps, and the room renders a short document from its log (your notes this "
                                   "generation, the board rows you own or touched, pointers to the rest) into "
                                   "_scratch/handoff/<chair>_g<N>_room.md. The room "
                                   "reads it once, starts your successor when you are idle, and wraps you once the "
                                   "successor acks the document's sha to you. Returns {request, state}; asking again with "
                                   "the same document returns the same request. An OC's is first checked against its "
                                   "sources by a reviewer from the other vendor: it returns state reviewing, and it has "
                                   "filed only when the room says so to you. An OC's phase ledger should be reconciled "
                                   "before you hand off (ledger_unhomed kind=pending shows what is open); after the "
                                   "successor's exchange with you, your lease stays open to finish it, and the room "
                                   "will not wrap you until it is.",
                    "properties": {"doc": {"type": "string"}, "next": {"type": "string"}}, "required": []},
        "note": {"description": "Record ONE concise line the room's log can't hold (oc#96): ruling, an optional why, and "
                                "refs (at least one room:N or sha as evidence), or none: true for no material change. "
                                "Ruling and why together are at most 300 characters for an OC and 400 for any other "
                                "chair; a longer row is refused with the limit, never cut. canon: the commit sha, when "
                                "this note records an OC promotion of settled rulings into canon. supersedes: the room:N "
                                "notes this one replaces, each also in refs. retire: room:N notes to remove from the "
                                "views without a replacement (a tombstone; nothing is erased). supersedes and retire "
                                "take only your own chair's notes, any generation. jake_needed (OC only): approval ids of "
                                "denied calls in this arc that need the owner; only those show under Open on their Desk list. "
                                "A note is a record, not mail: it wakes nobody.",
                 "properties": {"ruling": {"type": "string"}, "why": {"type": "string"},
                                "refs": {"type": "array", "items": {"type": "string"}}, "none": {"type": "boolean"},
                                "canon": {"type": "string"}, "jake_needed": {"type": "array", "items": {"type": "string"}},
                                "supersedes": {"type": "array", "items": {"type": "string"}},
                                "retire": {"type": "array", "items": {"type": "string"}}},
                 "required": []},
        "change": {"description": "Record what you changed, as one concise line (oc#188), when you change it: line (at "
                                  "most 240 characters), tied to its work item (key, e.g. oc#177) and/or the files. No "
                                  "sha: the Desk joins the commit at landing (op land, DESK only: sha and the rows "
                                  "it landed). The per-landing changelog is rendered from these rows. op record wakes "
                                  "nobody; op land mails one advisory summary to the arc OC holders after the join. "
                                  "A repeat may repeat the advisory; a notice failure leaves the landing committed. "
                                  "op await (an OC or DESK holder, P37-12): landing (the landed event id), its sha, the ledger "
                                  "item, the boot (boot_id) that installed it, the observation owed and its trigger. It stops "
                                  "a handoff reconcile window listing exactly that landing; it is not a check, a defer or a "
                                  "pass, the item stays open, and a later landing of the key still shows. Named residual: the "
                                  "boot is proved by order only (newer than the landing), not by an installed sha.",
                   "properties": {"op": {"type": "string", "enum": ["record", "land", "await"]}, "line": {"type": "string"},
                                  "key": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}},
                                  "sha": {"type": "string"}, "rows": {"type": "array", "items": {"type": "string"}},
                                  "landing": {"type": "string"}, "item": {"type": "string"}, "boot": {"type": "string"},
                                  "observation": {"type": "string"}, "trigger": {"type": "string"}},
                   "required": []},
        "rows": {"description": "Read this arc's rows (oc#188), newest first: notes and change rows, never another arc's. "
                                "chair: one chair's rows across its generations; role: a cohort (ENG, QC, ...) across "
                                "chairs and generations, by the roles each row recorded (older rows recorded none). "
                                "kind: note, change or all. history: also the retired and superseded rows and the "
                                "tombstones, marked. limit at most 50; `more` counts the rest.",
                 "properties": {"chair": {"type": "string"}, "role": {"type": "string"},
                                "kind": {"type": "string", "enum": ["all", "note", "change"]},
                                "history": {"type": "boolean"}, "limit": {"type": "integer"}},
                 "required": []},
        "receipts": {"description": "Check a chair's usage receipts (the room-receipts mod) against its own transcript "
                                    "(P18-9 stage 2). Read-only, numbers only: per agent (main and each subagent) the "
                                    "requests and token sums from the receipts and from the transcript over the window "
                                    "from the first receipt to the last, the delta, the dropped count, and any source it "
                                    "could not read, named. chair: default yourself. session: default the newest one with "
                                    "receipts. limit: agents listed, at most 50.",
                     "properties": {"chair": {"type": "string"}, "session": {"type": "string"}, "limit": {"type": "integer"}},
                     "required": []},
        "mode": {"description": "The room's mode (P11-5): live, away or dormant. No argument reads it (also in `status`). "
                                "mode=<one>: an OC holder changes it, and the room records who. Away: the silence alarm "
                                "recurs every 30 minutes while the room is quiet. Dormant: no new wakes, silence alarms, "
                                "pages or queued Fable reviews; turns in flight finish, and the owner's own message puts the "
                                "room back to Live.",
                 "properties": {"mode": {"type": "string", "enum": ["live", "away", "dormant"]}}, "required": []},
        "guest": {"description": "OC only (oc#202): add or revoke an outside-app guest, or list them. op add: name (2-16 "
                                 "lowercase letters and digits). It answers the stored row, the token's fingerprint and "
                                 "\"guest ready\": the owner clicks Copy join prompt on the guest in Settings > Guests and pastes the "
                                 "prompt into the app session, whose tsar join tool claims it (no config edit). The token is "
                                 "written to state\\guests and shown nowhere. op revoke: name; the next call from the guest is refused and "
                                 "the name stays burned. op list: every guest with its unread count, last seen and wake. "
                                 "op wake: name and kind. codex_queue (with thread, the app's Codex thread UUID): the room "
                                 "queues one fixed line on that thread once per batch of unread mail, telling the app to call "
                                 "inbox; a queued row is not a read. claude_remote (with session, the guest's Claude Code "
                                 "session UUID, Remote Control on in its window): the room's helper knocks one fixed line into "
                                 "that session once per batch, telling it to call checkin, then inbox; a knock is not a read. "
                                 "self_armed: the app re-arms its own turns and the room never pushes (the default). none: no "
                                 "wake.",
                  "properties": {"op": {"type": "string", "enum": ["add", "revoke", "list", "wake"]}, "name": {"type": "string"},
                                 "kind": {"type": "string", "enum": list(guests_mod.WAKE_KINDS)}, "thread": {"type": "string"},
                                 "session": {"type": "string"}},
                  "required": ["op"]},
        "resource_watch": {"description": "The Steward room's current OC holder only (P36-15): the resource watch's readings now (TSaR working set, "
                                          "machine free RAM, each with the top 5 consumers across all processes). Reading sends nothing. probe true "
                                          "sends ONE real alert tagged PROBE (log event and phone line) and nothing else; it never fires on a read. "
                                          "check (with probe true only) names the check to probe: memory (the default) or disk (the largest tree's size).",
                           "properties": {"probe": {"type": "boolean"}, "check": {"type": "string"}}, "required": []},
        "tsartools": {"description": "Your instruction-manual list (P57-2): the TSaR tasks you do, each with when to use it, the exact call form, the role or "
                                     "permission it needs, what to refuse and where to escalate, cut for your roles, room and vendor from the manual's live entries "
                                     "(canon/manual/entries.jsonl). view: tools (the catalog, the default), sop (the procedure view) or quickref (the few rules "
                                     "that bite most); q: a substring of an entry id (IM-0018), task or when-to-use line. Read-only. An unreadable manual refuses by name.",
                       "properties": {"view": {"type": "string", "enum": list(manual.VIEWS)}, "q": {"type": "string"}}, "required": []},
        "rooms": {"description": "The Steward room's current OC holder only (P23-4): every registered room, one row each: id, port, state "
                                 "(up | stopped | not-listening | unknown | error), boot_id, code_ref, secret_fence, error, stopped, "
                                 "stopped_why (the six-check proof or its failure), and linked (all "
                                 "four link tokens present and paired; a broken pair is still listed, linked false). Listed is not "
                                 "linked, and linked is not reachable: only "
                                 "state up says the room answered. stopped requires all six live checks and says nothing about intent; "
                                 "a failed proof retains unknown/error or not-listening with stopped_why. not-listening alone is not proof. An "
                                 "unreadable registry is an error, never an empty list. No credential or enrollment data is returned. "
                                 "census (true) adds a read-only per-room roots verdict, N of M: MATCH or UNKNOWN with a named cause for every "
                                 "REGISTERED room, from each up, linked room's own state read; it names no room, is not a move clearance, "
                                 "and an unreadable or empty registry refuses.",
                  "properties": {"census": {"type": "boolean"}}, "required": []},
        "room_brief": {"description": "The Steward room's current OC holder only (P23-4): one linked room's brief (roster, OC, notes, "
                                      "board, phases, asks to the owner), a capped whitelist projection that names what it could not "
                                      "serve. The link's credential is held by the room, never shown.",
                       "properties": {"room": {"type": "string"}}, "required": ["room"]},
        "room_state": {"description": "The Steward room's current OC holder only (P23-4): one linked room's state (seats, seating, "
                                      "requests, failures, approvals by id and state), a capped whitelist projection that names "
                                      "what it does not serve yet.",
                       "properties": {"room": {"type": "string"}}, "required": ["room"]},
        "room_read": {"description": "The Steward room's current OC holder only (P23-4): read one linked room's own arc. kind log "
                                     "(params since, boot, from, kind, q, limit up to 50), rows (chair, role, kind, history, limit), "
                                     "board (owner, last), roster, push (limit: its push refusals and broker results), git (its worktrees, "
                                     "branches and dirty inventory, full oids; the first 30 and 100 only, so params worktree <path> or "
                                     "branch <name> reads that one entry past the cap) or desk (limit: the DESK's denied and escalated "
                                     "calls by class and rule), or handoff (exact request id, optional room_seat receipt_id: bindings, "
                                     "doc sha/size/retention availability, ack, exchange, recovery stage and alert evidence; never doc text), "
                                     "or live_threads (no params: the thread ids this room holds, ids only; complete false means not an inventory), "
                                     "or anchor (optional chair, default the OC: its newest accepted BOOT manifest as doc names, modes and "
                                     "sha256, no paths; boot evidence, not an OC re-anchor; unknown when there is no ack), "
                                     "or guests (no params: each guest's name, revoked, unseated (a revoke a reseat can undo), wake kind, joined, added_by and why its join did not "
                                     "arm a wake; never a token, thread or session; complete false means not an inventory). "
                                     "The answer is capped and scrubbed; what was cut is named.",
                      "properties": {"room": {"type": "string"}, "kind": {"type": "string", "enum": list(steward_export.READ_KINDS)},
                                     "params": {"type": "object"}}, "required": ["room", "kind"]},
        "room_say": {"description": "The Steward room's current OC holder only (P23-4): a message to one chair of a linked room, "
                                    "delivered as a native say from the steward room. The answer says logged, never read. Keep "
                                    "the returned receipt id: a retry with the same receipt_id and body answers the first outcome "
                                    "and never sends twice; a changed message under one id is refused.",
                     "properties": {"room": {"type": "string"}, "to": {"type": "string"}, "body": {"type": "string"},
                                    "receipt_id": {"type": "string"}}, "required": ["room", "to", "body"]},
        "room_seat": {"description": "The Steward room's current OC holder only (orch#135): ask a linked room to start or recover the "
                                     "seat holding a required role (OC, DESK or VAL). The room's own checks decide: a vacant holder "
                                     "is started, a missing one added, and a single holder whose process the room proves dead is "
                                     "released and started again (resuming its session when it has one). A live or unproved holder "
                                     "is never touched, and a stopped room is not started. Keep the returned receipt id: a retry "
                                     "with the same receipt_id answers the first outcome and never acts twice. fresh true (role OC only) "
                                     "starts the OC on a new conversation instead of its saved one, on a vacant start and on a dead recovery; "
                                     "absent or false changes nothing. vendor (claude or codex) and models ({vendor: model id}, that "
                                     "vendor only; absent = the catalog default) (P37-19): a missing seat is added on it, a vacant holder "
                                     "is switched to it and started fresh, and a LIVE OC gets a pending target so its normal handoff "
                                     "boots the successor on it (outcome targeted = ordered, not yet done; read the room for the "
                                     "activation). A live DESK or VAL is refused, and a pick that would put the reviewer on the OC's "
                                     "vendor is refused. The answer repeats the vendor. SEAT FORM (P37-21), instead of role: seat (any "
                                     "managed seat's name, e.g. an ENG, REV or QCA) with op start | stop | recover, through the room's "
                                     "own seat lifecycle: start (vacant seats only; fresh unless resume true; terminal true opens a "
                                     "pane for that spawn), stop (generation read in the roster; force true stops a busy seat; "
                                     "acceptance only), recover (generation and action fresh|resume, only on the room's proof the "
                                     "process is dead), rename (to: the new name; only a vacant seat that was never started, any role "
                                     "including OC; every other field kept; or with at_boot=true, seat oc to orch in another project's "
                                     "room, a request its next boot applies: it answers queued, never renamed). The room's own sole OC is never "
                                     "stopped or recovered here. The answer repeats seat, op and generation (rename: to, at_boot). Role form and seat "
                                     "form are not mixed.",
                      "properties": {"room": {"type": "string"}, "role": {"type": "string", "enum": ["OC", "DESK", "VAL"]},
                                     "fresh": {"type": "boolean"}, "receipt_id": {"type": "string"},
                                     "vendor": {"type": "string", "enum": ["claude", "codex"]}, "models": {"type": "object"},
                                     "seat": {"type": "string"}, "op": {"type": "string", "enum": ["start", "stop", "recover", "rename"]},
                                     "to": {"type": "string"}, "generation": {"type": "integer"}, "force": {"type": "boolean"},
                                     "action": {"type": "string", "enum": ["fresh", "resume"]}, "resume": {"type": "boolean"},
                                     "terminal": {"type": "boolean"}, "at_boot": {"type": "boolean"}},
                      "required": ["room"]},
        "room_stop_oc": {"description": "The Steward room's current OC holder only (orch#260): ask a linked room to STOP its OC seat, nothing "
                                        "started. Name the generation you read in its roster or state; the room stops only that generation, and "
                                        "only through its own recorded process, as its cockpit Stop does. It refuses a stale generation, an empty "
                                        "seat, an open handoff, and a room whose OC holders are not exactly one. A spawn in flight at that "
                                        "generation is abandoned and answered `abandoned`. The answer is ACCEPTANCE (`stopping` or `abandoned`), "
                                        "never the proof: read the room's log for occupant_stop_result. Keep the returned receipt id: a retry with "
                                        "the same receipt_id answers the first outcome and never stops twice.",
                         "properties": {"room": {"type": "string"}, "generation": {"type": "integer"}, "receipt_id": {"type": "string"}},
                         "required": ["room", "generation"]},
        "room_overrule_preview": {"description": "The Steward room's current OC holder only (orch#262): read one deny in a linked room exactly as the owner's "
                                                 "Desk card shows it (the call with key-shaped text hidden), and only a DENIED call that room's OC "
                                                 "flagged for the owner and that is still open. A held, unflagged, dismissed, overtaken or overruled call "
                                                 "is refused by name. Changes nothing. Name the approval id from the OC's flag.",
                                  "properties": {"room": {"type": "string"}, "approval": {"type": "string"}, "receipt_id": {"type": "string"}},
                                  "required": ["room", "approval"]},
        "room_overrule": {"description": "The Steward room's current OC holder only (orch#262): issue the owner's one-time overrule for the exact call "
                                         "room_overrule_preview showed (approval and its call_sha256), with a one-line finding. The room rechecks "
                                         "everything at the moment of issue and refuses by name; it never issues for a held call, a secret, "
                                         "credential or config-class deny, or a second time. The deny's chair then retries its ORIGINAL call once. "
                                         "The answer proves only that the overrule was issued, not that the retry ran. Keep the returned receipt "
                                         "id: a repeat with it answers the first outcome and never issues twice.",
                          "properties": {"room": {"type": "string"}, "approval": {"type": "string"}, "call_sha256": {"type": "string"},
                                         "finding": {"type": "string"}, "receipt_id": {"type": "string"}},
                          "required": ["room", "approval", "call_sha256", "finding"]},
        "room_push": {"description": "The Steward room's current OC holder only (orch#144 S6b): ask a linked room to submit a push through ITS OWN "
                                     "broker credential. You name owner, repo, commit_oid (a full SHA already in that room's repo), and optionally "
                                     "ref (main, or a branch enrolled for that room) and expect ({head: oid} for a fast-forward guard, or "
                                     "{absent: true}); nothing else. The broker's grant stays the owner's: with none, the answer is 'approval pending; "
                                     "resubmit after the tap'. A submitted push is a durable queue entry, not a finished push: its final status "
                                     "reaches that room's log. Never resubmit a pending or ambiguous push; after a definitive no-grant refusal "
                                     "and the owner's tap, recheck the intent, scope and head and use a fresh receipt_id. A retry with the SAME "
                                     "receipt_id answers the first outcome and never sends twice; a changed request under one id is refused.",
                      "properties": {"room": {"type": "string"}, "owner": {"type": "string"}, "repo": {"type": "string"},
                                     "commit_oid": {"type": "string"}, "ref": {"type": "string"}, "expect": {"type": "object"},
                                     "receipt_id": {"type": "string"}}, "required": ["room", "owner", "repo", "commit_oid"]},
        "room_remote": {"description": "The Steward room's current OC holder only (orch#144 S6b): read the remote head of one ref of a linked "
                                       "room's bound repo through that room's broker credential. A read: nothing is changed and a retry is safe. "
                                       "The answer is head (with oid), absent or failed (with a reason).",
                        "properties": {"room": {"type": "string"}, "owner": {"type": "string"}, "repo": {"type": "string"},
                                       "ref": {"type": "string"}}, "required": ["room", "owner", "repo"]},
        "room_git": {"description": "The Steward room's current OC holder only (orch#144 S7b): order ONE git op on a linked room's repo. The room runs "
                                    "it after the Steward's OWN rules judge it (never that room's rules.toml), and logs it in its own log as a "
                                    "STEWARD OVERRIDE intent and outcome pair. op is fetch, worktree_list, status (args {worktree}), prune, "
                                    "worktree_add (args {name, branch, base_ref}), worktree_remove (args {name}), worktree_stash_remove (args {name}: "
                                    "a dirty tree is stashed and pinned first, then removed plainly; ignored files, a submodule, an unmerged "
                                    "index or a credential-named untracked file refuse), ff (args {worktree, "
                                    "source_ref}) or branch_delete (args {branch}). Mutating ops need `expect` from a fresh room_read git: "
                                    "ff {branch, head, source_ref, source_head, dirty:false}; worktree_remove {head, dirty:false}; "
                                    "worktree_stash_remove {head}; "
                                    "worktree_add {base_ref, base_head, path_absent:true}; branch_delete {branch, tip}; prune {prunable_sha}. "
                                    "A worktree a chair is bound to is refused: ask that room's Desk to release it. A refusal names its "
                                    "reason; an ambiguous result is never rerun. Keep receipt_id: the same id answers the first outcome.",
                    "properties": {"room": {"type": "string"}, "op": {"type": "string", "enum": list(sj.OPS)}, "args": {"type": "object"},
                                   "expect": {"type": "object"}, "receipt_id": {"type": "string"}}, "required": ["room", "op"]},
        "steward_recover": {"description": "An ordinary room's current OC holder only (orch#138): ask the Steward room to recover its own OC "
                                           "seat. The Steward's checks decide: its one existing OC holder is started when vacant, or "
                                           "released and started again (resuming its session when it has one) when the room proves its "
                                           "process dead. A live or unproved holder is never touched, a seat is never added, and a "
                                           "stopped Steward room is not started. Keep the returned receipt id: a retry with the same "
                                           "receipt_id answers the first outcome and never acts twice.",
                            "properties": {"receipt_id": {"type": "string"}}, "required": []},
        "room_lifecycle": {"description": "The Steward room's current OC holder only (orch#143, orch#144): start, stop or restart a registered "
                                          "room, hide or unhide it (hide, hidden: true|false), set its display name and next-ignition canon "
                                          "(configure, display_name and canon_foundation, an absolute path or null), drop its registry row (unregister: only a room "
                                          "proved down; its files stay and its scheduled tasks are removed (the answer's tasks field names each as removed, absent, kept or NOT removed); an answer of outcome partial means the row is gone "
                                          "but a credential or link file is not, and a status 404 afterwards proves only that the row is absent), register a new room "
                                          "(create: no room argument; display_name and project_dir, optionally canon_foundation, arc and scaffold (false skips the scaffold step; omitted or true lets the folder decide: a new or empty "
                                          "folder is built, an existing git repo gets only what is missing and nothing is overwritten, a canon clash is a 409), and the Create form's other fields: start_now, owner, repo, git_name, git_email (the git step), gh_confirm "
                                          "(an object {login}: the login gh_account answered), account (the push account's label), roster and desk_grants (lists of names), "
                                          "guest and guest_thread; the same refusals as the cockpit form. The registry generates the id and the answer names it, with "
                                          "create_id and create_outcome; outcome partial means the row exists but its scheduled task was not ensured or the "
                                          "create's flow failed), or read whether a restart "
                                          "finished, through the switchboard with this room's own credential. "
                                          "discard (create_id, from a create's answer; no room) unwinds a stuck or failed create's registrations on an inactive room "
                                          "that is provably that create's, through the cockpit's own Discard: it never touches the canon group, GitHub repo or pushed commit, and names "
                                          "them in the receipt's kept list. A project folder this create built new and never pushed is moved to the Steward's trash/ with one "
                                          "delete request filed for the owner's answer (any other folder is left and named). Its answer carries create_id and discard_outcome "
                                          "(discarded, discarded_partial or discarded_interrupted); outcome partial means residuals remain, and the detail names the first "
                                          "one's owner and next action. A final receipt is final: a second discard returns it and only finishes the folder step (moves the folder if it was not moved, files the delete request if none was ever filed). A refusal that says to repeat Discard "
                                          "(a discard stopped part-way) is retried with a new receipt_id. "
                                          "resume (create_id; no room, no adopt) re-enters a create's flow at its first unfinished step through the cockpit's own Resume, and a failed step is "
                                          "retried; a create filed with start_now false is set to start now and may go on to start its room. Its first answer carries create_id and "
                                          "create_outcome; outcome partial means the flow still reads failed and the detail names the failed step. A replay with the same receipt_id returns the recorded outcome and detail. "
                                          "Four reads take no room and no receipt: create_status (create_id, from a create's answer) answers the flow's record, its "
                                          "outcome and each step's state and echo, or the retained receipt once a discard dropped the record; gh_account answers the GitHub login the Create form shows and whether the credential "
                                          "is environment or stored, never a token; accounts answers the push accounts' label and owner (the values for create's account), never a token or raw broker field, "
                                          "and an unreadable broker is a named error, never an empty list; creates ({}) answers the newest 20 creates on disk, each with its full create_id, room_id, project_dir, "
                                          "outcome and ts (epoch seconds), plus skipped (records that would not read), so a create's id can be found without the cockpit; a discarded create is not listed, and an unreadable records folder is a named error. "
                                          "Every op but status and the four reads (create_status, gh_account, accounts, creates) needs a reason (logged) and takes receipt_id: a retry with the same id answers "
                                          "the first outcome and never acts twice. A restart answers 202 with its op_id and the boot id "
                                          "seen before; it is done only when op status, given that op_id and the before boot id, answers "
                                          "completion ok (superseded or unknown is not success). A stop (reason, receipt_id) stops the room's seats, then its listener, and answers 200 with stopped true "
                                          "and the six-check proof; a seat that will not stop leaves the listener up, and a failed proof is a named 409 (Start re-enables the room). "
                                          "A stop whose result is unknown is settled by reading rooms: stopped true with its stopped_why is the current state only; the receipt stays pending and is never replayed. move_home (P36-17) moves a room's home folder "
                                          "to %LOCALAPPDATA%\\TSaR\\rooms\\<id>: it stops the room, proves it stopped (a failed or ambiguous check "
                                          "refuses and starts it again), renames the folder, flips the row, re-points the room's two scheduled tasks "
                                          "and starts it; a partial outcome names the step. move_home_undo (home: the retired home to return to) "
                                          "is the same stop, proof and rename in reverse; a rename-back loses nothing. "
                                          "mode (P23-267; room, mode: live, away or dormant, reason and an explicit receipt_id, all required) has that room set its OWN mode "
                                          "over its steward link; the answer carries the room's stored read-back (source state). A room whose daemon is down or older refuses by name and "
                                          "nothing changes; an unknown mode is refused by name. A mode whose result is unknown (no usable answer after the request left) stays pending "
                                          "and is settled by reading that room's mode with room_state, never by rerunning the receipt; a same-receipt retry returns the first outcome. "
                                          "The Steward itself is never a target.",
                           "properties": {"room": {"type": "string"}, "home": {"type": "string"},
                                          "op": {"type": "string", "enum": ["start", "restart", "stop", "hide", "configure", "unregister", "create", "discard",
                                                                            "resume", "move_home", "move_home_undo", "mode", "status", "create_status",
                                                                            "gh_account", "accounts", "creates"]},
                                          "mode": {"type": "string"},      # no enum: an unknown value is refused by name, with the allowed list
                                          "reason": {"type": "string"}, "receipt_id": {"type": "string"}, "op_id": {"type": "string"},
                                          "before": {"type": "string"}, "hidden": {"type": "boolean"}, "display_name": {"type": "string"},
                                          "canon_foundation": {"type": ["string", "null"]}, "project_dir": {"type": "string"},
                                          "arc": {"type": "string"}, "scaffold": {"type": "boolean"}, "start_now": {"type": "boolean"},
                                          "owner": {"type": "string"}, "repo": {"type": "string"}, "git_name": {"type": "string"},
                                          "git_email": {"type": "string"}, "account": {"type": "string"},
                                          "gh_confirm": {"type": "object", "properties": {"login": {"type": "string"}}, "required": ["login"],
                                                         "additionalProperties": False},
                                          "roster": {"type": "array", "items": {"type": "string"}},
                                          "desk_grants": {"type": "array", "items": {"type": "string"}},
                                          "guest": {"type": "string"}, "guest_thread": {"type": "string"},
                                          "oc_vendor": {"type": "string", "enum": ["claude", "codex"]},
                                          "create_id": {"type": "string"}}, "required": ["op"]},
        "steward_start": {"description": "An ordinary room's current OC holder only (orch#138): start a stopped Steward host (the "
                                         "TSaRSwitchboard task on 8780, which composes the Steward room on 8781) with the installed "
                                         "task script of the version this room runs. A host already answering is reported and nothing "
                                         "is run; a checkout refuses. It says started only when the host and the Steward room's own "
                                         "identity agree on one boot, and otherwise names what it saw. It takes no arguments.",
                          "properties": {}, "required": []},
        "second_read": {"description": "The Steward room only (P23-6A): a second read by its Claude reviewer seat, from the evidence "
                                       "and the question only. op start, the current OC holder: question, options (2-5 picks), "
                                       "evidence [{source, text}], conclusion {option, why, flag_jake} (sealed: only its sha256 "
                                       "is logged until the reveal), optional to_jake; it starts the vacant reviewer seat fresh. "
                                       "op packet, the reviewer bound to the read: the question, options and evidence. op "
                                       "answer, that reviewer, once: option (one of the options, or none with an alternate), "
                                       "why, optional flag_jake; the room says same pick or different pick (never agreement), "
                                       "reveals both to the OC, sends the owner both when the picks differ, either side flags, or "
                                       "to_jake is set, and stops the reviewer. op cancel, the current OC holder: closes the "
                                       "active read, or cleans up a void one, stopping only the reviewer generation bound to it. "
                                       "A read authorizes nothing.",
                        "properties": {"op": {"type": "string", "enum": list(second_read.OPS)}, "question": {"type": "string"},
                                       "options": {"type": "array", "items": {"type": "string"}},
                                       "evidence": {"type": "array", "items": {"type": "object"}}, "conclusion": {"type": "object"},
                                       "to_jake": {"type": "boolean"}, "option": {"type": "string"},
                                       "alternate": {"type": "string"}, "why": {"type": "string"}, "flag_jake": {"type": "boolean"}},
                        "required": ["op"]},
        "runner": {"description": "P21-56, OC only: the narrow elevated runner (room/runner.py), registered once by the machine "
                                  "owner, outside this release. The runner holds no key; a verb is one fixed, "
                                  "reviewed capability (room/runner.py VERBS), never free text. op submit: verb and optional "
                                  "args (per that verb's own schema) -> nonce. op run: start the scheduled task that drains "
                                  "the inbox; call after submit. op read: nonce -> the checked result, or pending: true "
                                  "while the runner has not written it yet. op status: count_left, the runner's own count "
                                  "of undrained requests. op ask_admin: verb broker_reset_room (with room) or broker_move_registry "
                                  "(no room) -> files one Decision Desk ask for the owner to approve one run of that verb for that scope; "
                                  "submit the verb with ref = that ask's id once they approve (each approval is spent once, by that "
                                  "verb only). broker_registry_acl only reads and needs no approval.",
                   "properties": {"op": {"type": "string", "enum": ["ask_admin", "submit", "run", "read", "status"]},
                                  "verb": {"type": "string", "enum": list(runner_mod.VERBS)},
                                  "args": {"type": "object"}, "nonce": {"type": "string"},
                                  "room": {"type": "string"}, "ref": {"type": "string"}},
                   "required": ["op"]},
    }

    def __init__(self, store, log, arc, chairs=None, relay_root=None):
        """`relay_root` switches the file bridge on. Without it nothing here touches the relay tree."""
        self.store, self.log, self.arc = store, log, arc
        self.chairs, self.relay_root = chairs, relay_root
        self.on_post = None     # set by __main__ to Approvals.saw_post (slice 3): did an allowed tool RUN?
        self.since_of = None    # set by __main__: chair -> bridge.occupant_since. The inbox shows nothing older.
        self.occupancy = None   # set by __main__: the lease's fence (W1)
        self.requests = None    # set by __main__: a chair's own handoff request (requests.Requests, oc#45)
        self._answer_lock = threading.Lock()      # check-then-record for "first answer wins" is one step
        self.turn_of = None     # set by __main__: chair -> its current turn or None (activity stream, oc room:4945)
        self.seats = None       # set by __main__: the seat registry's one owner of changes (seatreg.Seats, oc#50)
        self.render_handoff = None   # set by __main__: (chair, generation, next, oc) -> {doc, changelog} (oc#96)
        self.drift = None            # set by __main__: drift.Drift, which checks an OC's handoff before it files (P13-6)
        self.fable = None            # set by __main__: fable.Fable, which carries out QCA's Fable decisions (oc#186)
        self.memory = None           # set by __main__: memory.Memory, the seats' memory proposals (oc#190)
        self.phone = None            # set by __main__: telegram.Telegram, the target of `say to=phone` (oc#201)
        self.deletes = None          # set by __main__: deletes.Deletes, the room's delete requests (P45-1)
        self.rules = None            # set by __main__: prune_rules.Rules, the room's standing cleanup rules (P45-2)
        self.desktop = None          # set by __main__: desktop.Desktop, the target of `say to=desktop`
        self.reads = None           # set by __main__ in the steward room only: second_read.Reads (P23-6A)
        self.watch = None            # set by __main__ in the steward room only: steward_watch.Watch (P36-15)
        self.declared = None         # set by __main__: arc -> {instance: ...}, the relay instances declared there (oc#208)
        self.guests = None           # set by __main__: guests.Guests, the registered outside-app guests (oc#202)
        self.desk_lease = None   # set by __main__: Approvals.desk_lease(arc), the Desk's lease on a capped OC's approvals
        self.capped = None     # set by __main__: Approvals.capped, the hard stop this dispatch enforces too
        self.cap_why = None     # set by __main__: Approvals.cap_why, the capped chair's reason
        self.frame_approvals = None  # set by __main__: the in-handler gate for frame calls
        self.frame_client = None     # set by __main__: authenticated frame-process IPC
        self.push_client = None     # protected push service, no GitHub credential in the daemon
        self.anchor_service = None   # set by __main__: OC 5/5 canon re-anchor
        self.vendor_service = None   # set by __main__: P11-14 vendor updates (vendors.Service)
        self.receipts = receipts.Receipts(log, store)   # the room-receipts mod's usage batches (mods pilot, oc g182)
        self.mode = None             # set by __main__: mode.Mode, the room's Live/Away/Dormant (P11-5)
        self.phase_ledger = None     # DB authority is enabled only with the reviewed one-shot import
        self.codeboard = None        # set by runtime._boot: the Code Map's chair tool, fn(ctx, arguments) (codeboard_services)
        self.memory_roots_reader = None  # bound only by this daemon's runtime; no caller-supplied roots
        self.idle_reader = None          # the idle Watch's copied, complete-scan diagnostic

    def _codeboard(self, who, a):
        """The codeboard tool (P52-10). codeboard_tools answers and refuses; only who is asking is settled here."""
        if self.codeboard is None:
            raise ToolError("codeboard: the Code Map is not enabled on this daemon")
        chair = chair_of(self._me(who)[0])
        return self.codeboard(codeboard_model.Ctx(self._arc(chair), {"kind": "chair", "id": chair}), a)

    def _phase(self, who, a):
        from .phases import RETIRED, PhaseError
        service = self.phase_ledger
        if service is None:
            raise ToolError("phase: no DB ledger service")
        op = a.get("op")
        if op in RETIRED:         # a refusal only: the op is in no enum and no dispatch, but the caller is told where it went
            raise ToolError(f"phase: {op} has ended; {RETIRED[op]}")
        allowed = {"show": {"cursor", "phase_id", "item_id"}, "history": {"cursor"}, "import": {"manifest", "manifest_sha256"},
                   "render": {"version"}, "add_phase": {"phase_id", "fields"},
                   "remove_phase": {"phase_id"}, "renumber": {"phase_id", "new_phase_id"},
                   "add_item": {"phase_id", "item_id", "fields"},
                   "update": {"item_id", "set", "evidence_effect", "expected_row_version"},
                   "hold": {"phase_id", "held"}, "cutover": {"dispositions"},
                   "add_milestone": {"phase_id", "fields"}, "close_milestone": {"milestone", "closed"}}
        if op not in allowed:
            raise ToolError("phase: unknown op")
        keys = allowed[op] | {"op"}
        if op not in ("show", "history", "import", "render"):
            keys |= {"expected_version", "request_id", "authority", "evidence"}
        _only(a, keys, "phase " + op)
        try:
            if op in ("show", "history"):
                if op == "show":
                    return service.snapshot(a.get("cursor"), phase_id=a.get("phase_id"), item_id=a.get("item_id"))
                return {"history": service.history(a.get("cursor"))}
            with self._ledger_writer(who) as (chair, generation):
                if op == "import":
                    return service.import_manifest(a.get("manifest"), a.get("manifest_sha256"), chair, generation)
                if op == "render":
                    return service.render(a.get("version"), chair, generation)
                return service.mutate(chair, generation, a)
        except (PhaseError, OSError, ValueError, KeyError, TypeError) as error:
            raise ToolError("phase: " + str(error)) from None

    @contextlib.contextmanager
    def _ledger_writer(self, who):
        """The ONE gate for every ledger write (the phase tool and the ledger_* tools): the verified current OC on this arc,
        db ledger on, chair lock held. Yields (chair, generation). The ledger_* tools also accept the OC PREDECESSOR while its lease
        is open in its ledger reconcile (orch#178; lease_denies has already limited a predecessor to those tools)."""
        service = self.phase_ledger
        if not service.db_enabled:
            raise ToolError(f"phase writes need the DB ledger; project {service.project} serves its file ({service.error})")
        chair, generation, role = getattr(who, "chair", None), getattr(who, "generation", None), getattr(who, "role", None)
        if chair is None or generation is None or role not in ("current", "prev") or self.occupancy is None:
            raise ToolError("phase writes require a verified current OC")
        if role == "prev" and not self.occupancy.reconciling(chair, generation):
            raise ToolError("phase writes require the current OC, or the predecessor during its handoff reconcile")
        with self.occupancy.chair_lock(chair):
            ref = self.occupancy.ref(chair) if role == "current" else self.occupancy.ref(chair, role)
            cfg = roomconfig.current()
            if (ref is None or ref.generation != generation or not ref.session_id or ref.stopping or ref.booting
                    or chair not in cfg.holders("OC", service.arc) or self._arc(who) != service.arc):
                raise ToolError("phase writes require the current OC on this arc")
            yield chair, generation

    def _ledger(self, name, who, a):
        """The ledger_* tools (ledger_room.py): a refusal by name arrives as a ToolError carrying the tool's name."""
        from .phases import PhaseError
        if self.phase_ledger is None:
            raise ToolError(f"{name}: no DB ledger service")
        try:
            return ledger_room.call(self, name, who, a)
        except (PhaseError, OSError, ValueError, KeyError, TypeError) as error:
            raise ToolError(f"{name}: {error}") from None

    def _stamp(self, chair, meta, who=None):
        """A chair's say, ask or answer carries the sender's turn when it was written (oc room:4945), and the generation of
        the verified principal that sent it (`who.generation`, P54-42: the cockpit header). An unknown turn or generation
        adds no key, which the contract reads as null. Never a guess, and never an occupancy lookup: a send at a handoff
        keeps the generation whose credential made it."""
        turn = None
        if self.turn_of is not None:
            try:
                turn = self.turn_of(chair_of(chair))
            except Exception:                   # noqa: BLE001 — a turn the room cannot read is unknown, never a failed send
                turn = None
        generation = getattr(who, "generation", None)
        stamp = {**({"turn": turn} if type(turn) is int else {}), **({"generation": generation} if type(generation) is int else {})}
        return dict(meta or {}, **stamp) if stamp else meta

    def tools_list(self):
        return [{"name": n, "description": t["description"],
                 "inputSchema": {"type": "object", "properties": t["properties"],
                                 "required": t["required"], "additionalProperties": False},
                 **({"_meta": t["meta"]} if "meta" in t else {}),
                 **({"annotations": {"readOnlyHint": True}} if n in READ_ONLY_TOOLS else {})}
                for n, t in self.TOOLS.items()]

    def call(self, who, name, args):
        """`who` is the verified principal (occupancy.Principal), or a bare chair for the chair's current occupant.
        A predecessor or candidate is fenced here, before the tool runs: a tool outside its lease is refused by
        name and recorded."""
        if name not in self.TOOLS:
            raise ToolError(f"no tool {name!r}; the room has {sorted(self.TOOLS)}")
        _only(args, self.TOOLS[name]["properties"], name)
        role = getattr(who, "role", "current")
        if role != "current":
            why = self.occupancy.lease_denies(who, name) if self.occupancy else f"handoff lease denies {name}"
            if why:
                raise ToolError(why)
        elif name not in CAP_OPEN_TOOLS and self.capped is not None and self.capped(chair_of(self._me(who)[0])):
            # oc#182: the hook never sees a Codex chair's room calls (cc9#4), so the hard stop is enforced here too.
            raise ToolError(self.cap_why(chair_of(self._me(who)[0])))
        elif name not in second_read.OPEN_TOOLS and second_read.fenced(chair_of(self._me(who)[0])):
            raise ToolError(f"{name}: a second read is open for you, so the room gives you only {list(second_read.OPEN_TOOLS)} "
                            "until it closes. Answer from the packet only")
        return getattr(self, "_" + name)(who, args)

    @staticmethod
    def _me(who):
        """(chair, the address this occupant speaks and reads as)."""
        return (getattr(who, "chair", who), getattr(who, "address", who))

    def _arc(self, who):
        """The verified chair's workspace; the daemon arc remains the legacy default."""
        chair = chair_of(self._me(who)[0])
        return roomconfig.current().arc_of(chair) or self.arc

    def _wrap(self, who, a):
        from .occupancy import Refused
        if getattr(who, "role", "current") != "prev":
            raise ToolError("wrap: only a predecessor holding a handoff lease wraps; you are the chair's current occupant")
        try:
            return self.occupancy.wrap(who) or {"closed": None}
        except Refused as e:
            raise ToolError(str(e)) from None

    def _frame_direction(self, chair, generation, session, op, args):
        """-> (the broker's args, the receipt fields). type and key are the Steward room's only. There a click, type or key must
        name why and a ref: a message from the owner in THIS room's log (one primary-key read, no cross-room read). The ref proves
        the owner authored the direction the action follows; the authority for acting is the standing G90 order named in
        FRAME_AUTHORITY, not any per-action approval. A refusal is logged and raised before anything reaches the approval gate
        or the broker. Elsewhere why and ref are refused by name."""
        args = dict(args)
        why, ref = args.pop("why", None), args.pop("ref", None)
        steward_room = steward.is_steward_room()

        def refuse(reason):
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                      body=f"frame {op} refused for {chair}: {reason}",
                      meta={"event": "frame_action", "chair": chair, "generation": generation, "session_id": session,
                            "op": op, "result": "refused", "reason": reason})
            raise ToolError(f"frame {op} refused: {reason}")
        if op in ("type", "key") and not steward_room:
            refuse("type and key are the Steward room's only")
        if not steward_room:
            if why is not None or ref is not None:
                refuse("why and ref apply in the Steward room only")
            return args, {}
        if op not in FRAME_INPUT:        # windows and screenshot: their schemas take neither, so _only has already refused them
            return args, {}
        if not isinstance(why, str) or not why.strip() or len(why) > FRAME_WHY_CAP:
            refuse(f"why is required: 1 to {FRAME_WHY_CAP} characters saying what this action is for")
        match = FRAME_REF.fullmatch(ref.strip() if isinstance(ref, str) else str(ref) if type(ref) is int else "")
        event = self.log.get(int(match.group(1))) if match else None
        if event is None or event.get("from") != "jake":
            refuse("ref is required: the id of a message from the owner in this room's log (room:<id>)")
        return args, {"why": why.strip(), "direction_ref": event["id"], "authority": FRAME_AUTHORITY}

    def _frame_run(self, who, op, args):
        if self.occupancy is None or self.frame_approvals is None or self.frame_client is None:
            raise ToolError("frame broker is not connected to the room's approval gate")
        chair, generation = getattr(who, "chair", None), getattr(who, "generation", None)
        if chair is None or generation is None or getattr(who, "role", None) != "current":
            raise ToolError("frame control needs a verified current occupant")
        ref = self.occupancy.ref(chair)
        if ref is None or ref.generation != generation or not ref.session_id:
            raise ToolError("frame control has no current occupant session")
        session = ref.session_id
        args, direction = self._frame_direction(chair, generation, session, op, args)
        shown = {k: v for k, v in args.items() if k != "text"}     # the approval record never carries typed text
        if "text" in args:
            shown["chars"] = len(args["text"]) if isinstance(args["text"], str) else None
        payload = {"tool_name": "Frame" + op.title(), "tool_input": {**shown, **direction},
                   "tool_use_id": secrets.token_hex(16), "session_id": session,
                   "cwd": self.frame_approvals.workspace_of(chair)}
        try:
            verdict = self.frame_approvals.decide(chair, payload, generation=generation)
        except ValueError as e:
            raise ToolError(f"frame approval failed: {e}") from e
        if verdict["decision"] != "allow":
            raise ToolError(f"frame {op} denied at {verdict['rung']}: {verdict['reason']}")
        # An approval may have held for minutes. The same ref, generation and session must still own the chair.
        current = self.occupancy.ref(chair)
        if current is not ref or current.generation != generation or current.session_id != session:
            raise ToolError("frame occupant changed while approval was held")
        request = {"op": op, **args}
        try:
            result = self.frame_client.call(request)
        except ValueError as e:
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                      body=f"frame {op} refused: {e}",
                      meta={"event": "frame_action", "chair": chair, "generation": generation,
                            "session_id": session, "op": op, "result": "refused", "rung": verdict["rung"],
                            "reason": str(e), **direction})
            raise ToolError(f"frame {op} refused: {e}") from e
        png = result.pop("png", None) if op == "screenshot" else None
        if op == "screenshot":
            try:
                valid = isinstance(png, str) and base64.b64decode(png, validate=True).startswith(b"\x89PNG\r\n\x1a\n")
            except (ValueError, binascii.Error):
                valid = False
            if not valid:
                raise ToolError("frame screenshot returned no valid PNG")
        receipt = {"op": op, "target": {k: result[k] for k in ("hwnd", "url") if k in result},
                   "rung": verdict["rung"], "result": "done", **direction}
        event = db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                          body=f"frame {op} done for {chair}" + (f" under the {FRAME_AUTHORITY}, direction ref {direction['direction_ref']}"
                                                               if direction else ""),
                          meta={"event": "frame_action", "chair": chair, "generation": generation,
                                "session_id": session, **receipt})
        receipt["event"] = event["id"]
        if op == "screenshot":
            return FrameImage({**receipt, **{k: v for k, v in result.items() if k not in ("hwnd", "url")}}, png)
        return {**receipt, **{k: v for k, v in result.items() if k not in ("hwnd", "url")}}

    def _frame_windows(self, who, a):
        return self._frame_run(who, "windows", a)

    def _push_actor(self, chair, generation, status_read=False):
        """The push authority check, run with the chair's lock held: the occupant is current and a Git Push holder. `status_read` (P38-22,
        owner 1240921: any seat reads the grant) keeps the occupant check and skips only the Git Push holder test."""
        from pushbroker.policy import Refused
        ref = self.occupancy.ref(chair)
        if (ref is None or ref.generation != generation or not ref.session_id
                or ref.stopping or ref.booting):
            raise Refused("push occupant stale, stopping or booting")
        cfg = roomconfig.current()
        if not status_read and (not role_table.has_behavior(cfg.roles_of(chair), "commits") or "git_push" not in cfg.permissions_of(chair)):
            raise Refused("push requires commits behavior and Git Push permission")
        return {"chair": chair, "generation": generation, "session": ref.session_id}

    def _push(self, who, a):
        """Authorized submission may finish after chair stop/handoff; broker cannot prove occupant identity.
        The bundle is made between two runs of the same authority check, so a slow producer is outside the lock and a chair
        stopped or revoked meanwhile never submits."""
        from pushbroker.policy import Refused, target
        chair, generation = getattr(who, "chair", None), getattr(who, "generation", None)
        owner = repo = commit = None
        try:
            owner, repo, commit, _, _ = target(a)
            if (self.occupancy is None or self.push_client is None
                    or chair is None or generation is None or getattr(who, "role", None) != "current"):
                raise Refused("push requires a verified current occupant and protected client")
            with self.occupancy.chair_lock(chair):
                self._push_actor(chair, generation)
            push_bundle.build(config.PROJECT_DIR, repo, commit)
            submitted = {"owner": owner, "repo": repo, "commit_oid": commit, **{key: a[key] for key in ("ref", "expect") if key in a}}
            with self.occupancy.chair_lock(chair):
                actor = self._push_actor(chair, generation)
                result = self.push_client.submit(submitted, actor)
            result = self.push_client.receipt(result, request=submitted, actor=actor)
            if result.get("status") not in ("pending", "accepted", "up-to-date"):
                raise Refused("broker push " + result.get("status", "unknown") + ": " +
                              result.get("reason", "no result") + "; attempt " + result.get("attempt_id", "unknown"))
            return result
        except Refused as error:
            cfg = roomconfig.current()
            attributed = (isinstance(chair, str) and CHAIR_RE.fullmatch(chair)
                          and isinstance(generation, int) and not isinstance(generation, bool) and generation > 0
                          and chair in getattr(cfg, "chairs", {}))
            arc = (cfg.arc_of(chair) or self.arc) if attributed else self.arc
            try:
                ev = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=arc,
                               body="push refused: " + str(error),
                               meta={"event": "push_refused", "chair": chair if attributed else None,
                                     "generation": generation if attributed else None, "owner": owner, "repo": repo, "commit_oid": commit})
            except Exception:
                raise ToolError(str(error) + "; room refusal log unavailable") from None
            # G28 S2: the refusal is durable above; the Steward hears of it off this thread. Waiting for the owner's tap is the normal first
            # push, not a refusal to act on, and a call that named no repo has nothing for the Steward to untangle.
            if isinstance(owner, str) and isinstance(repo, str) and "approval pending" not in str(error):
                steward_emit.emit(self.log, self.store, arc, "push_refused",
                                  {"event_ref": ev["id"], "chair": chair if attributed else None, "owner": owner, "repo": repo,
                                   "reason": str(error)[:300]})
            raise ToolError(str(error)) from None

    def _remote(self, who, a):
        """op head: the Git Push / commits Desk of this room, after the push authority check; the broker reads a remote head on its own key.
        op status (P36-61): this room's push grant, pending requests and each attempt's state, from the push client's cache and the store only;
        any current seated chair of this room reads it (P38-22, owner 1240921)."""
        from pushbroker.policy import Refused
        from . import push_approval
        from .writes import RoomError
        chair, generation = getattr(who, "chair", None), getattr(who, "generation", None)
        op = a.get("op")
        if op not in ("head", "status"):
            raise ToolError("remote: op is head or status")
        if op == "status" and set(a) != {"op"}:
            raise ToolError("remote status takes no owner, repo or ref")
        try:
            if (self.occupancy is None or self.push_client is None
                    or chair is None or generation is None or getattr(who, "role", None) != "current"):
                raise Refused("remote requires a verified current occupant and protected client")
            with self.occupancy.chair_lock(chair):
                actor = self._push_actor(chair, generation, status_read=op == "status")
            if op == "status":
                return push_approval.desk_status(self.push_client, self.store)
            return self.push_client.read_head({key: a[key] for key in ("owner", "repo", "ref") if key in a}, actor)
        except Refused as error:
            raise ToolError(str(error)) from None
        except RoomError as error:
            raise ToolError(f"remote status: {error.detail}") from None

    def _frame_screenshot(self, who, a):
        return self._frame_run(who, "screenshot", a)

    def _frame_click(self, who, a):
        return self._frame_run(who, "click", a)

    def _frame_type(self, who, a):
        return self._frame_run(who, "type", a)

    def _frame_key(self, who, a):
        return self._frame_run(who, "key", a)

    def _walk(self, who, a):
        """walk390: a phone-sized walk of the room's own site (room/walk.py). Browser is checked here, so it binds Claude and
        Codex callers alike (the hook never sees a Codex chair's room calls); Browser off refuses by name. Every walk, refused
        or run, is a room event."""
        chair, generation = getattr(who, "chair", None), getattr(who, "generation", None)
        if chair is None or generation is None or getattr(who, "role", None) != "current" or self.occupancy is None:
            raise ToolError("walk needs a verified current occupant")
        ref = self.occupancy.ref(chair)
        if ref is None or ref.generation != generation or not ref.session_id or ref.stopping or ref.booting:
            raise ToolError("walk: the occupant is stale, stopping or booting")
        meta = {"event": "walk", "chair": chair, "generation": generation, "url": a.get("url"),
                "steps": len(a["steps"]) if isinstance(a.get("steps"), list) else None}
        try:
            if "browser" not in roomconfig.current().permissions_of(chair):
                raise walk.WalkError("walk needs Browser, which this chair does not hold; the owner grants it from the roster")
            result = walk.run(chair, a)
        except walk.WalkError as e:
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                      body=f"walk refused for {chair}: {e}", meta={**meta, "result": "refused", "why": str(e)})
            raise ToolError(f"walk: {e}") from None
        db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                  body=f"walk {'done' if result.get('ok') else 'failed'} for {chair}: {a.get('url')}",
                  meta={**meta, "result": "done" if result.get("ok") else "failed", "error": result.get("error"),
                        "shots": len(result.get("shots") or ()), "refusals": len(result.get("refusals") or ())})
        return result

    def _handoff(self, who, a):
        """Self only: the principal IS the chair and generation, and no argument names another (oc#45). A predecessor or
        a candidate never gets here: `handoff` is outside every lease."""
        if self.requests is None:
            raise ToolError("handoff: this room has no request service")
        chair = getattr(who, "chair", who)
        g = getattr(who, "generation", None)
        cur = self.occupancy.ref(chair) if self.occupancy else None
        if g is not None and (cur is None or cur.generation != g):
            raise ToolError(f"handoff: generation {g} does not hold {chair}")
        doc, nxt = _opt_str(a, "doc", "handoff"), _opt_str(a, "next", "handoff")
        if (doc is None) == (nxt is None) or (nxt is not None and not nxt.strip()):
            raise ToolError("handoff: doc or next, one of them: doc is your own document; next is your next steps, and "
                            "the room renders the document from its log")
        gen = g if g is not None else getattr(cur, "generation", None)
        # note 73581: an OC hands off through the room's render, with a note from this generation. The cockpit/Desk
        # document route (server.py) stays as the recovery.
        oc = chair in roomconfig.current().holders("OC", self._arc(chair))
        if oc and doc is not None:
            raise ToolError("handoff: an OC hands off with next, and the room renders the document; the cockpit/Desk "
                            "document route is the recovery")
        if oc and not ledger.noted(self.store, chair, gen):
            raise ToolError("handoff: an OC records a note this generation first: room.note (a ruling, or none: true)")
        if nxt is not None:
            try:
                ledger.check_next(nxt)
            except ledger.LedgerError as e:
                raise ToolError(f"handoff: {e}") from None
        if not oc and gen is not None:         # P23-269 S3b (b2): the chair's own temp, measured and released or refused, before the manifest
            self._settle_temp(chair_of(chair), gen, cur, nxt)
        # oc#188: the manifest is recorded once per generation, after every refusal above; the rendered document and the
        # drift review both read the log as of its cursor.
        ledger.file_manifest(self.log, self.store, self._arc(chair), chair_of(chair), gen,
                             roomconfig.current().roles_of(chair_of(chair)), nxt or "", phase_service=self.phase_ledger)
        if oc and self.drift is not None:
            return _with_tab_advice(self.drift.start(chair, gen, nxt))
        changelog = None
        if nxt is not None:
            if self.render_handoff is None:
                raise ToolError("handoff: this room does not render handoff documents; give doc")
            try:
                got = self.render_handoff(chair, gen, nxt, oc)
            except ledger.LedgerError as e:
                raise ToolError(f"handoff: {e}") from None
            except Exception as e:             # noqa: BLE001 — the one failure that refuses a handoff (cxc2 room:41233)
                raise ToolError(f"handoff: the room could not render your handoff document: {type(e).__name__}: {e}") \
                    from None
            doc, changelog = got["doc"], got["changelog"]
        try:
            return _with_tab_advice(self.requests.file(chair, "self", doc, changelog=changelog,
                                                       cap=config.DOC_BYTES if nxt is None else None))
        except requests.Refused as e:
            raise ToolError(f"handoff: {e}") from None

    def _settle_temp(self, chair, gen, cur, nxt):
        """handoff_temp.settle for one non-OC handoff. The session is the generation-checked current occupant's, never the caller's. A
        released path's board row is owned by the retiring chair, or by the arc's OC when the chair is no longer in the room config."""
        cfg, arc = roomconfig.current(), self._arc(chair)
        owner = chair if chair in cfg.chairs else next(iter(cfg.holders("OC", arc)), chair)
        try:
            handoff_temp.settle(self.log, self.store, arc, chair, gen, getattr(cur, "session_id", None), config.CHAIRS_ROOT,
                                [nxt or "", *ledger.own_note_texts(self.store, chair, gen)], owner, _BOARD_ADD)
        except handoff_temp.Held as e:
            raise ToolError(f"handoff: {e}") from None

    def _note(self, who, a):
        """oc#96: the chair's judgment, as a system line (ledger.record). The rules are ledger.check's."""
        chair, me = self._me(who)
        mine, arc, cfg = chair_of(chair), self._arc(chair), roomconfig.current()
        oc = mine in cfg.holders("OC", arc)
        return note_write(self.log, self.store, me, mine, getattr(who, "generation", None), arc, a,
                          config.ROW_CHARS_OC if oc else config.ROW_CHARS, cfg.roles_of(mine), oc=oc)

    def _change(self, who, a):
        """oc#188: a change row, or the Desk's join of rows to the commit that landed them (room/ledger.py owns the rules)."""
        chair, me = self._me(who)
        mine, arc, cfg = chair_of(chair), self._arc(chair), roomconfig.current()
        op = a.get("op", "record")
        awaiting = [k for k in ("landing", "item", "boot", "observation", "trigger") if k in a]
        try:
            if op == "await":
                if mine not in cfg.holders("OC", arc) and mine not in cfg.holders("DESK", "*"):
                    raise ToolError(f"change: only an OC or DESK holder awaits proof; {mine} holds neither")
                if any(k in a for k in ("line", "key", "files", "rows")):
                    raise ToolError("change: line, key, files and rows belong to op record or land; op await takes landing, "
                                    "sha, item, boot, observation and trigger")
                ev = ledger.await_proof(self.log, self.store, me, arc, a, self.phase_ledger)
                return {"id": ev["id"], "awaiting": ev["meta"]["landing"]}
            if awaiting:
                raise ToolError(f"change: {awaiting} belong to op await")
            if op == "land":
                if mine not in cfg.holders("DESK", "*"):
                    raise ToolError(f"change: only the DESK holder lands rows; {mine} holds no DESK role")
                if any(k in a for k in ("line", "key", "files")):
                    raise ToolError("change: line, key and files belong to op record; op land takes sha and rows")
                ev = ledger.land(self.log, self.store, me, arc, a.get("sha"), a.get("rows"))
                # The join has already succeeded. An advisory failure cannot turn its echo into a failed landing.
                try:
                    snapshot = ledger.phase_snapshot(self.store, arc, upto=ledger._rowid(ev),
                                                     rows=ev["meta"]["rows"], phase_service=self.phase_ledger)
                    body = phase_check.summary(snapshot, f"landing {ev['id']} {ev['meta']['sha']}", limit=BODY_CAP)
                    db.record(self.log, self.store, frm="room", to=list(cfg.holders("OC", arc)), kind="say", arc=arc,
                              body=body, refs=[ev["id"], *ev["meta"]["rows"]],
                              meta={"event": "phase_check_notice", "landing": ev["id"]})
                    self.store.set_error("phase_check_notice", None)
                except Exception as e:         # noqa: BLE001 — report advisory failure without failing the committed join
                    self.store.set_error("phase_check_notice", f"landing {ev['id']}: {type(e).__name__}: {e}")
                return {"id": ev["id"], "landed": len(ev["meta"]["rows"])}
            if op != "record":
                raise ToolError("change: op must be record, land or await")
            if "sha" in a or "rows" in a:
                raise ToolError("change: sha and rows belong to op land, which is the Desk's")
            ev = ledger.record_change(self.log, self.store, mine, getattr(who, "generation", None), arc,
                                      cfg.roles_of(mine), ledger.check_change(a))
        except ledger.LedgerError as e:
            raise ToolError(f"change: {e}") from None
        return {"id": ev["id"], "change": "recorded"}

    def _rows(self, who, a):
        return rows_view_checked(self.store, self._arc(chair_of(self._me(who)[0])), a)

    def _mode(self, who, a):
        if self.mode is None:
            raise ToolError("mode: the room's mode is not running on this daemon")
        if "mode" not in a:
            return self.mode.get()
        chair = chair_of(self._me(who)[0])
        if chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError("mode: only an OC holder changes the room's mode")
        try:
            return self.mode.set(a["mode"], chair)
        except (ValueError, OSError) as e:
            raise ToolError(f"mode: {e}") from None

    def _guest(self, who, a):
        """P17: the cockpit route's add and revoke, as an OC's tool. The same Guests service owns every rule; the role check is
        here because a Codex OC's room calls never reach the hook (cc9#4). The answer is the stored row read back, never a token."""
        chair = chair_of(self._me(who)[0])
        if chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError(f"guest: only an OC holder manages guests; {chair} holds no OC role on {self._arc(chair)}")
        if self.guests is None:
            raise ToolError("guest: guests are not enabled on this daemon")
        op, name = a.get("op"), a.get("name")
        if op == "list":
            if name is not None:
                raise ToolError("guest: op list takes no name")
            return {"guests": self.guests.rows()}
        if op not in ("add", "revoke", "wake"):
            raise ToolError("guest: op is add, revoke, wake or list")
        if not isinstance(name, str):
            raise ToolError(f"guest: op {op} needs a name")
        extra = sorted(set(a) - ({"op", "name", "kind", "thread", "session"} if op == "wake" else {"op", "name"}))
        if extra:
            raise ToolError(f"guest: op {op} does not take {extra}")
        self._guest_arc("guest", chair, name)
        try:
            if op == "wake":
                return self.guests.set_wake(name, a.get("kind"), a.get("thread"), by=chair, session=a.get("session"))
            out = self.guests.add(name, by=chair) if op == "add" else self.guests.revoke(name, by=chair)
        except ValueError as e:                     # guests.GuestError, which says why
            raise ToolError(f"guest: {e}") from e
        except OSError as e:
            raise ToolError(f"guest: not saved: {e}") from e
        res = {"guest": next((r for r in self.guests.rows() if r["name"] == name), None),
               "fingerprint": out.get("fingerprint")}
        if op == "add":
            res["ready"] = "guest ready: the owner opens Settings > Guests and clicks Copy join prompt for it"
        return res

    def _guest_arc(self, tool, chair, name):
        """A guest belongs to one arc (Guests.arc_of); an OC acts on it only from that arc."""
        if self._arc(chair) != self.guests.arc_of(name):
            raise ToolError(f"{tool}: guest {name} belongs to arc {self.guests.arc_of(name)}, not {self._arc(chair)}")

    def _steward_gate(self, who, tool):
        """Admission to the Steward tools, before any read or call: this daemon is the Steward's, and the caller is the verified current OC
        holder here (a predecessor is fenced by dispatch). No argument names the room or the role."""
        if not steward.is_steward_room():
            raise ToolError(f"{tool}: only the Steward room has this tool")
        self._current_oc(who, tool, "the Steward room's")

    def _current_oc(self, who, tool, whose):
        """-> the chair when it is the verified current OC holder here (a predecessor is fenced by dispatch), else a ToolError."""
        chair = chair_of(self._me(who)[0])
        if getattr(who, "role", "current") != "current" or chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError(f"{tool}: only {whose} current OC holder uses this; {chair} holds no OC role on {self._arc(chair)}")
        return chair

    def _steward_call(self, who, tool, a, endpoint, body=None, label=None, named=None):
        """One call to a linked room over the link client. The credential never leaves steward_link; `endpoint` is one of its fixed names.
        This room's log gets the call's one safe-summary record (kind and receipt id only); the answer says whether either side's held."""
        self._steward_gate(who, tool)
        room = a.get("room")
        if not isinstance(room, str):
            raise ToolError(f"{tool}: room is a linked room id")
        receipt = a.get("receipt_id") or secrets.token_hex(16)         # minted BEFORE the call, so every outcome names it
        stamps = {}
        return self._steward_result(tool, room, label or endpoint, receipt, endpoint,
                                    lambda: steward_link.call(room, endpoint, body, receipt_id=receipt, stamps=stamps), named, stamps)

    def _steward_result(self, tool, room, label, receipt, endpoint, send, named=None, stamps=None):
        """`send()` -> (status, answer, _): run it and turn its answer into this tool's result. Every outcome names the receipt id, a 200 only
        counts with the endpoint's echo, and the one safe-summary record is written."""
        if not (isinstance(receipt, str) and steward_link.RECEIPT_ID.fullmatch(receipt)):
            raise ToolError(f"{tool}: receipt_id is 32 lowercase hex")
        try:
            status, answer, _ = send()
        except steward_link.StewardLinkError as e:
            self._steward_summary(room, label, receipt, f"failed: {e.kind}", stamps=stamps)
            raise ToolError(f"{tool}: {e.kind}: {e}; receipt_id {receipt}, never replayed automatically") from None
        if status != 200:
            self._steward_summary(room, label, receipt, f"answered {status}", stamps=stamps)
            detail = answer.get("detail") if isinstance(answer, dict) and isinstance(answer.get("detail"), str) else "no detail"
            raise ToolError(f"{tool}: room {room} answered {status}: {detail[:300]}; receipt_id {receipt}")
        if not _echoes(endpoint, receipt, answer, named):
            self._steward_summary(room, label, receipt, "unverified reply", stamps=stamps)
            raise ToolError(f"{tool}: room {room} answered 200 without the expected receipt echo, so the result is unknown; receipt_id "
                            f"{receipt}" + ("; reconcile in that room's log, do not rerun" if endpoint in OUTCOME_ENDPOINTS else ""))
        outcome = (answer["outcome"] if endpoint in OUTCOME_ENDPOINTS else "read" if endpoint in ("remote", "overrule_preview")
                   else "served" if answer["receipt"]["logged"] else "served; the room could not log it")
        logged = self._steward_summary(room, label, receipt, outcome, stamps=stamps)
        out = {"room": room, "receipt_id": receipt, "steward_logged": logged, "answer": answer}
        missed = steward_topbar.ingest(self.log, self.store, self.arc, room, endpoint, receipt, answer)    # P38: only after the echo held
        if missed:
            out["topbar_sample"] = missed                 # the verified read above stands; the top bar's cache just missed it
        return out

    def _steward_summary(self, room, label, receipt, outcome, reason=None, stamps=None):
        """This room's one safe-summary record of an attempt: kind, receipt id and an outcome word, plus the caller's already redacted
        reason for a lifecycle op, and the call's phase `timing` (steward_link.call's stamps: integers and one stage word, so
        nothing of the call's content). Never a filter, a body or a raw error. -> whether it was written."""
        return steward_summary(self.log, self.store, self.arc, room, label, receipt, outcome, reason, stamps)

    def _resource_watch(self, who, a):
        self._steward_gate(who, "resource_watch")
        probe = a.get("probe", False)
        if not isinstance(probe, bool):
            raise ToolError("resource_watch: probe is true or false")
        check = a.get("check")
        if "check" in a and (not isinstance(check, str) or not probe):         # a supplied null is refused too
            raise ToolError("resource_watch: check is a check name and needs probe true")
        if self.watch is None:
            raise ToolError("resource_watch: the watch is not running on this room")
        try:
            return {"probed": self.watch.probe(check)} if probe else {"readings": self.watch.readings(), "last_pass": dict(self.watch.last)}
        except Exception as e:  # noqa: BLE001 — a failed read is named, never an empty answer
            raise ToolError(f"resource_watch: {type(e).__name__}: {e}") from None

    def _tsartools(self, who, a):
        chair = chair_of(self._me(who)[0])
        cfg = roomconfig.current()
        seat = cfg.chairs.get(chair)
        if seat is None or not seat.roles:
            raise ToolError(f"tsartools: {chair!r} holds no seat role in this room, so it has no list")
        for key in ("view", "q"):
            if key in a and not isinstance(a[key], str):
                raise ToolError(f"tsartools: {key} is a string")
        try:
            return {"manual": manual.for_seat(list(seat.roles), config.PROJECT, seat.vendor, cfg.permissions_of(chair),
                                              a.get("view", "tools"), a.get("q"))}
        except manual.ManualError as e:
            raise ToolError(f"tsartools: {e}") from None

    def _rooms(self, who, a):
        self._steward_gate(who, "rooms")
        try:
            rows = steward_link.room_rows(config.STATE, steward_link.Links())
        except steward_link.StewardLinkError as e:
            raise ToolError(f"rooms: {e.kind}: {e}") from None
        census = a.get("census", False)
        if not isinstance(census, bool):
            raise ToolError("rooms: census is true or false")
        if census and not (rows and all(isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("state"), str)
                                        and isinstance(r.get("linked"), bool) for r in rows)):
            raise ToolError("rooms: census: the room rows are empty or malformed")       # named, before any row is counted
        out = {"rooms": rows, "listed": len(rows), "linked": sum(r["linked"] for r in rows), "up": sum(r["state"] == "up" for r in rows)}
        if census:
            out["census"] = self._roots_census(rows)
        return out

    def _roots_census(self, rows):
        """G79 Phase B: one MATCH or UNKNOWN per REGISTERED room on whether its own reported roots agree with the registry, N of M. A read,
        never move clearance. Entries come only from registry.load (the caller names no room). An unreadable, empty or malformed registry, or
        rows that do not describe it, refuses by name. Only an up, linked room is asked; its state answer counts only with the endpoint's receipt
        echo, and a failed, refused or unverified read reaches the census as no answer, so UNKNOWN."""
        try:
            entries = registry.load()
        except (registry.RegistryError, OSError) as e:
            raise ToolError(f"rooms: census: the registry will not read: {e}") from None
        if not isinstance(entries, dict) or not entries or not all(isinstance(r, dict) for r in entries.values()):
            raise ToolError("rooms: census: the registry has no rooms or a malformed row, so there is nothing to count")
        answers = {}
        for row in rows:
            if row["id"] not in entries or row.get("state") != "up" or row.get("linked") is not True:
                continue                       # judge() names why: not up, not linked, no state answer
            receipt, stamps = secrets.token_hex(16), {}
            try:
                status, answer, _ = steward_link.call(row["id"], "state", receipt_id=receipt, stamps=stamps)
            except steward_link.StewardLinkError as e:
                self._steward_summary(row["id"], "state", receipt, f"census failed: {e.kind}", stamps=stamps)
                continue
            if status == 200 and _echoes("state", receipt, answer):
                answers[row["id"]] = answer
                missed = steward_topbar.ingest(self.log, self.store, self.arc, row["id"], "state", receipt, answer)
                self._steward_summary(row["id"], "state", receipt, "census served" + (f"; {missed}" if missed else ""), stamps=stamps)
            else:
                self._steward_summary(row["id"], "state", receipt, f"census {'unverified reply' if status == 200 else f'answered {status}'}",
                                      stamps=stamps)
        return roots_census.census(entries, rows, answers)

    def _room_brief(self, who, a):
        return self._steward_call(who, "room_brief", a, "brief")

    def _room_state(self, who, a):
        return self._steward_call(who, "room_state", a, "state")

    def _room_read(self, who, a):
        self._steward_gate(who, "room_read")
        params = a.get("params", {})
        if not isinstance(params, dict):
            raise ToolError("room_read: params is an object")
        kind = a.get("kind")
        began = time.monotonic()
        out = self._steward_call(who, "room_read", a, "read", {"kind": kind, "params": params},
                                 label=f"read:{kind}" if kind in steward_export.READ_KINDS else "read")
        if kind == "push":            # P36-26: the answer names no kind, so it is only here that a push read is known; the echo has held
            missed = steward_topbar.ingest_push(self.log, self.store, self.arc, out["room"], out["receipt_id"], out["answer"],
                                                read_s=round(time.monotonic() - began, 3))      # the control's age counts the read's own time (2a C1)
            if missed:
                out["topbar_sample"] = missed
        return out

    def _room_say(self, who, a):
        self._steward_gate(who, "room_say")
        to = a.get("to")
        if not isinstance(to, str):
            raise ToolError("room_say: to is one chair id")
        return self._steward_call(who, "room_say", a, "say", {"to": to, "body": _body(a.get("body"), "room_say")})

    def _room_seat_op(self, who, a):
        """P37-21: the seat form of room_seat, start|stop|recover|rename of one named seat, to the room's seat_op endpoint."""
        name, op = a.get("seat"), a.get("op")
        if not isinstance(name, str) or not name or op not in steward_seat.SEAT_OPS:
            raise ToolError(f"room_seat: the seat form takes seat (a seat's name) and op, one of {list(steward_seat.SEAT_OPS)}")
        if (other := sorted(k for k in ("role", "fresh", "vendor", "models") if k in a)):
            raise ToolError(f"room_seat: give role (with fresh, vendor, models) or seat with op, not both; got {other} with seat")
        own = steward_seat.SEAT_OPS[op]
        if (stray := sorted(k for k in ("generation", "force", "action", "resume", "terminal", "to", "at_boot") if k in a and k not in own)):
            raise ToolError(f"room_seat: {op} does not take {stray}; it takes {list(own)}")
        body = {"seat": name, "op": op, **{k: a[k] for k in own if k in a}}
        if op == "rename":
            if type(body.get("to")) is not str or not body["to"]:
                raise ToolError("room_seat: rename needs to, the seat's new name")
        elif op != "start" and type(body.get("generation")) is not int:
            raise ToolError(f"room_seat: {op} needs generation, the whole number read in the room's roster")
        if op == "recover" and body.get("action") not in ("fresh", "resume"):
            raise ToolError("room_seat: recover needs action, fresh or resume")
        if any(type(body[k]) is not bool for k in ("resume", "terminal", "force", "at_boot") if k in body):
            raise ToolError("room_seat: resume, terminal, force and at_boot are true or false")
        return self._steward_call(who, "room_seat", a, "seat_op", body, label="seat_op",
                                  named={k: body[k] for k in ("seat", "op", "generation", "to", "at_boot") if k in body})

    def _room_seat(self, who, a):
        self._steward_gate(who, "room_seat")
        if "seat" in a or "op" in a:
            return self._room_seat_op(who, a)
        role = a.get("role")
        if role not in steward_seat.REQUIRED:
            raise ToolError(f"room_seat: role is one of {list(steward_seat.REQUIRED)}")
        fresh = a.get("fresh", False)
        if not isinstance(fresh, bool) or (fresh and role != "OC"):
            raise ToolError("room_seat: fresh is true or false, and true only for role OC")
        vendor, models = a.get("vendor"), a.get("models")
        if vendor is not None and vendor not in steward_seat.VENDORS:
            raise ToolError(f"room_seat: vendor is one of {list(steward_seat.VENDORS)}")
        if models is not None and (vendor is None or not isinstance(models, dict) or set(models) - {vendor}
                                   or not all(isinstance(m, str) and m for m in models.values())):
            raise ToolError("room_seat: models needs vendor, and is {vendor: model id} for that vendor only")
        pick = {"vendor": vendor, **({"models": models} if models is not None else {})} if vendor else {}
        return self._steward_call(who, "room_seat", a, "seat_missing_role", {"role": role, **({"fresh": True} if fresh else {}), **pick},
                                  label="seat", named={"vendor": vendor} if vendor else None)

    def _room_stop_oc(self, who, a):
        self._steward_gate(who, "room_stop_oc")
        generation = a.get("generation")
        if type(generation) is not int:
            raise ToolError("room_stop_oc: generation is a whole number")
        return self._steward_call(who, "room_stop_oc", a, "stop_oc", {"generation": generation}, label="stop_oc",
                                  named={"generation": generation})

    def _room_overrule_preview(self, who, a):
        self._steward_gate(who, "room_overrule_preview")
        approval = a.get("approval")
        if not isinstance(approval, str) or not approval:
            raise ToolError("room_overrule_preview: approval is the id the OC flagged")
        return self._steward_call(who, "room_overrule_preview", a, "overrule_preview", {"approval": approval}, label="overrule_preview",
                                  named={"approval": approval})

    def _room_overrule(self, who, a):
        self._steward_gate(who, "room_overrule")
        approval, sha, finding = a.get("approval"), a.get("call_sha256"), a.get("finding")
        if not isinstance(approval, str) or not approval:
            raise ToolError("room_overrule: approval is the id the preview showed")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ToolError("room_overrule: call_sha256 is the 64-hex hash the preview showed")
        if not isinstance(finding, str) or not finding.strip():
            raise ToolError("room_overrule: finding is one non-empty line")
        return self._steward_call(who, "room_overrule", a, "overrule", {"approval": approval, "call_sha256": sha, "finding": finding},
                                  label="overrule", named={"approval": approval, "call_sha256": sha})

    def _room_push(self, who, a):
        """orch#144 S6b: the Steward asks a linked room to submit a push on its own broker credential. The target is checked here with the
        broker's own grammar before any call; the answer must repeat the destination, commit and ref named (steward_push)."""
        from pushbroker.policy import Refused, target
        self._steward_gate(who, "room_push")
        body = {key: a[key] for key in steward_push.PUSH_KEYS if key in a}
        try:
            owner, repo, commit, ref, _ = target(body)
        except Refused as error:
            raise ToolError(f"room_push: {error}") from None
        return self._steward_call(who, "room_push", a, "push", body, label="push",
                                  named={"destination": f"{owner}/{repo}", "commit_oid": commit, "ref": ref})

    def _room_remote(self, who, a):
        """orch#144 S6b: the remote head of one ref of a linked room's bound repo, read through that room's broker credential."""
        from pushbroker.policy import Refused, read_target
        self._steward_gate(who, "room_remote")
        body = {key: a[key] for key in steward_push.READ_KEYS if key in a}
        try:
            owner, repo, ref = read_target(body)
        except Refused as error:
            raise ToolError(f"room_remote: {error}") from None
        return self._steward_call(who, "room_remote", a, "remote", body, label="remote", named={"destination": f"{owner}/{repo}", "ref": ref})

    def _room_git(self, who, a):
        """orch#144 S7b: one git op on a linked room's repo, judged by the Steward's rules and run by that room. Only the op's name and its
        argument names are checked here; the room renders, judges and rechecks `expect`. The answer must repeat the op (the echo)."""
        self._steward_gate(who, "room_git")
        op, args, expect = a.get("op"), a.get("args", {}), a.get("expect", {})
        if op not in sj.OPS:
            raise ToolError(f"room_git: op is one of {sorted(sj.OPS)}")
        if not isinstance(args, dict) or not isinstance(expect, dict):
            raise ToolError("room_git: args and expect are objects")
        return self._steward_call(who, "room_git", a, "git", {"op": op, "args": args, "expect": expect}, label="git", named={"op": op})

    def _steward_recover(self, who, a):
        """orch#138 case 1: this room's current OC holder asks the Steward room to recover the Steward's OC seat over this room's own link
        credential. No argument names the room, the role or the seat; the Steward's answer carries the same echo as room_seat."""
        if steward.is_steward_room():
            raise ToolError("steward_recover: the Steward room recovers a linked room's seat with room_seat")
        self._current_oc(who, "steward_recover", "this room's")
        receipt = a.get("receipt_id") or secrets.token_hex(16)
        return self._steward_result("steward_recover", steward.ROOM_ID, "recover", receipt, "seat_missing_role",
                                    lambda: steward_link.recover_steward_seat(receipt))

    def _room_lifecycle(self, who, a):
        """Start, stop or restart a registered room, or read whether a restart finished, through the switchboard with this room's own
        credential. A mutation is one receipt in this room's log (intent first); a 2xx that does not echo the request, or a call that never
        answered, stays PENDING and is reconciled with `status`, never rerun. `status` is a fresh read keyed to the launching op_id."""
        self._steward_gate(who, "room_lifecycle")
        op, room = a.get("op"), a.get("room")
        if op not in ("start", "restart", "stop", "hide", "configure", "unregister", "create", "discard", "resume", "move_home", "move_home_undo", "mode", "status", *READ_OPS):
            raise ToolError("room_lifecycle: op is start, restart, stop, hide, configure, unregister, create, discard, resume, move_home, move_home_undo, mode, status, "
                            "create_status, gh_account, accounts or creates")
        if op in READ_OPS:      # before the room requirement: these name no room
            return self._lifecycle_read(op, a)
        if op in NO_ROOM_OPS:
            room = CREATE_TARGET
        elif not isinstance(room, str) or room == steward.ROOM_ID:
            raise ToolError("room_lifecycle: room is a registered room's id; the Steward is never a target")
        if op == "status":
            return self._lifecycle_status(room, a)
        want = _lifecycle_want(op, a)
        if op == "mode" and not a.get("receipt_id"):      # a mode change names its receipt: never minted here, so a lost answer is reconciled by that id (REV 1419238)
            raise ToolError("room_lifecycle: mode needs an explicit receipt_id (32 lowercase hex) so its result can be reconciled and never repeated")
        receipt, reason = a.get("receipt_id") or secrets.token_hex(16), a.get("reason")
        if not (isinstance(receipt, str) and steward_link.RECEIPT_ID.fullmatch(receipt)):
            raise ToolError("room_lifecycle: receipt_id is 32 lowercase hex")
        if not (isinstance(reason, str) and 1 <= len(reason.strip()) <= 200):
            raise ToolError("room_lifecycle: reason is 1 to 200 characters; it is logged")
        state, first = steward_link.once(self.log, self.store, receipt, "room_lifecycle",
                                         steward_link.action_sha("room_lifecycle", room, {"op": op, "reason": reason.strip(), **want}))
        if state == steward_link.CHANGED:
            raise ToolError(f"room_lifecycle: receipt_id {receipt} was used for a different action; mint a new one")
        if state == steward_link.PENDING:
            raise ToolError(f"room_lifecycle: receipt_id {receipt} has an intent and no outcome, so the result is unknown; "
                            f"{_reconcile(op)}, do not rerun")
        if state == steward_link.SAME_DONE:
            return {"room": room, "receipt_id": receipt, "replayed": True, **({"create_id": want["create_id"]} if op in ON_CREATE_OPS else {}), **first}
        reason = approval_overrule.redacted(reason.strip())
        if not self._steward_summary(room, op, receipt, "requested", reason):      # the reason is on this room's record before anything moves
            steward_link.record_outcome(self.log, self.store, receipt, "refused", "the reason could not be logged; nothing was sent")
            raise ToolError(f"room_lifecycle: the reason could not be logged, so nothing was sent; receipt_id {receipt}")
        status, answer = self._lifecycle_call({"op": op, **({} if op in NO_ROOM_OPS else {"room": room}), "receipt_id": receipt,
                                               "reason": reason, **want}, receipt)
        if status >= 500 or (status < 300 and not _lifecycle_echoed(op, room, receipt, answer, want)):
            self._steward_summary(room, op, receipt, "unverified reply")
            said = answer.get("error") if isinstance(answer, dict) and isinstance(answer.get("error"), str) else ""
            raise ToolError(f"room_lifecycle: the switchboard answered {status} without the expected echo, so the result is unknown; "
                            f"receipt_id {receipt}; {_reconcile(op)}, do not rerun"
                            + (f"; it said: {approval_overrule.redacted(said)[:200]}" if said else ""))
        if status >= 300:
            detail = answer.get("error") if isinstance(answer.get("error"), str) else "no detail"
            steward_link.record_outcome(self.log, self.store, receipt, "refused", detail)
            self._steward_summary(room, op, receipt, f"refused {status}")
            raise ToolError(f"room_lifecycle: {op} of {room} refused ({status}): {detail[:300]}; receipt_id {receipt}")
        return self._lifecycle_done(op, room, receipt, status, answer)

    def _lifecycle_status(self, room, a):
        """A fresh read of whether a restart finished, keyed to the launching op_id. For a room an unregister just removed it answers 404
        by name, which proves only that the row is absent now: the credential and link revokes run after the row goes."""
        _only(a, ("op", "room", "op_id", "before"), "room_lifecycle status")
        body = {"op": "status", "room": room, **{k: a[k] for k in ("op_id", "before") if k in a}}
        status, answer = self._lifecycle_call(body)
        if status != 200:                  # the route's own refusal (an unknown room is a 404 by name), never a missing echo
            detail = answer.get("error") if isinstance(answer.get("error"), str) else "no detail"
            raise ToolError(f"room_lifecycle: status of {room} " + (f"refused ({status}): {detail[:300]}" if status < 500 else
                                                                     f"answered {status}, so the result is unknown: {detail[:300]}"))
        if answer.get("op") != "status" or answer.get("room") != room or answer.get("completion") not in (None, *COMPLETIONS):
            raise ToolError("room_lifecycle: the switchboard answered status without the expected echo, so the result is unknown")
        return {"room": room, "answer": answer}

    def _lifecycle_read(self, op, a):
        """P46-13: a read that names no room and takes no receipt. create_status {create_id}: the flow's record as the cockpit page reads it.
        gh_account {}: the login the Create form shows (and the Steward posts back as gh_confirm) and where gh's credential comes from, never
        a token. accounts {}: the push accounts' label and owner the form's dropdown lists, for the `account` field. creates {}: the newest 20
        creates with their full ids (P46-22), a pure read of the records folder. The route's own refusal keeps its words; an answer that does not repeat the op, or lacks the shape, is unknown, never a value."""
        _only(a, READ_OPS[op], f"room_lifecycle {op}")
        create_id = a.get("create_id")
        if op == "create_status" and not (isinstance(create_id, str) and steward_link.RECEIPT_ID.fullmatch(create_id)):
            raise ToolError("room_lifecycle: create_status takes create_id, 32 lowercase hex, from the create's answer")
        status, answer = self._lifecycle_call({"op": op, **({"create_id": create_id} if op == "create_status" else {})})
        if status != 200:
            detail = answer.get("error") if isinstance(answer.get("error"), str) else "no detail"
            raise ToolError(f"room_lifecycle: {op} " + (f"refused ({status}): {detail[:300]}" if status < 500 else
                                                        f"answered {status}, so the result is unknown: {detail[:300]}"))
        result = answer.get("result")
        if not (answer.get("op") == op and isinstance(result, dict)
                and (_gh_account_echoed(result) if op == "gh_account" else _accounts_echoed(result) if op == "accounts" else _creates_echoed(result) if op == "creates"
                     else answer.get("create_id") == create_id and _create_status_echoed(result, create_id))):
            raise ToolError(f"room_lifecycle: the switchboard answered {op} without the expected echo, so the result is unknown")
        return {"op": op, **({"create_id": create_id} if op == "create_status" else {}), "result": result}

    def _lifecycle_done(self, op, room, receipt, status, answer):
        """The outcome of an accepted, echoed mutation: an unregister that removed the
        row but left a credential or link file is PARTIAL (recorded and replayed as such, never green); everything else is ok."""
        if op == "create":      # the echo proved the reply names the room the registry made: from here on that id is the room
            room = answer["room"]
        if op in ON_CREATE_OPS:     # the view names the room the create registered, or null when it had none (the echo check proved it a string or null)
            room = answer["result"]["room_id"] or CREATE_TARGET
        leftover = (_unregister_leftover(answer["result"]) if op == "unregister" else
                    _create_leftover(answer["result"]) if op == "create" else
                    _discard_leftover(answer["result"]) if op == "discard" else
                    _resume_leftover(answer["result"]) if op == "resume" else
                    _move_leftover(answer["result"]) if op in ("move_home", "move_home_undo") else "")
        made = ({"create_id": answer["result"]["create_id"], "create_outcome": answer["result"]["outcome"]} if op == "create" else      # the flow's own words, beside the receipt's `outcome`
                {"create_id": answer["create_id"], "discard_outcome": answer["result"]["outcome"]} if op == "discard" else
                {"create_id": answer["create_id"], "create_outcome": answer["result"]["outcome"]} if op == "resume" else {})
        if leftover:
            steward_link.record_outcome(self.log, self.store, receipt, "partial", leftover)
            logged = self._steward_summary(room, op, receipt, "partial")
            return {"room": room, "receipt_id": receipt, "outcome": "partial", "detail": leftover, "steward_logged": logged, **made, "answer": answer}
        recorded = ({"created": room, "create_id": made["create_id"]} if op == "create" else {"discarded": made["create_id"]} if op == "discard" else
                    {"resumed": made["create_id"], "create_outcome": made["create_outcome"]} if op == "resume" else
                    {"mode": answer["result"]["mode"]["mode"]} if op == "mode" else {"op_id": answer["op_id"], "before": answer["boot_id_before"]})
        steward_link.record_outcome(self.log, self.store, receipt, "ok", json.dumps(recorded, separators=(",", ":")))
        logged = self._steward_summary(room, op, receipt, "accepted" if status == 202 else "done")
        return {"room": room, "receipt_id": receipt, "steward_logged": logged, **made, "answer": answer}

    def _lifecycle_call(self, body, receipt=None):
        """One call on the switchboard's fixed steward-room path with this room's own credential. -> (status, answer object)."""
        try:
            status, answer = steward_link.forward(body, steward_link.ROOM_PATH, steward_link.LIFECYCLE_TIMEOUT_S[body["op"]])
        except steward_link.StewardLinkError as e:
            if receipt:
                self._steward_summary(body.get("room", CREATE_TARGET), body["op"], receipt, f"failed: {e.kind}")
            raise ToolError(f"room_lifecycle: {e.kind}: {e}" + (f"; receipt_id {receipt}, result unknown, {_reconcile(body['op'])}, do not rerun"
                                                                if receipt else "")) from None
        return status, answer if isinstance(answer, dict) else {}

    def _steward_start(self, who, a):
        """orch#138 case 2: this room's current OC holder starts a stopped Steward host. The room runs the installed task script itself;
        no argument reaches it. This room's log gets the one safe-summary record, as for every Steward call."""
        if steward.is_steward_room():
            raise ToolError("steward_start: the Steward room is the thing being started")
        self._current_oc(who, "steward_start", "this room's")
        receipt = secrets.token_hex(16)
        try:
            out = steward_start.start()
        except steward_start.StartError as e:
            self._steward_summary(steward.ROOM_ID, "start", receipt, "failed")
            raise ToolError(f"steward_start: {e}") from None
        return {"room": steward.ROOM_ID, "receipt_id": receipt, "steward_logged": self._steward_summary(steward.ROOM_ID, "start", receipt, out["outcome"]),
                **out}

    def _second_read(self, who, a):
        """P23-6A: the OC opens and cancels through the Steward gate; the reviewer's packet and answer are bound inside Reads."""
        op = a.get("op")
        if op not in second_read.OPS:
            raise ToolError(f"second_read: op must be one of {list(second_read.OPS)}")
        extra = sorted(set(a) - {"op"} - second_read.OPS[op])
        if extra:
            raise ToolError(f"second_read: op {op} takes {sorted(second_read.OPS[op])}, not {extra}")
        if op in ("start", "cancel"):
            self._steward_gate(who, "second_read")
        elif not steward.is_steward_room() or getattr(who, "role", "current") != "current":
            raise ToolError("second_read: only the Steward room's current reviewer occupant answers a read")
        if self.reads is None:
            raise ToolError("second_read: the read service is not running on this daemon")
        try:
            return getattr(self.reads, op)(chair_of(self._me(who)[0]), getattr(who, "generation", None),
                                           {k: v for k, v in a.items() if k != "op"})
        except second_read.ReadError as e:
            raise ToolError(f"second_read: {e.detail}") from None

    def _receipts(self, who, a):
        pick, session, limit = a.get("chair"), a.get("session"), a.get("limit", 20)
        if any(v is not None and not isinstance(v, str) for v in (pick, session)) or not isinstance(limit, int) \
                or isinstance(limit, bool):
            raise ToolError("receipts: chair and session are strings, limit an integer")
        chair = chair_of(pick or self._me(who)[0])
        events = self.log.by_kind(receipts.EVENT, arc=self._arc(chair), chair=chair)       # SQLite: an old receipt may be evicted
        newest = next((e["meta"]["session_id"] for e in reversed(events) if e["meta"].get("chair") == chair), None)
        seating = getattr(self.occupancy, "seating", None)
        where = seating.workspace(chair) if seating is not None else None
        path = transcript.transcript_path(where, session or newest) if where and (session or newest) else None
        vendor = getattr((getattr(self.occupancy, "adapters", None) or {}).get(chair), "vendor", "claude")
        out = receipts.compare(events, chair, session, path if vendor == "claude" else None, limit)
        if vendor != "claude" and "transcript" in out:      # the comparison parses Claude JSONL; a rollout would give a false delta
            out["transcript"] = f"not compared: {chair} is a {vendor} chair and this check reads Claude transcripts only"
        return out

    def _say(self, who, a):
        chair, me = self._me(who)
        kind = a.get("kind", "say")
        if kind not in SAY_KINDS:
            raise ToolError(f"say: kind must be one of {list(SAY_KINDS)}")
        try:
            foreign = letters_out.target(a.get("to"))          # T3 S2c3b: one name@<another room's tag>, flag on only
        except letters_out.Refusal as e:
            raise ToolError(f"say: {e}") from e
        if foreign and kind != "say":
            raise ToolError("say: a letter to another room is a plain say, not a report")
        to_huddle = a.get("to") in (huddle.ADDRESS, [huddle.ADDRESS])
        if to_huddle:                      # one address for the group; the room expands it from the arc's members
            try:
                to, prefix = huddle.route(self._arc(chair), chair_of(chair))
            except huddle.HuddleError as e:
                raise ToolError(f"say: {e}") from e
        else:
            to = [foreign.address] if foreign else _addresses(a.get("to"), "say", chair)
        _refuse_unavailable("say", to)
        if roomconfig.PHONE in to:
            if to != [roomconfig.PHONE]:
                raise ToolError("say: phone is the owner's Telegram chat; send it alone, not beside other addresses")
            if chair not in roomconfig.current().holders("OC", self._arc(chair)):
                raise ToolError("say: only an OC holder sends to phone")
            if self.phone is None:
                raise ToolError("say: the phone bridge is not running on this room")
        if roomconfig.DESKTOP in to:
            if to != [roomconfig.DESKTOP]:
                raise ToolError("say: desktop is the owner's Windows toast; send it alone, not beside other addresses")
            if chair not in roomconfig.current().holders("OC", self._arc(chair)):
                raise ToolError("say: only an OC holder sends to desktop")
            if self.desktop is None:
                raise ToolError("say: the desktop notice service is not running on this room")
            if not self.desktop.ready():
                raise ToolError("say: desktop not sent: the cockpit frame is not polling this room, so no toast could show")
        # oc#141: an OC's message to the owner carries the owner's cap; every other say keeps the chairs' discipline cap.
        to_jake = to == ["jake"] and chair in roomconfig.current().holders("OC", self._arc(chair))
        body, refs = _body(a.get("body"), "say", config.JAKE_BODY_CAP if to_jake else BODY_CAP), _refs(a, "say")
        raw_body, command_id = body, _opt_str(a, "command_id", "say")
        if command_id == "":
            raise ToolError("say: command_id is empty; omit it or give a non-empty id")
        alert = a.get("alert")
        refused = jake_say.check(self.store, chair, self._arc(chair), to, refs, alert, huddle=to_huddle)     # P57-5: SOP #1 at the owner-directed send
        if refused:
            raise ToolError(refused)
        if to_huddle:
            body = prefix + body
        if getattr(who, "role", "current") != "candidate" and self.capped is not None and self.capped(chair):
            body = CAPPED_SAY + body               # oc g61 room:43560: the room's stamp, so no chair works from it
        if self.occupancy and not self.occupancy.say_allowed(who, to, body):
            if getattr(who, "role", None) == "candidate":
                why = self.occupancy.candidate_ack_why(who, body)
                hint = (f"a candidate says only its boot ack, to room{f' (not booted: {why})' if why else ''}: send the "
                        "handoff ack after your `booted` line succeeds")
            else:
                hint = f"a predecessor says only to {chair} or @OC"
            raise ToolError(self.occupancy.lease_denies(who, f"say to {', '.join(to)}") + f"; {hint}")
        chair = me
        if foreign:
            if command_id:
                raise ToolError("say: command_id is only for a say that is room-local and not a boot ack")
            try:
                return letters_out.send(self.log, self.store, chair, self._arc(chair), foreign, body, refs, cap=BODY_CAP)
            except letters_out.Refusal as e:
                raise ToolError(f"say: {e}") from e
        plan = self._relay_plan(chair, to, "say")      # validates, writes nothing: classification precedes every relay effect
        # Step 2 landing 1: a room-local say (no relay file, no mirror skip, no phone, no boot ack) is one transaction.
        local = plan is None and roomconfig.PHONE not in to and roomconfig.DESKTOP not in to and chair != "jake" and not raw_body.strip().startswith("booted ")
        if command_id and not local:
            raise ToolError("say: command_id is only for a say that is room-local and not a boot ack")
        files, relay_skipped = ([], None) if local else self._relay_effects(plan, chair, to, kind, body)
        meta = self._stamp(chair, dict(_meta(files, to, getattr(who, "chair", who)) or {},
                                       **({"relay_skipped": relay_skipped} if relay_skipped else {}),
                                       **({"huddle": True} if to_huddle else {}), **({"alert": True} if alert else {})), who)
        if self.requests is not None and getattr(who, "generation", None) is not None:
            meta = dict(meta or {}, handoff_generation=who.generation, handoff_at=self.requests.clock(),
                        **self.requests.exchange_result_meta(who, to, raw_body))
        replayed = False
        if local:
            try:
                ev, replayed = commands.say_command(self.log, self.store, principal=chair, arc=self._arc(chair), kind=kind,
                                                    to=to, refs=refs, body=raw_body, stamped_body=body, huddle=to_huddle,
                                                    meta=meta, command_id=command_id, generation=getattr(who, "generation", None))
            except commands.CommandConflict as e:
                raise ToolError(f"say: {e}") from e
        else:
            ev = db.record(self.log, self.store, frm=chair, to=to, kind=kind, body=body, arc=self._arc(chair), refs=refs,
                           meta=meta)
        out = {"id": ev["id"], "to": ev["to"], "kind": kind, "relayed": files,
               **({"relay_skipped": relay_skipped} if relay_skipped else {}), **({"replayed": True} if replayed else {})}
        if roomconfig.PHONE in to:
            out.update(self._send_phone(chair, ev, body))
        if roomconfig.DESKTOP in to:
            self.desktop.add(ev)
            out["queued"] = True          # queued for the frame's next poll; the room reports NOT PICKED UP if none comes
        boot = self.occupancy.boot_ack(who, body, ev["id"]) if self.occupancy else None
        if boot is not None:
            out["boot"] = boot                    # oc#49: the echo says whether this say released the ignition's fence
        return out

    def _send_phone(self, chair, ev, body):
        """The delivery half of `say to=phone` (oc#201). The say is already logged; a failed send is a say from the room to
        the sender, so the failure is read where the sender reads its mail, not buried in the log."""
        try:
            self.phone.send(body, ev["id"])
        except telegram.TelegramUnconfirmed as e:        # it may have gone: never say "not delivered"
            db.record(self.log, self.store, frm="room", to=[chair], kind="say", arc=self._arc(chair),
                      body=f"DELIVERY UNCONFIRMED to phone ({ev['id']}): {e}", refs=[ev["id"]],
                      meta={"event": "telegram_send_unconfirmed", "bridge": "telegram"})
            return {"delivered": False, "unconfirmed": True, "phone_error": str(e)}
        except telegram.TelegramError as e:
            db.record(self.log, self.store, frm="room", to=[chair], kind="say", arc=self._arc(chair),
                      body=f"NOT DELIVERED to phone ({ev['id']}): {e}", refs=[ev["id"]],
                      meta={"event": "telegram_send_failed", "bridge": "telegram"})
            return {"delivered": False, "phone_error": str(e)}
        return {"delivered": True}

    def _ask(self, chair, a, subject=None, ask_type=DECISION, config_grant=False):
        """`subject`: a label the room's own caller sets (the approval ladder, oc#53), so a reader never takes authority
        from a first line cut to 200 characters. Not a tool argument: a chair's own ask keeps the derived subject.
        `ask_type` (oc#55): stamped into meta. A chair's ask is a DECISION; the ladder passes APPROVAL.
        `config_grant` (cc1#8): a flag the ladder stamps on an ask of class "config surface" (a plain one-time @OC approval
        since oc#267; no grant object rides with it). The Desk never answers one, even under its lease (desk_may_answer_oc)."""
        who, chair = chair, self._me(chair)[1]
        items = ask_items(a)
        sender = chair_of(chair)
        steward_class = a.get("steward_class")
        if steward_class is not None and steward_class not in steward_link.CLASSES:
            raise ToolError(f"ask: steward_class is one of {list(steward_link.CLASSES)}")
        to = _addresses(a.get("to"), "ask", sender)
        if roomconfig.PHONE in to:
            raise ToolError("ask: phone does not receive asks; use say to=phone")
        if roomconfig.DESKTOP in to:
            raise ToolError("ask: desktop does not receive asks; use say to=desktop")
        _refuse_unavailable("ask", to)
        with ASK_LOCK:      # numbering through record: a decision ask to the owner takes the Desk's next tags (retag), never a repeat
            if ask_type == DECISION and "jake" in to:
                items = retag(self.store, items)
            body, refs = _body("\n".join("- " + i for i in items), "ask"), _refs(a, "ask")
            files, relay_skipped = self._relay_out(chair, to, "ask", body, "ask")
            ev = db.record(self.log, self.store, frm=chair, to=to, kind="ask", body=body, arc=self._arc(chair), refs=refs,
                           meta=self._stamp(chair, dict(_meta(files, to, sender) or {}, ask_type=ask_type,
                                                        **({"config_grant": True} if config_grant else {}),
                                                        **({"relay_skipped": relay_skipped} if relay_skipped else {})), who),
                           **({"subject": subject} if subject else {}))
        if steward_class and "jake" in ev["to"]:      # G28 S2: the ask is durable; the Steward hears of a mandate-class one off this thread
            steward_emit.emit(self.log, self.store, self._arc(chair), "jake_ask",
                              {"ask_ref": ev["id"], "steward_class": steward_class, "chair": sender, "summary": items[0].partition("\n")[0][:400]})
        return {"id": ev["id"], "to": ev["to"], "items": len(items), "tags": item_tags(items), "relayed": files,
                **({"relay_skipped": relay_skipped} if relay_skipped else {})}

    def _relay_out(self, chair, to, kind, body, tool):
        """The bridge OUT, planned then done: `_relay_plan` validates and decides, `_relay_effects` writes."""
        return self._relay_effects(self._relay_plan(chair, to, tool), chair, to, kind, body)

    def _relay_effects(self, plan, chair, to, kind, body):
        """The only part of the bridge OUT that writes. -> (files, skipped) for the plan `_relay_plan` made."""
        if plan is None:
            return [], None
        what, arg = plan
        if what == "skip":
            db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                      body=f"Owner relay mirror skipped: {arg}",
                      meta={"event": "relay_mirror_skipped", "chair": chair, "reason": arg})
            return [], arg
        occ = self.occupancy
        try:
            with contextlib.ExitStack() as held:
                if occ is not None:
                    # The plan was made without the chair's lock, so a spawn, handoff or recovery may have admitted a recipient
                    # since: its lock serializes with that admission (the store lock is not held, so no order inversion),
                    # and a recipient the room now owns is dropped. Its mail stays in the log for the occupant (R1). Every
                    # recipient is locked and checked, never a registry snapshot: a name that became a chair after the plan
                    # was made is exactly the one to catch (chair_lock takes a name before any adapter exists).
                    for r in sorted(arg):
                        held.enter_context(occ.chair_lock(r))
                    arg = [r for r in arg if not occ.room_owned(r)]
                    if not arg:
                        return [], None
                return bridge.relay_out(self.relay_root, self._arc(chair), chair, arg, kind, body), None
        except bridge.BridgeError as e:
            raise ToolError(f"{self._tool_of(kind)}: not sent: {e}") from e

    @staticmethod
    def _tool_of(kind):
        return "ask" if kind == "ask" else "say"

    def _relay_plan(self, chair, to, tool):
        """The bridge OUT's decision, with no effect. -> None when every recipient is in the room, ("skip", reason) for a
        the owner mirror with no inbox, or ("send", recipients). Refusals raise here, before anything is written. With the bridge
        off (config.BRIDGE_ENABLED, frozen at boot) a recipient the room can't reach is refused by name, before anything is recorded: a say to it would be a
        success that reaches nobody (Project Canon §0.4; oc g53 room:35675). jake is the Desk, in the log either way.

        A guest (oc#202) is the room's, never a relay address. A relay instance declared later under a guest's name is refused
        by name, bridge on or off: the name would mean two recipients."""
        qualified_targets(to, tool, self.guests, self.occupancy)
        to = [_resolve(a) if roomconfig.split_address(a)[1] else a for a in to]
        guests = self.guests.names() if self.guests else frozenset()
        if guests and self.declared:
            both = sorted(a for a in to if a in guests and a in self.declared(self._arc(chair)))
            if both:
                raise ToolError(f"{tool}: not sent: {', '.join(both)} is both a guest and a declared relay instance")
        dead = sorted(a for a in to if a in guests and not self.guests.live(a))
        if dead:
            raise ToolError(f"{tool}: not sent: {', '.join(dead)} is a revoked guest and reads nothing")
        removed = sorted(a for a in to if a in hidden_seats.load())
        if removed:        # oc#222: no claim about relay traffic from outside the room; this is the room's own send
            raise ToolError(f"{tool}: not sent: {', '.join(removed)} was removed from the room roster by OC "
                            "(`seat op=restore` lifts it)")
        if not self.relay_root and config.BRIDGE_ENABLED:
            return None
        # An open seat is the room's, spawned or not: its mail waits in the log for the first occupant (bridge.open_seats).
        names = (self.chairs.names() if self.chairs else set()) | set(bridge.open_seats(self.store))
        if self.occupancy is not None:
            # A chair whose relay seat is declared is the relay's only while the room does not own it (relay_seated; R1):
            # a stopped room chair stays the room's until an aborted migration hands the name back, so a declaration never
            # redirects its mail to a file. Live 9-23: every @OC ask from cc5 died at L4 behind the retired oc chair's
            # credential (oc _550).
            names = {n for n in names if not self.occupancy.relay_seated(n)}
        names |= guests
        # A role crosses as a file to each holder that is still a relay seat; a holder seated in the room reads it
        # there. A chair's predecessor is in the room too: mail to `<chair>.prev` is never a relay file.
        sender = chair_of(chair)
        expanded = list(dict.fromkeys(h for a in to for h in (resolved([a], sender).get(a, []) if
                                                              roomconfig.ROLE_ADDRESS.fullmatch(a) or roomconfig.TEAM_ADDRESS.fullmatch(a)
                                                              else [_resolve(a)])))
        recipients = bridge.relay_addresses(expanded, names | {prev(n) for n in names})
        if not config.BRIDGE_ENABLED:
            unreachable = [r for r in recipients if r != "jake"]
            if unreachable:
                raise ToolError(f"{tool}: not sent: {', '.join(unreachable)} {'is' if len(unreachable) == 1 else 'are'} "
                                "not in the room, and the relay bridge is off")
            return None
        if not recipients:
            return None
        arc = self._arc(chair)
        known = self.declared(arc) if self.declared else {}          # {} (no file, or none declared) checks nothing
        unknown = [r for r in recipients if known and r not in known and r not in roomconfig.RESERVED]
        if unknown:
            raise ToolError(f"{tool}: not sent: {', '.join(unknown)} is not a chair, role, room, huddle, phone or an "
                            f"instance declared on {arc}")
        if recipients == ["jake"] and not os.path.isdir(os.path.join(self.relay_root, arc, "inbox")):
            return "skip", f"no inbox on {arc}"
        return "send", recipients

    def _admin_close(self, who, chair, target, disp, a):
        """oc#55 (cxc2 room:21881): an ask to jake is the owner's to answer, or its addressees'. Anyone may withdraw it, and
        a CURRENT OC or DESK holder may also close a DECISION ask administratively (done|answered|deferred, a reason as
        body), its own included. -> the roles it closes under, or None when this is no administrative close. What it
        will not record it refuses by name, so an answer never succeeds and closes nothing (Project Canon §0.4)."""
        if "jake" not in (target.get("to") or []) or disp == "withdrawn" or bridge._addressed_to(target, chair):
            return None
        ref, cfg = target["id"], roomconfig.current()
        target_arc = target.get("arc") or config.ROOM_ARC
        roles = [r for r in role_table.with_behavior("closes_jake_asks") if chair_of(chair) in
                 cfg.holders(r, "*" if r == "DESK" else target_arc)]
        if getattr(who, "role", "current") != "current" or not roles:
            raise ToolError(f"answer: {ref} is the owner's to answer. A current OC or DESK holder may close it (done, answered "
                            f"or deferred, the reason as body), and anyone may withdraw it")
        if ask_type_of(target) != DECISION:
            raise ToolError(f"answer: {ref} is an approval ask; OC or DESK closes only decision asks, never an approval")
        if disp not in ADMIN_CLOSE:
            raise ToolError(f"answer: closing {ref} for the owner is one of {list(ADMIN_CLOSE)}, not {disp!r}")
        if not (_opt_str(a, "body", "answer") or "").strip():
            raise ToolError(f"answer: closing {ref} for the owner needs the reason as body")
        return roles

    def _answer(self, who, a):
        chair = self._me(who)[1]
        ref, disp = a.get("ref"), a.get("disposition")
        if disp not in DISPOSITIONS:
            raise ToolError(f"answer: disposition must be one of {list(DISPOSITIONS)}")
        target = self.store.get(ref) if isinstance(ref, str) else None          # hot, else read back from SQLite: an old ask is still an ask
        if not target or not ref.startswith("room:") or target.get("kind") != "ask":
            raise ToolError(f"answer: {ref!r} is not an ask in the room log")
        admin = self._admin_close(who, chair, target, disp, a)
        # The asker is the CHAIR, never a generation: `c1.prev`'s ask is c1's.
        mine = chair_of(target.get("from") or "") == chair_of(chair)
        if mine and disp != "withdrawn" and not admin:
            # An escalated tool call holds on this ask; the asker answering it is a chair approving itself.
            raise ToolError(f"answer: {ref} is your own ask; it is answered by {target.get('to')}, not by you. "
                            f"You may only withdraw it (disposition withdrawn, the reason as body)")
        # QCA F1 (room:143298): an answer comes from whoever was asked, or the owner. A DESK holder may answer an @OC ask only
        # where approve.py counts it (desk_may_answer_oc, cc1#8); a bystander's answer would block the real one.
        if disp != "withdrawn" and not admin and chair != "jake" and not bridge._addressed_to(target, chair) and not (
                chair_of(chair) in roomconfig.current().holders(
                    role_table.with_behavior("stands_in_for_escalations")[0], target.get("arc") or config.ROOM_ARC)
                and desk_may_answer_oc(target, self.desk_lease)):
            raise ToolError(f"answer: {ref} is addressed to {target.get('to')}, not to you. "
                            f"You may only withdraw it (disposition withdrawn, the reason as body)")
        # Anyone may withdraw any open ask (the owner, oc _934), never without a reason. `withdrawn` is a deny word to
        # approve.py and the asker's word never counts there, so a withdrawal can end an escalation but never allow it.
        if disp == "withdrawn" and not (_opt_str(a, "body", "answer") or "").strip():
            raise ToolError(f"answer: withdrawing {ref} needs the reason as body")
        body = _opt_str(a, "body", "answer") or disp
        tag = _opt_str(a, "tag", "answer")
        if tag is not None and tag not in {it["tag"] for it in parse_ask(target.get("body") or "")[0]}:
            raise ToolError(f"answer: {ref} has no item {tag!r}")
        with self._answer_lock:
            # An item answer blocks a second answer to that item and to the whole ask; a whole-ask answer
            # blocks everything after it. What counts is desk.answered's (oc#87): on an ask to jake, an answer the
            # Desk ignores blocks nothing, or its row could never be closed. The answers come from the log's answer_refs.
            first = answered(self.log.answers_of(ref), target, tag)
            if first:
                raise ToolError(f"answer: {ref}{'#' + tag if tag else ''} already answered by {first.get('from')} at "
                                f"{_et_hm(first.get('ts'))} ({first['id']}, {(first.get('meta') or {}).get('disposition')})")
            # An answer goes to the asker. A withdrawal goes to whoever was asked, the asker and oc, so nothing is
            # removed without them being told (the owner, room:5009).
            to = ([target["from"]] if disp != "withdrawn" else
                  list(dict.fromkeys([*(target.get("to") or []), target["from"], config.WITHDRAW_TOLD])))
            closed = {"administrative": True, "closed_by": chair, "role": admin} if admin else {}
            ev = db.record(self.log, self.store, frm=chair, to=to, kind="answer",
                           body=_body(body, "answer"), arc=self._arc(chair), refs=[ref],
                           meta=self._stamp(chair, dict({"disposition": disp}, **({"tag": tag} if tag else {}), **closed), who))
        return {"id": ev["id"], "answers": ref, "disposition": disp, **({"tag": tag} if tag else {})}

    def _title(self, who, a):
        """The caller's own chair's title (oc room:5029): the same rules and store as the owner's route, and never another
        chair's, since the only chair it can name is the one its credential verified."""
        chair = chair_of(self._me(who)[0])
        try:
            stored = titles.set_title(chair, a.get("title"))
        except titles.TitleError as e:
            raise ToolError(f"title: {e}") from e
        titles.record(self.log, self.store, self._arc(chair), chair, chair, stored)
        return {"chair": chair, "title": stored}

    def _review(self, who, a):
        """oc#72 (cxc2 room:21869): one step of a review's lifecycle, recorded in the log, where the due list is replayed
        from. reviews.checked owns every rule (the request names its paths and shas; a result names only those), so the
        list and this tool can never disagree about what a result may clear."""
        chair = chair_of(self._me(who)[0])
        if a.get("op") == "due":
            if set(a) != {"op"}:
                raise ToolError(f"review: op due takes only op; not taken {sorted(set(a) - {'op'})}")
            arc = self._arc(chair)
            return {"arc": arc, "due": reviews.project(self.store.bucket(("event", reviews.EVENT)), arc)["due"]}
        try:
            meta, same_as = reviews.checked(a, reviews.lifecycle(self.store.bucket(("event", reviews.EVENT)), self._arc(chair)),
                                            chair)
        except reviews.ReviewsError as e:
            raise ToolError(f"review: {e}") from e
        if meta is None:                                 # an exact repeat of a request: idempotent (oc room:22926)
            return {"id": same_as, "review_id": a["review_id"], "op": "request", "repeat": True}
        meta["requester" if meta["op"] == "request" else "reporter"] = chair
        n = len(meta["paths"])
        body = (f"review {meta['review_id']} requested: {n} path(s), {meta.get('subject') or 'no subject'}"
                if meta["op"] == "request" else f"review {meta['review_id']} {meta['status']}: {n} path(s)")
        ev = db.record(self.log, self.store, frm=chair, to=["room"], kind="system", body=body, arc=self._arc(chair),
                       meta=dict(meta, event=reviews.EVENT))
        return {"id": ev["id"], "review_id": meta["review_id"], "op": meta["op"], "paths": n}

    def _fable(self, who, a):
        """oc#186: a QCA holder's decisions on the Fable queue; room/fable.py owns the rules and carries them out."""
        chair = chair_of(self._me(who)[0])
        arc, op = self._arc(chair), a.get("op")
        if self.fable is None:
            raise ToolError("fable: this room does not run Fable reviews")
        if chair not in roomconfig.current().holders("QCA", arc):
            raise ToolError(f"fable: only a QCA holder decides the Fable queue; {chair} holds no QCA role on {arc}")
        try:
            if op == "list":
                return {"arc": arc, "due": self.fable.listed(arc)}
            if op == "read":
                return self.fable.read(arc, a.get("path"), a.get("sha"))
            if op not in fable.OPS:
                raise ToolError(f"fable: op must be list, read or one of {list(fable.OPS)}")
            return self.fable.decide(chair, arc, op, a.get("path"), a.get("sha"), a.get("reason"), a.get("focus"))
        except (fable.FableError, reviews.ReviewsError) as e:
            raise ToolError(f"fable: {e}") from None

    def _memory(self, who, a):
        """oc#190: a proposal, OC's ruling on it, or the Desk's write; room/memory.py owns the checks and the write."""
        chair = chair_of(self._me(who)[0])
        arc, op, cfg = self._arc(chair), a.get("op"), roomconfig.current()
        if self.memory is None:
            raise ToolError("memory: this room does not take memory proposals")
        args = {k: v for k, v in a.items() if k != "op"}
        try:
            if op == "list":
                self._unknown(args, (), op)
                return {"proposals": self.memory.listed()}
            if op == "propose":
                return self.memory.propose(chair, arc, args)      # memory.check refuses any other field by name
            if op == "rule":
                if chair not in cfg.holders("OC", arc):
                    raise ToolError(f"memory: only an OC rules on a memory; {chair} holds no OC role on {arc}")
                self._unknown(args, ("id", "verdict", "why"), op)
                return self.memory.rule(chair, a.get("id"), a.get("verdict"), a.get("why"))
            if op == "write":
                if chair not in cfg.holders("DESK", "*") or chair in cfg.holders("OC", "*"):
                    raise ToolError(f"memory: only a DESK chair that does not hold OC writes a memory; {chair} can't")
                self._unknown(args, ("id",), op)
                return self.memory.write(chair, a.get("id"))
            raise ToolError("memory: op must be propose, rule, write or list")
        except (memory.Refused, OSError) as e:
            raise ToolError(f"memory: {e}") from None

    @staticmethod
    def _unknown(args, allowed, op):
        """ToolError naming any key of `args` outside `allowed` (Project Canon §0.4: no key is a silent no-op)."""
        extra = sorted(set(args) - set(allowed))
        if extra:
            raise ToolError(f"memory: op {op} takes {list(allowed)}, not {extra}")

    def _seat(self, who, a):
        """oc#50: a seat change, with the caller's OWN chair as the principal (its credential verified it; the request
        names no authority). seatreg.Seats owns every rule, so this tool and the cockpit's route can never disagree."""
        if self.guests is not None and a.get("op") in ("remove", "restore") and isinstance(a.get("name"), str) \
                and a["name"] not in roomconfig.current().chairs:
            try:                                    # strict: a registry that will not read is a named refusal, never "not a guest"
                is_guest = a["name"] in self.guests.names(strict=True)
            except ValueError as e:                 # guests.GuestError
                raise ToolError(f"seat: {e}") from e
            if is_guest:
                return self._seat_guest(who, a)
        if self.seats is None:
            raise ToolError("seat: seat changes are not enabled on this daemon")
        try:
            by, op = chair_of(self._me(who)[0]), a.get("op")
            req = {k: v for k, v in a.items() if k != "op"}
            return self.seats.lifecycle(by, op, req) if op in ("start", "stop", "recover", "cancel_handoff", "busy") else self.seats.apply(by, op, req)
        except seatreg.SeatError as e:
            raise ToolError(f"seat: {e.detail}") from e

    def _team(self, who, a):
        """P51-3: the team record's tool. The verified current OC on its own arc is the only caller; seatreg.Seats.team_record owns every
        rule (arc, unknown keys, remove with members, the stored-row echo), so this tool and a cockpit route could never disagree."""
        chair = self._current_oc(who, "team", "this arc's")
        if self.seats is None:
            raise ToolError("team: team changes are not enabled on this daemon")
        try:
            return self.seats.team_record(chair, a.get("op"), {k: v for k, v in a.items() if k != "op"})
        except seatreg.SeatError as e:
            raise ToolError(f"team: {e.detail}") from e

    def _hours(self, who, a):
        """P54-3d slice 1: the Claude hours audit (room/hoursbackfill.py owns the rules). The verified current OC on its own arc is
        the only caller. It credits nothing and writes nothing to the log or the arc record; its one write is the derived scan cache
        (room/hourscache.py). `cut` is checked, then echoed, so a later re-audit can be asked under the same one."""
        chair = self._current_oc(who, "hours", "this arc's")
        if a.get("op") == "codex":
            return self._hours_codex(chair, a)
        if a.get("op") == "seated":
            return self._hours_seated(chair, a)
        if a.get("op") != "audit":
            raise ToolError("hours: op is audit, codex or seated; no other op is built")
        extra = sorted(set(a) - {"op", "cut", "detail", "max_seconds"})
        if extra:
            raise ToolError(f"hours: op audit takes only cut, detail and max_seconds, not {extra}")
        cut, detail, budget = a.get("cut"), a.get("detail", False), a.get("max_seconds", 30)
        if type(budget) is not int or not 1 <= budget <= 300:
            raise ToolError("hours: max_seconds is a whole number from 1 to 300")
        now, cache, arc = time.time(), hourscache.Cache(), self._arc(chair)
        if cut is None:         # an unfinished scan resumes under its own cut, so the finished one has one audit_id, not one per call
            cut = agenthours._seconds(cache.pending.get(arc)) or now - hoursbackfill.CUT_S
        elif (cut := agenthours._seconds(cut)) is None or cut > now:
            raise ToolError("hours: cut is a past ISO instant such as 2026-12-11T22:00:00Z")
        cut = math.floor(cut)                           # whole seconds: the echoed cut is the one the filter and the digest used
        if not isinstance(detail, bool):
            raise ToolError("hours: detail is true or false")
        seating = getattr(self.occupancy, "seating", None)
        if seating is None:
            raise ToolError("hours: this daemon has no seating to name each chair's workspace")
        deadline = time.monotonic() + budget            # starts before the log read and the folder listing; audit() checks it between files and folders, not inside one read
        cfg = roomconfig.current()
        claude = [c for c, seat in cfg.chairs.items() if (cfg.arc_of(c) or self.arc) == arc and getattr(seat, "vendor", None) == "claude"]
        out = hoursbackfill.audit(self.log.hour_events(0, self.log.head()), arc=arc, cut=cut, detail=detail, chairs=claude,
                                  deadline=deadline, cache=cache, root=config.PROJECTS_DIR, vendor_of=lambda c: getattr(cfg.chairs.get(c), "vendor", None),
                                  path_of=lambda c, sid: transcript.transcript_path(seating.workspace(c), sid))
        return dict(out, max_seconds=budget)

    def _hours_seated(self, chair, a):
        """P54-3 step 0: the seated-minus-idle measurement (room/seatedhours.py owns the rules). Read-only, off the writer lock."""
        extra = sorted(set(a) - {"op", "t_minutes", "max_seconds", "quiet_from", "quiet_to"})
        if extra:
            raise ToolError(f"hours: op seated takes only t_minutes, max_seconds, quiet_from and quiet_to, not {extra}")
        minutes, budget = a.get("t_minutes", seatedhours.T_DEFAULT // 60), a.get("max_seconds", seatedhours.BUDGET_S)
        if type(minutes) is not int or not 1 <= minutes <= 60:
            raise ToolError("hours: t_minutes is a whole number from 1 to 60")
        if type(budget) is not int or not 1 <= budget <= 300:
            raise ToolError("hours: max_seconds is a whole number from 1 to 300")
        quiet = None
        if "quiet_from" in a or "quiet_to" in a:
            lo, hi = agenthours._seconds(a.get("quiet_from")), agenthours._seconds(a.get("quiet_to"))
            if lo is None or hi is None or hi <= lo:
                raise ToolError("hours: quiet_from and quiet_to are both ISO instants, quiet_to after quiet_from")
            quiet = (lo, hi)
        try:
            out = seatedhours.measure(self.log.path, t_seconds=minutes * 60, budget_s=budget, quiet=quiet)
        except seatedhours.Busy as e:
            raise ToolError(f"hours: {e}") from e
        return dict(out, op="seated", arc=self._arc(chair))

    def _hours_codex(self, chair, a):
        """P54-3e S2c: the Codex census (room/hourscodex.py owns the rules): the log's `turn` rows in the tracker's terms, beside the
        card's own stored Codex figure. Reads the log and the arc record; writes nothing."""
        extra = sorted(set(a) - {"op", "detail"})
        if extra:
            raise ToolError(f"hours: op codex takes only detail, not {extra}")
        detail = a.get("detail", False)
        if not isinstance(detail, bool):
            raise ToolError("hours: detail is true or false")
        arc = self._arc(chair)
        card = ((arcid.load().get(arc) or {}).get("work_hours") or {}).get("codex")
        upto = self.log.head()
        return dict(hourscodex.census(self.log.turn_events(upto), arc, card_hours=card, detail=detail), log_head=upto)

    def _claims(self, who, a):
        """P55-21: list a chair's open batch claims, or release one by a recorded decision. The verified current OC on its own arc is the only
        caller and decided_by is always "oc": it is never an argument. batches.release owns the rule, and this checks the chair, the open claim
        and the decision first, so every refusal names its cause."""
        chair, op, target = self._current_oc(who, "claims", "this arc's"), a.get("op"), a.get("chair")
        if op not in ("list", "release"):
            raise ToolError("claims: op is list or release; no other op is built")
        takes = {"op", "chair"} | ({"batch_id", "decision"} if op == "release" else set())
        if sorted(set(a) - takes):
            raise ToolError(f"claims: op {op} takes only {sorted(takes - {'op'})}, not {sorted(set(a) - takes)}")
        arc, cfg = self._arc(chair), roomconfig.current()
        if not isinstance(target, str) or target not in cfg.chairs or (cfg.arc_of(target) or self.arc) != arc:
            raise ToolError(f"claims: chair is a seat on your own arc ({arc}); {target!r} is not")
        rows = batches.unresolved(self.store, target)
        if op == "list":
            return {"chair": target, "arc": arc, "claims": rows}
        batch_id, ref = a.get("batch_id"), a.get("decision")
        if not isinstance(batch_id, str) or batch_id not in [r["batch_id"] for r in rows]:
            raise ToolError(f"claims: {batch_id!r} is not an open claim for {target}; its open claims are {[r['batch_id'] for r in rows]}")
        note = self.store.get(ref) if isinstance(ref, str) and ledger.ROOM_ID.fullmatch(ref) else None
        meta = (note or {}).get("meta") or {}
        mine = meta.get("event") == ledger.EVENT and roomconfig.canonical_chair(meta.get("chair")) == roomconfig.canonical_chair(chair) \
            and not (meta.get("none") or meta.get("retire"))                # a "no material change" row or a tombstone decides nothing
        from_owner = note and note.get("from") == "jake" and note.get("kind") in ("say", "answer")
        if not note or note.get("arc") != arc or not (mine or from_owner):
            raise ToolError("claims: decision is a room:N ref to a note of yours on this arc (not a none or retire row), or to a say or "
                            f"answer from the owner on this arc; {ref!r} is neither")
        released = batches.release(self.store, self.log, target, arc, batch_id, "oc", ref)
        if not released:
            raise ToolError(f"claims: batch {batch_id} was not released; nothing was recorded")
        return {"released": True, "chair": target, "batch_id": batch_id, "decision": ref, "decided_by": "oc", "event": released}

    def _seat_guest(self, who, a):
        """P46-38: `seat` remove / restore of a name that is a guest: remove UNSEATS it (the credential stops, the name stays), restore
        reseats it under the same name with a new token. Seat tool authority is seatreg's, which this path skips, so the verified current
        OC is checked here, and only `name` is taken. The echo carries the row and a fingerprint, never a token."""
        chair, op, name = self._current_oc(who, "seat", "this arc's"), a["op"], a["name"]
        self._guest_arc("seat", chair, name)
        extra = sorted(set(a) - {"op", "name"})
        if extra:
            raise ToolError(f"seat: op {op} on a guest takes only name, not {extra}")
        try:
            out = self.guests.revoke(name, by=chair, keep_name=True) if op == "remove" else self.guests.reseat(name, by=chair)
        except ValueError as e:                     # guests.GuestError, which says why
            raise ToolError(f"seat: {e}") from e
        except OSError as e:
            raise ToolError(f"seat: not saved: {e}") from e
        return {"op": op, "seat": name, "by": chair, "kind": "guest", "fingerprint": out.get("fingerprint"),
                "guest": next((r for r in self.guests.rows() if r["name"] == name), None)}

    def _worktree(self, who, a):
        """oc#148: the Desk's binding of a worktree to its builder (room/worktrees.py owns the rules). The Desk holder only,
        and the chair it names must be one the room seats: a binding that could never receive a comment is refused now."""
        chair, op = chair_of(self._me(who)[0]), a.get("op")
        if chair not in roomconfig.current().holders("DESK", "*"):
            raise ToolError(f"worktree: only the DESK holder binds worktrees; {chair} holds no DESK role")
        project = arcid.project(self._arc(chair))
        repo = (project or {}).get("repo_root") or str(config.PROJECT_DIR)
        path, owner = a.get("path"), _resolve(a.get("chair"))
        try:
            if op == "list":
                return {"bound": worktrees.bound(repo)}
            if op == "root":
                return {"root": worktrees.root()}
            if not isinstance(path, str) or not path:
                raise ToolError(f"worktree: op {op} needs a path")
            if op == "unbind":
                return {"worktree": path, "unbound": worktrees.unbind(repo, path)}
            if not isinstance(owner, str) or owner not in roomconfig.current().chairs:
                raise ToolError(f"worktree: {owner!r} is not a seated chair; the room has {sorted(roomconfig.current().chairs)}")
            return worktrees.bind(repo, path, owner, chair)
        except worktrees.WorktreeError as e:
            raise ToolError(f"worktree: {e}") from e

    def _list(self, who, a):
        """oc#177: a chair's list for the owner, or a read of the arc's open lists (room/lists.py owns the rules). The arc is the
        verified chair's; changing a list needs its publisher's chair, or the arc's OC."""
        chair = chair_of(self._me(who)[0])
        arc, op, ident = self._arc(chair), a.get("op"), a.get("id")
        if ident is not None and (not isinstance(ident, str) or not ident):
            raise ToolError("list: id must be a non-empty string")
        here = lists.rows(lists.events_of(self.store), arc)
        if op == "show":
            shown = [r for r in here if ident is None or r["id"] == ident]
            if ident is not None and not shown:
                raise ToolError(f"list: {ident!r} is not an open list in {arc}")
            return {"arc": arc, "lists": shown}
        if op not in ("publish", "close"):
            raise ToolError("list: op must be publish, close or show")
        current = next((r for r in here if r["id"] == ident), None)
        if ident is not None:
            if current is None:
                raise ToolError(f"list: {ident!r} is not an open list in {arc}")
            if chair != current["by"] and chair not in roomconfig.current().holders("OC", bridge.role_arc("OC", arc)):
                raise ToolError(f"list: {ident!r} is {current['by']}'s; only that chair or the arc's OC changes it")
        elif op == "close":
            raise ToolError("list: close needs an id")
        meta = {"event": lists.EVENT, "op": op, "chair": chair}
        if op == "publish":
            try:
                title, items = lists.check_publish(a)
            except lists.ListError as e:
                raise ToolError(f"list: {e}") from None
            ident = ident or "L" + secrets.token_hex(4)
            meta.update(id=ident, title=title, items=items)
        else:
            meta["id"], title = ident, current["title"]
        ev = db.record(self.log, self.store, frm=chair, to=["room"], kind="system", arc=arc, meta=meta,
                       body=f"list {'closed' if op == 'close' else 'published'}: {title}")
        out = {"id": ident, "arc": arc, "event": ev["id"], "action": op}
        return dict(out, items=[i["key"] for i in meta["items"]]) if op == "publish" else out

    def _cmds(self, who, a):
        """P23-80: the arc's OC posts commands for the owner's terminal, or any chair reads them (room/cmdtab.py owns the rules).
        The arc is the verified chair's. Nothing here runs a command."""
        chair = chair_of(self._me(who)[0])
        arc, op, ident = self._arc(chair), a.get("op"), a.get("id")
        if ident is not None and (not isinstance(ident, str) or not ident):
            raise ToolError("cmds: id must be a non-empty string")
        here = cmdtab.rows(cmdtab.events_of(self.store), arc)
        if op == "show":
            shown = [r for r in here if ident is None or r["id"] == ident]
            if ident is not None and not shown:
                raise ToolError(f"cmds: {ident!r} is not an active batch in {arc}")
            return {"arc": arc, "batches": shown}
        if op not in ("post", "clear"):
            raise ToolError("cmds: op must be post, clear or show")
        if chair not in roomconfig.current().holders("OC", bridge.role_arc("OC", arc)):
            raise ToolError("cmds: only the arc's OC posts or clears commands")
        current = next((r for r in here if r["id"] == ident), None)
        if ident is not None and current is None:
            raise ToolError(f"cmds: {ident!r} is not an active batch in {arc}")
        if op == "clear":
            if ident is None:
                raise ToolError("cmds: clear needs an id")
            ev = cmdtab.record(self.log, self.store, chair, arc, "clear", ident, current["title"])
            return {"id": ident, "arc": arc, "event": ev["id"], "action": "clear"}
        try:
            title, items = cmdtab.check_post(a)
            cmdtab.refuse_if_full(here, ident)
        except cmdtab.CmdError as e:
            raise ToolError(f"cmds: {e}") from None
        ident = ident or cmdtab.new_id()
        ev = cmdtab.record(self.log, self.store, chair, arc, "post", ident, title, items)
        return {"id": ident, "arc": arc, "event": ev["id"], "action": "post", "count": len(items)}

    def _progress(self, who, a):
        """P36-32: the arc's OC sets the Progress card for the owner, or any chair reads it (room/progress.py owns the rules). The
        arc is the verified chair's. The echo is read from the fold after the write, so a set that did not take cannot report success."""
        chair = chair_of(self._me(who)[0])
        arc, op = self._arc(chair), a.get("op")
        if op == "show":
            return {"arc": arc, "progress": progress.card(progress.events_of(self.store), arc)}
        if op not in ("set", "clear"):
            raise ToolError("progress: op must be set, clear or show")
        if chair not in roomconfig.current().holders("OC", bridge.role_arc("OC", arc)):
            raise ToolError("progress: only the arc's OC sets or clears the card")
        if op == "clear":
            extra = sorted(set(a) - {"op"})
            if extra:
                raise ToolError(f"progress: clear takes no other arguments, not {extra}")
            if progress.card(progress.events_of(self.store), arc) is None:
                raise ToolError(f"progress: {arc} has no card to clear")
            ev = progress.record(self.log, self.store, chair, arc, "clear", "card")
            return {"arc": arc, "event": ev["id"], "action": "clear"}
        try:
            title, rings = progress.check_set(a)
        except progress.ProgressError as e:
            raise ToolError(f"progress: {e}") from None
        ev = progress.record(self.log, self.store, chair, arc, "set", title, rings)
        stored = progress.card(progress.events_of(self.store), arc)
        if stored is None or stored["event"] != ev["id"]:
            raise ToolError(f"progress: the set of {arc} was recorded but the card does not read back")
        return {"arc": arc, "event": ev["id"], "action": "set", "progress": stored}

    def _directive(self, who, a):
        """P22-3/4: the arc's OC keeps the Standing Orders and Current Goals boards (room/directives.py owns the rules).
        The arc is the verified chair's; any chair reads its own arc's boards, only its OC holder writes; the owner's writes
        come through the cockpit."""
        chair = chair_of(self._me(who)[0])
        arc = self._arc(chair)
        args = {k: v for k, v in a.items() if k != "op"}
        if a.get("op") == "list":
            if args:
                raise ToolError("directive: list takes no other arguments")
            return directives.view(self.store, arc)
        if chair not in roomconfig.current().holders("OC", bridge.role_arc("OC", arc)):
            raise ToolError(f"directive: only the arc's OC keeps these boards; {chair} holds no OC here")
        try:
            return directives.write(self.store, self.log, arc, chair, {**args, "op": a.get("op")})
        except directives.DirectiveError as e:
            raise ToolError(f"directive: {e}") from None

    def _trash_prune(self, chair, a):
        """trash prune: a dry run for every chair. No seat executes one (P45): permanent deletion is the owner's answer, through
        trash op=request / op=empty, or a standing rule he approved. One summary row."""
        if a.get("prune") is not True or set(a) - {"prune", "execute"} or a.get("execute") not in (None, True, False):
            raise ToolError("trash: prune takes only prune=true and an optional boolean execute, no source")
        execute = a.get("execute") is True
        if execute:
            raise ToolError("trash: no seat deletes for good; file trash op=request (or op=empty, the Desk) for the owner's answer. "
                            "A dry run (no execute) is open to every chair")
        try:
            report = trash.prune(execute=False)
        except trash.TrashError as e:
            raise ToolError(f"trash: {e}") from e
        body = (f"Trash prune {'dry run' if not execute else 'executed'} ({report['days']} days): {report['candidates']['files']} candidates "
                f"({report['candidates']['bytes']} bytes), {report['deleted']['files']} deleted, {len(report['skipped'])} skipped, "
                f"{len(report['errors'])} errors")
        try:
            ev = db.record(self.log, self.store, frm=chair, to=["room"], kind="system", body=body, arc=self._arc(chair),
                           meta={"event": "trash_prune", **{k: v for k, v in report.items() if k not in ("skipped", "errors")},
                                 "skipped": len(report["skipped"]), "errors": len(report["errors"])})
        except Exception as e:
            return {**report, "audit_error": f"prune ran but its log row failed: {type(e).__name__}: {e}"}
        return {**report, "event": ev["id"]}

    def _trash_delete(self, chair, a):
        """P45-1. op request: a Delete-ticked seat that is not the Desk asks its Desk to delete trash/ entries for good (a say to the
        Desk holders). op empty: the Desk files the request for the owner (their Decision Desk item and the phone's buttons). Unticked
        seats do neither."""
        if a.get("op") in ("rule", "revoke"):
            return self._trash_rule(chair, a)
        if set(a) - {"op", "names"} or a.get("op") not in ("request", "empty"):
            raise ToolError('trash: op is "request", "empty", "rule" or "revoke"; request and empty take names (a list of trash/ entry names, or "all")')
        cfg = roomconfig.current()
        if not role_table.may_delete(cfg.permissions_of(chair)):
            raise ToolError(f"trash: {a['op']} needs the Delete permission, which {chair} does not hold")
        names, desk_holders = a.get("names"), list(cfg.holders("DESK", "*"))
        if not (names == "all" or isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)):
            raise ToolError('trash: names is "all" or a non-empty list of trash/ entry names')
        if self.deletes is None:
            raise ToolError("trash: this room runs no delete requests")
        if a["op"] == "empty":
            if chair not in desk_holders:
                raise ToolError("trash: only the Desk files a delete request for the owner; use op request to ask the Desk")
            try:
                return self.deletes.file(chair, names)
            except deletes.DeleteError as e:
                raise ToolError(f"trash: {e}") from e
        if chair in desk_holders:
            raise ToolError("trash: the Desk files its own with op empty")
        if not desk_holders:
            raise ToolError("trash: no Desk is seated to take the request")
        listing = "all" if names == "all" else json.dumps(names)
        ev = db.record(self.log, self.store, frm=chair, to=desk_holders, kind="say", arc=self._arc(chair),
                       body=f'{chair} asks you to delete from trash/ for good: {listing}. If you agree, call trash op=empty names={listing}.',
                       meta={"event": "trash_request"})
        return {"asked": desk_holders, "event": ev["id"]}

    def _trash_rule(self, chair, a):
        """P45-2. op rule (the Desk): file a standing cleanup rule for the owner's one approval; once approved it runs on its cadence with no
        further tap. op revoke (any Delete holder): end a rule, which only reduces power."""
        cfg = roomconfig.current()
        if not role_table.may_delete(cfg.permissions_of(chair)):
            raise ToolError(f"trash: {a['op']} needs the Delete permission, which {chair} does not hold")
        if self.rules is None:
            raise ToolError("trash: this room runs no standing rules")
        try:
            if a["op"] == "revoke":
                if set(a) != {"op", "id"} or not isinstance(a["id"], str):
                    raise ToolError("trash: revoke takes only id (the rule id)")
                refusal = self.rules.revoke(a["id"], chair)
                if refusal:
                    raise ToolError(f"trash: {refusal}")
                return {"revoked": a["id"]}
            fields = ("folder", "days", "glob", "every_h", "cap_files", "cap_bytes")
            if set(a) != {"op", *fields}:
                raise ToolError(f"trash: rule takes exactly {list(fields)}")
            if chair not in cfg.holders("DESK", "*"):
                raise ToolError("trash: only the Desk files a standing rule for the owner")
            return self.rules.file(chair, *(a[k] for k in fields))
        except prune_rules.RuleError as e:
            raise ToolError(f"trash: {e}") from e

    def _held_sessions(self):
        """The session ids this room holds, for the Temp route's live-owner refusal; None when they cannot be read (the route then
        refuses a scratchpad)."""
        try:
            return self.occupancy.live_thread_ids() if self.occupancy is not None else None
        except Exception:                      # noqa: BLE001 - unreadable liveness data refuses, whatever raised
            return None

    def _trash(self, who, a):
        chair = chair_of(self._me(who)[0])
        if "op" in a:
            return self._trash_delete(chair, a)
        if "prune" in a or "execute" in a:
            return self._trash_prune(chair, a)
        try:
            cfg = roomconfig.current()
            if not role_table.may_delete(cfg.permissions_of(chair)):
                raise trash.TrashError("moving into trash/ needs the Delete permission (the owner, P45-1)")
            source = a.get("source")
            if trash.is_temp_source(source):          # project first: only a path outside the project and under the real Temp root
                moved = trash.move_temp(source, held=self._held_sessions())
            else:
                moved = trash.move(source, bound=[], lifted=True)
        except trash.TrashError as e:
            raise ToolError(f"trash: {e}") from e
        try:
            ev = db.record(self.log, self.store, frm=chair, to=["room"], kind="system",
                           body=f"Trash moved {moved['source']} to {moved['destination']}", arc=self._arc(chair),
                           meta={"event": "trash_move", **moved})
        except Exception as e:
            return {**moved, "audit_error": f"move succeeded but its log row failed: {type(e).__name__}: {e}"}
        return {**moved, "event": ev["id"]}

    def _screen(self, who, a):
        """oc#97: an OC holder reads a candidate's or predecessor's pane as words, so the seat that must decide what a hung
        successor needs can see it (oc g60, room:42340). Never a chair's CURRENT occupant: a working chair's terminal,
        the Desk's included, is broader than the fault (occ room:43866, oc g61 43873). Screen text can hold a secret
        (cxc2 26943): OC holders only, and the text is returned to the caller, never recorded in the log."""
        chair = chair_of(self._me(who)[0])
        if chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError(f"screen: only an OC holder reads a pane; {chair} holds no OC role")
        target, generation = _resolve(_opt_str(a, "chair", "screen")), a.get("generation")
        try:
            text = feed.tail_text(feed.pane_at(self.occupancy, target, generation, roles=("candidate", "prev"))["dir"])
        except feed.FeedError as e:
            raise ToolError(f"screen: {e}") from None
        return {"chair": target, "generation": generation, "text": text}

    def _vendor(self, who, a):
        """P11-14: the current OC generation on this arc, checked on every call (admission), files a vendor job; the job then
        runs through the room's own lifecycle services and their fences, not through this caller. The candidate is an id the
        room registered itself (vendors.register), never a path."""
        chair = chair_of(self._me(who)[0])
        if chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError(f"vendor: only an OC holder runs vendor updates; {chair} holds no OC role")
        if self.vendor_service is None or self.occupancy is None:
            raise ToolError("vendor: the room's vendor service is unavailable")
        ref = self.occupancy.ref(chair)
        generation, session = getattr(who, "generation", None), getattr(who, "session_id", None)
        if (ref is None or (generation is not None and generation != ref.generation)
                or (session is not None and session != ref.session_id)):
            raise ToolError(f"vendor: {chair} does not hold the current occupant")
        op = a.get("op")
        extra = sorted(set(a) - {"op", "version", "candidate"})
        if extra:
            raise ToolError(f"vendor: {extra} are not arguments; the tool takes op, version, candidate")
        try:
            if op == "check":
                return self.vendor_service.check()
            if op == "register":
                return self.vendor_service.register(_opt_str(a, "version", "vendor"))
            if op == "update":
                return self.vendor_service.start(_opt_str(a, "candidate", "vendor"), by={"chair": chair, "generation": ref.generation})
            if op == "status":
                return self.vendor_service.status()
        except vendors.VendorError as e:
            raise ToolError(f"vendor: {e}") from None
        raise ToolError(f"vendor: op must be check, register, update or status, got {op!r}")

    def _runner(self, who, a):
        """P21-56: OC only. The room never writes the runner's bytes and holds no key; it writes one request file and
        reads one result file, both through room/runner.py's own checks (ToolError wraps RunnerError, nothing more)."""
        chair = chair_of(self._me(who)[0])
        if chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError(f"runner: only an OC holder uses the elevated runner; {chair} holds no OC role")
        op = a.get("op")
        for key, only in (("ref", "submit"), ("room", "ask_admin")):
            if key in a and op != only:
                raise ToolError(f"runner: {key} applies to op {only} only")
        try:
            if op in ("ask_admin", "submit"):
                return self._runner_file(chair, op, a)
            if op == "run":
                started, code = runner_mod.start()
                return {"started": started, "exit_code": code}
            if op == "read":
                nonce = _opt_str(a, "nonce", "runner")
                result = runner_mod.read(nonce)
                return {"pending": True, "nonce": nonce} if result is None else result
            if op == "status":
                return {"count_left": runner_mod.count_left()}
        except runner_mod.RunnerError as e:
            raise ToolError(f"runner: {e}") from None
        raise ToolError(f"runner: op must be ask_admin, submit, run, read or status, got {op!r}")

    def _runner_file(self, chair, op, a):
        """The two runner ops that put something on record: ask_admin files the Desk ask for one run of an admin verb, submit writes a
        request (an admin verb only on that ask's approval, spent in the same step that checks it)."""
        verb, args = _opt_str(a, "verb", "runner"), a.get("args")
        if op == "ask_admin":
            return self._admin_ask(chair, verb, a.get("room"))
        if verb not in runner_mod.ADMIN_VERBS:
            if "ref" in a:
                raise ToolError(f"runner: ref applies to {' and '.join(runner_mod.ADMIN_VERBS)} only")
            return self._runner_submit(chair, verb, args)
        with _ADMIN_LOCK:
            spent = self._admin_approval(chair, verb, runner_mod.admin_scope(verb, args), a.get("ref"))
            return self._runner_submit(chair, verb, args, ref=spent)

    def _admin_ask(self, chair, verb, room):
        """The Desk ask for one run of `verb`: a reset is bound to one room, a move to its fixed scope (no room is taken). `runner_reset`
        (the key desk.APPROVABLE_META names) carries that scope and `runner_verb` the exact verb, so an approval spends on that verb only."""
        if verb not in runner_mod.ADMIN_VERBS:
            raise ToolError(f"runner: ask_admin verb must be one of {', '.join(runner_mod.ADMIN_VERBS)}")
        if verb == runner_mod.RESET_VERB:
            if not runner_mod.room_id_ok(room):
                raise ToolError("runner: room must be a room id")
            scope = room
            body = (f"- A1: Reset the push broker credential for room {room} (verb {verb}, run by the elevated runner). Approve only "
                    f"when {room} is stopped: the runner refuses a room that is listening or holds a push_client.json. Choose approve "
                    "to allow this one reset; any other answer declines.")
        else:
            if room is not None:
                raise ToolError(f"runner: {verb} takes no room")
            scope = runner_mod.MOVE_SCOPE
            body = (f"- A1: Point the push broker and push client at the machine room registry (verb {verb}, run by the elevated runner). "
                    "Both services stop and start again, which ends live grants; the runner refuses unless both are running and every "
                    "room of the old registry is in the new one, and does nothing if they already name it. Choose approve to allow this one "
                    "run; any other answer declines.")
        ev = db.record(self.log, self.store, frm=chair, to=["jake"], kind="ask", arc=self._arc(chair), body=body,
                       meta={"ask_type": DECISION, "runner_reset": scope, "runner_verb": verb})
        return {"ask": ev["id"]}

    def _runner_submit(self, chair, verb, args, ref=None):
        nonce = runner_mod.submit(verb, args)
        db.record(self.log, self.store, frm=chair, to=["room"], kind="system", arc=self._arc(chair),
                  body=f"runner submit {verb} {nonce}",
                  meta={"event": "runner_submit", "verb": verb, "nonce": nonce, **({"ref": ref} if ref else {})})
        return {"nonce": nonce}

    def _admin_approval(self, chair, verb, scope, ref):
        """-> the id of the Desk ask this one run of `verb` spends. It is this chair's own ask_admin ask for exactly this verb and scope
        (a reset's room, a move's fixed scope), answered approve by the owner, and no earlier runner_submit names it, whatever its verb. Audit
        only: any process of the owner's can write the runner's inbox, so the elevated verb checks the box's own state again."""
        match = FRAME_REF.fullmatch(ref.strip()) if isinstance(ref, str) else None
        ask = self.log.get(int(match.group(1))) if match and scope is not None else None
        meta = (ask or {}).get("meta") or {}
        if (ask is None or ask.get("kind") != "ask" or ask.get("from") != chair or ask.get("to") != ["jake"]
                or ask.get("arc") != self._arc(chair) or meta.get("runner_verb") != verb or meta.get("runner_reset") != scope):
            raise ToolError(f"runner: {verb} needs ref, the id of this chair's ask_admin ask for that verb and scope")
        first = answered(self.log.answers_of(ask["id"]), ask)
        if first is None or first.get("from") != "jake" or (first.get("meta") or {}).get("disposition") != "approve":
            raise ToolError("runner: that ask is not approved by the owner yet")
        if any((e.get("meta") or {}).get("ref") == ask["id"] for e in self.log.by_kind("runner_submit", arc=self._arc(chair))):
            raise ToolError("runner: that approval was already spent on an earlier run")
        return ask["id"]

    def _anchor(self, who, a):
        chair = chair_of(self._me(who)[0])
        if chair not in roomconfig.current().holders("OC", self._arc(chair)):
            raise ToolError(f"anchor: only an OC holder can anchor; {chair} holds no OC role")
        if self.anchor_service is None or self.occupancy is None:
            raise ToolError("anchor: the room's anchor service is unavailable")
        ref = self.occupancy.ref(chair)
        generation = getattr(who, "generation", None)
        session = getattr(who, "session_id", None)
        if (ref is None or (generation is not None and generation != ref.generation)
                or (session is not None and session != ref.session_id)):
            raise ToolError(f"anchor: {chair} does not hold the current occupant")
        try:
            return self.anchor_service.serve(chair, ref.generation, ref.session_id)
        except anchor.AnchorError as e:
            raise ToolError(f"anchor: {e}") from None

    def _board_show(self, chair, a):
        return board_show(self.store, _opt_str(a, "arc", "board") or self._arc(chair), a)

    def _board(self, chair, a):
        """A board change, in the log. Each op carries its generation: a handoff renders the rows it touched (ledger)."""
        generation = getattr(chair, "generation", None)
        asked, chair = self._me(chair)
        op = a.get("op")
        if not isinstance(op, str):
            raise ToolError(f"board: op must be one of {[*board.OPS, 'show']}, got {op!r}")
        if op == "show":
            return self._board_show(chair, a)
        arc = self._arc(chair)
        oc = chair_of(asked) in roomconfig.current().holders("OC", arc)
        return board_write(self.log, self.store, chair, arc, a, generation, oc=oc)

    def _inbox(self, chair, a):
        """The chair's UNREAD mail, by event id: `bridge.unread`, the same predicate the Waker counts.

        🔴 Never a seq window. Seqs are per boot: on 9-23 a restart replayed `room:92`/`93` at seqs 92/93,
        below the cursor c1 carried (3041), so the wake named mail this tool could not serve. `since` is
        refused by name (`_only`); history is the `log` tool's job. The inbox starts at the occupant's
        arrival (`since_of`), so a new chair is never handed the arc's backlog."""
        role, generation = getattr(chair, "role", "current"), getattr(chair, "generation", None)
        chair = self._me(chair)[1]
        _, limit = window(a, "inbox")
        evs = bridge.unread(self.store, chair, self._since(chair), generation=generation)
        if role != "current":
            # The lease reads mail addressed to `<chair>.prev` and nothing else: never the room-wide mail every
            # chair gets (the live smoke's predecessor was handed 9, the room's history, for 1 of its own).
            evs = [e for e in evs if chair in (e.get("to") or [])]
        booting = self.occupancy.booting(chair) if self.occupancy and role == "current" else None
        if booting:
            # oc#49: until this occupant says it booted, its mail waits (the ignition's fence); nothing is acked.
            return {"events": [], "more": bool(evs), "delivered": [],
                    "boot": f"Your mail is held until you boot. Read your canon first: {booting['path']}, then each "
                            f"READ file it lists. Then {canon.ACK_HOWTO}. The ack: {booting['ack']}"}
        page = _page(evs, limit)
        # Contract v2 §3, widened: EVERYTHING returned is acked (one `delivered` event, via inbox), so neither
        # the nudge nor the wake ever hands a chair mail it has read (c1's twelfth turn re-read room:24-88).
        # Only what is returned: mail past the byte cap stays unread for the next call.
        # Except mail a native batch already submitted (delivery unknown): it is listed, flagged, and read only when the
        # PostToolUse for THIS response arrives (`response_id`, posttool): the room's own answer proves nothing about it.
        unknown = bridge.unconfirmed(self.store, chair)
        fresh = [e["id"] for e in page if e["id"] not in unknown]
        delivered = bridge.deliver(self.store, self.log, chair, self._arc(chair), fresh, "inbox", generation=generation) if fresh else []
        held = [e["id"] for e in page if e["id"] in unknown]
        out = {}
        if held:
            out["response_id"] = db.record(self.log, self.store, frm="room", to=[chair], kind="system", arc=self._arc(chair),
                                           refs=held, body=f"inbox_response {chair}",
                                           meta={"event": "inbox_response", "chair": chair, "ids": held})["id"]
            page = [{**e, "delivery_unconfirmed": f"sent natively at {unknown[e['id']]}, delivery unconfirmed"}
                    if e["id"] in unknown else e for e in page]
        out.update(events=page, more=len(evs) > len(page), delivered=delivered)
        if self.mode is not None and self.mode.name() != "live":
            out["mode"] = self.mode.name()                  # every chair reads its mail: this is how it learns the room is Away
        return out

    def _since(self, address):
        """The mail cutoff the inbox and the nudge share: the occupant's arrival (`since_of`)."""
        return self.since_of(address) if self.since_of else bridge.NO_CUTOFF

    def posttool(self, chair, tool_use_id=None, tool_name=None, generation=None, session=None, emitted=None,
                 response_id=None, agent_id=None, duration_ms=None):
        """POST /api/chair/posttool (contract v2 §2): {"nudge": the mail's text | None, "batch": its id}.

        First tells slice 3's instrument that this tool call RAN (`on_post`). An allow with no PostToolUse
        after it is the classifier outranking the hook. A broken instrument costs the measurement and
        lands in errors["approvals"]; it never costs the nudge.

        `emitted` is the id of a batch an earlier hook printed (room/batches.py): this call arriving proves it landed, and
        acks it. The nudge is then the next batch, or the same pending one again when nothing acked it (at-least-once)."""
        if self.occupancy:
            self.occupancy.heard(getattr(chair, "address", chair))      # oc#81: the quiet clock starts again
        if self.on_post:
            try:
                self.on_post(chair, tool_use_id, tool_name)
            except Exception as e:      # noqa: BLE001 — recorded, never swallowed, never fatal to the nudge
                self.store.set_error("approvals", f"saw_post: {type(e).__name__}: {e}")
        if isinstance(agent_id, str) and agent_id.strip() not in ("", "main"):
            return {"nudge": None}        # P37-2 #1: a subagent's call is not the chair's thread: no ack, no inbox confirm, no batch
        arc = self._arc(chair)
        self._tool_time(chair, arc, tool_use_id, tool_name, duration_ms)
        if emitted:
            batches.ack(self.store, self.log, chair, arc, generation, session, emitted,
                        epoch=batches.door_epoch(self.store, chair))
        if response_id:
            bridge.confirm_inbox(self.store, self.log, self._me(chair)[1], arc, response_id, generation=generation)
        if self.occupancy and getattr(chair, "role", "current") == "current" \
                and self.occupancy.booting(self._me(chair)[0]):
            return {"nudge": None}                # oc#49: no mid-turn order reaches a chair still reading its canon
        return self._batch_answer("nudge", chair, arc, generation, session, "nudge")

    def _tool_time(self, chair, arc, tool_use_id, tool_name, duration_ms):
        """P54-19: the posttool door's `tool_time` row, when agenthours.tool_time builds one. Record only: no figure reads
        it yet. A failed write names itself in errors and never costs the nudge."""
        name = chair_of(self._me(chair)[0])
        row = agenthours.tool_time(name, tool_name, tool_use_id, duration_ms)
        if row is None:
            return
        try:
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=arc, **row)
            self.store.set_error("tool_time", None)
        except Exception as e:          # noqa: BLE001 — recorded, never fatal to the nudge
            self.store.set_error("tool_time", f"{name}: {type(e).__name__}: {e}")

    def prompt(self, chair, prompt, generation=None, session=None):
        """POST /api/chair/prompt: receipt for this batch's visible wake, or context for a bare/stale wake."""
        if not isinstance(prompt, str):
            return {"context": None}
        prompt = prompt.strip()
        head = bridge.WAKE_HEAD_RE.match(prompt)
        if not head or (prompt[head.end():] and not prompt[head.end():].startswith(" ")):
            return {"context": None}
        if self.occupancy and getattr(chair, "role", "current") == "current" and self.occupancy.booting(self._me(chair)[0]):
            return {"context": None}
        answer = self._batch_answer("context", chair, self._arc(chair), generation, session, "wake")
        if prompt[head.end():]:
            if answer.get("context") and prompt == bridge.wake_text(int(head.group(1)), answer["context"]):
                answer["context"] = "ROOM: the batch is visible in the pane prompt above."
            else:
                answer.pop("batch", None)  # stale pane text must not ack the newer batch supplied as fallback context
        return answer

    def stop(self, chair, generation=None, session=None, emitted=None):
        """POST /api/chair/turnend: a Stop fires only when a turn ends cleanly (an interrupt fires none, an API error fires
        StopFailure, which is not wired), so it acks the batch the turn carried. -> {"acked": bool}."""
        return {"acked": bool(emitted) and batches.ack(self.store, self.log, chair, self._arc(chair), generation, session,
                                                       emitted, epoch=batches.door_epoch(self.store, chair))}

    def _batch_answer(self, key, chair, arc, generation, session, via):
        got = batches.make(self.store, self.log, chair, arc, self._since(chair), generation, session, via,
                           epoch=batches.door_epoch(self.store, chair))
        out = {key: got["text"] if got else None}
        if got and got["batch_id"]:
            out["batch"] = got["batch_id"]
        return out

    def receipt(self, chair, body, generation=None):
        """POST /api/chair/receipt: a chair's usage batch (receipts.py). -> {"accepted", "duplicate", "event"}."""
        address = getattr(chair, "address", chair)
        return self.receipts.take(address, self._arc(chair), generation, body)

    def _log(self, chair, a):
        return log_page(self.store, a)

    def _memory_roots(self, chair, a):
        if self.memory_roots_reader is None:
            raise ToolError("memory_roots: runtime reader unavailable")
        return self.memory_roots_reader()

    def _status(self, chair, a):
        """The roster the cockpit draws (roster_view). Each hidden row is still named, with its reason, under `hidden`."""
        chair = self._me(chair)[1]
        cur = self.occupancy.ref(chair) if self.occupancy else None
        rows, hidden = roster_view(self.store)
        meter = self.store.usage
        now = time.time()
        reporters = []
        for reporter in meter.get("reporters") or []:
            age = lifecycle._age_s(reporter.get("read_at"), now)
            age_s = max(0, round(age)) if age is not None else None
            reporters.append(dict(reporter, age_s=age_s))
        out = {"boot_id": self.store.boot_id, "you": chair,
               "context": _own_context(self.store, chair, self._arc(chair), getattr(cur, "session_id", None)),
               "mode": self.mode.get() if self.mode else None, "roster": rows, "hidden": hidden, "bridge_gate": self.occupancy.bridge_gate_status() if self.occupancy else None,
               "receipts_shadow": batches.receipt_mismatch(self.store, self.log),
               "usage": {"reporters": reporters, "absent": meter.get("absent") or {}},
               "memory": _memory(self.store)}
        if a.get("db") is True:                     # orch#163 step 1: asked for, never on a timer
            try:
                out["db"] = dbmeasure.read(self.log.path)
            except dbmeasure.Busy as e:
                out["db"] = {"complete": False, "error": str(e)}
        if a.get("mem") is True:                    # G98: asked for, never on a timer
            out["mem"] = memsize.read(self.store, out["memory"]["private_bytes"], room=self)
        if a.get("threads") is True:                # tsar CPU diagnostic: names and ids only, never a frame, a local or a value
            out["threads"] = _threads()
        if a.get("desk") is True:                   # P55-10: the Desk fold's shadow tally, asked for, never on a timer
            out["desk"] = _desk(self.store, self.log, self.arc)
        if a.get("idle") is True:
            idle = self.idle_reader() if self.idle_reader else {"available": False, "reason": "reader_unavailable", "rows": []}
            visible = {(row["chair"], row["generation"]) for row in rows}
            idle["rows"] = [row for row in idle["rows"] if (row["chair"], row["generation"]) in visible
                            or (row["generation"] is None and any(chair == row["chair"] for chair, _ in visible))]
            out["idle"] = idle
        return out


Room.TOOLS.update(codeboard_tools.SCHEMAS)    # codeboard: one tool over the Code Map's calls (P52-10); no guest has it
Room.TOOLS.update(ledger_room.SCHEMAS)        # ledger_open ... ledger_update: schemas and the one dispatcher live in ledger_room.py
for _name in ledger_room.SCHEMAS:
    setattr(Room, "_" + _name, lambda self, who, a, _name=_name: self._ledger(_name, who, a))

OWN_CONTEXT =("used", "window", "pct", "seam", "limit", "source", "read_at", "why", "error")


def _own_context(store, chair, arc, session):
    """orch#130 G5: the caller's own context reading, from its roster row (the number the lifecycle watch judges it on): used,
    window, pct, seam, limit, read_at, or the error that says why there is none. The row must be the caller's: its chair name,
    a room-origin row, its arc and its CURRENT occupant's session (REV 623593: a relay or other-arc row of the same name, or a
    predecessor's, is not it). No such row, or no known session: None, since a wrong count is worse than none. The roster view
    above leaves `context` out, so without this a chair could not see the figure it is warned on."""
    if not session:
        return None
    for row in store.roster or []:
        if (row.get("chair") == chair and row.get("origin") == "room" and row.get("arc") == arc
                and row.get("session_id") == session and isinstance(row.get("context"), dict)):
            return {k: row["context"][k] for k in OWN_CONTEXT if k in row["context"]}
    return None


def _threads():
    """-> this process's live threads, for a per-thread CPU reading joined on native_id (the OS thread id): the Python thread's name
    (cut to 60 characters), its native_id and its daemon flag. Nothing else is read: no frame, local or value."""
    rows = [{"name": str(t.name)[:60], "native_id": t.native_id, "daemon": t.daemon} for t in threading.enumerate()]
    return {"count": len(rows), "rows": rows}


def _desk(store, log, arc):
    """P55-10: the Desk fold's shadow tally (Store.desk_fold) and the older served_answered shadow (Store.desk_shadow), as /api/state
    carries them, plus only their two error lines. `now` and `cursor` name the sample. The arc-scoped SQL counts (jake_asks, answer_refs)
    are read first, outside the Store lock, and merged into the copy only; a failed count read is named (here and, as /api/state does,
    under errors.desk_shadow), never zeros. The tallies are sampled diagnostics, not one transaction with the SQL: the fold's
    oracle_* counters compare against the log's ALL-arc read, so the arc-scoped counts are not their denominator."""
    counts, counts_error = {}, None
    try:
        counts = log.desk_counts(arc)
    except Exception as e:                                       # noqa: BLE001: a counter never fails the status read
        counts_error = f"counts: {type(e).__name__}: {e}"
        store.set_error("desk_shadow", counts_error)
    with store.lock:
        fold = dict(store.desk_fold, readers=dict(store.desk_fold["readers"]))
        shadow = dict(store.desk_shadow, **counts)
        errors = {k: dict(store.errors[k]) for k in ("desk_fold", "desk_shadow") if k in store.errors}      # set_error's {detail, at}
        now, cursor = utc_now(), store.seq
    return {"now": now, "cursor": cursor, "desk_fold": fold, "desk_shadow": shadow, "errors": errors,
            "counts_arc": arc, "counts_error": counts_error}


def _memory(store):
    """orch#99 I6: the Store's retained event COUNTS (store.memory: not bytes) and this process's private bytes, or why those
    could not be read."""
    out = store.memory()
    try:
        out["private_bytes"] = shim.private_bytes()
    except shim.ShimError as e:
        out["private_bytes"], out["private_bytes_error"] = None, str(e)
    return out


def handle(room, chair, msg):
    """One JSON-RPC message in, one response out (None for a notification)."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "not a JSON-RPC 2.0 request"}}
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if "id" not in msg:
        return None                                   # notification, e.g. notifications/initialized
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL_FALLBACK,
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "room", "version": "0.2"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": room.tools_list()}
    elif method == "tools/call":
        try:
            out = room.call(chair, params.get("name"), params.get("arguments") or {})
            if isinstance(out, FrameImage):
                result = {"content": [{"type": "text", "text": json.dumps(out.receipt)},
                                      {"type": "image", "data": out.png, "mimeType": "image/png"}],
                          "structuredContent": out.receipt, "isError": False}
            else:
                result = {"content": [{"type": "text", "text": json.dumps(out)}],
                          "structuredContent": out, "isError": False}
        except (ToolError, db.LogError) as e:
            result = {"content": [{"type": "text", "text": f"ERROR: {e}"}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method!r}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}
