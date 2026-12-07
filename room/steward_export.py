"""P23-4 (The_Steward.md 2.3, 2.4, 6; plan _scratch/engi4/p23_4_plan.md): what a room serves the Steward over the link. Pure functions of the
room's own records: brief, state, read, rooms. No network, no files, no credential.

The boundary is the projection. Every record goes through a WHITELIST map (field -> kind): a field not named is omitted, a field of
the wrong type is named in `problems` and omitted, a missing record or section says so by name ("unknown"), never a guess and never a
weaker fallback. The redactor (approval_overrule.redacted plus scrub's extra key and header/assignment shapes) then runs over the whole
projected object as the backstop. It does not promise that a short secret in free text is caught (spec 2.4, 6).

Every input is scoped to the room's own arc before anything is selected; a caller never names an arc, a path or an unknown kind."""
import json
import os
import re
import time

from pushbroker import policy

from . import approval_overrule, board, desk, handoff_status, ledger, roomconfig
from .roles import OWNER_ROLES, is_owner

CLOCK = time.monotonic     # the one clock the timings read; a test injects its own

BRIEF_BYTES = STATE_BYTES = 32 * 1024
READ_BYTES = 16 * 1024
READ_KINDS = ("log", "rows", "board", "roster", "push", "git", "desk", "handoff", "live_threads", "anchor", "guests")
LOG_KEYS, ROWS_KEYS, BOARD_KEYS = ("since", "boot", "from", "kind", "q", "limit"), ("chair", "role", "kind", "history", "limit"), ("owner", "last")
PUSH_KEYS = DESK_KEYS = ("limit",)
LOG_LIMIT = PUSH_LIMIT = DESK_LIMIT = 50
DESK_SCAN = 500                    # the newest approval rows read from SQLite before the DESK and non-allow filter
NOT_SERVED = ["codex_appservers", "approval tool and summarized input", "occupant booting flag (see lifecycle handoff phase)"]   # named in state, not guessed
FAILURE_EVENTS = ("canon_manifest_failed", "sop_card_unavailable", "context_unavailable", "approval_interrupted")
SECRET_KEY = re.compile(r"(?i)cookie|pwd|(?:^|[_-])pass(?:$|[_-])|passw|auth|session|secret|token|api[_-]?key|credential|private[_-]?key")
HEADER_TEXT = re.compile(r"(?i)\b(cookie|set-cookie|x-api-key|proxy-authorization)(\s*:\s*)[^\"'\r\n]+")
ASSIGN_TEXT = re.compile(r"(?i)\b(pwd|passwd|pass|auth|session[_-]?id|cookie)(\s*[=:]\s*)[^\s\"'&;,]+")
ID = re.compile(r"room:\d{1,19}|rq-[a-z][a-z0-9_]{0,63}-g\d+-[0-9a-f]{8}|[A-Za-z][A-Za-z0-9_.:@#-]{0,63}")
PANE = re.compile(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}")           # a session id as chair.html?chair= takes it (a UUID, or an instance-style key)
DIGEST = re.compile(r"[0-9a-f]{7,64}")
OPEN_KINDS = ("say", "report", "answer", "correction")          # prose a chair or the owner wrote; read(log) serves their bodies
OPEN_SYSTEM = ("note", "board")                                  # the only system events whose body is a ruling or a board line
BAD = object()


class Keep(str):
    """A VALIDATED structural id or digest (see ID and DIGEST). scrub leaves it alone, so a real 64-hex hash or a long request id is not
    mistaken for a token; prose and secret-named keys are still scrubbed, and no hex in prose gets this exemption."""


# ---- redaction -------------------------------------------------------------------------------------------------------
def scrub_text(text):
    """A string, redacted: the approval redactor first, then cookie/header and pwd/pass/auth/session assignments in shell or header text."""
    text = approval_overrule.redacted(text)
    text = HEADER_TEXT.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)
    return ASSIGN_TEXT.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", text)


def scrub(value):
    """The whole projected object, recursively: a secret-named key loses its value, every string is scrubbed."""
    if isinstance(value, dict):
        return {k: "[redacted]" if isinstance(k, str) and SECRET_KEY.search(k) else scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, Keep):
        return value
    return scrub_text(value) if isinstance(value, str) else value


# ---- whitelist projection --------------------------------------------------------------------------------------------
def _clip(value, cap):
    return value if len(value) <= cap else value[:cap - 1] + "…"


def _check(kind, value):
    name = kind[0]
    if name == "id":
        return Keep(value) if isinstance(value, str) and ID.fullmatch(value) else BAD
    if name == "digest":
        return Keep(value) if isinstance(value, str) and DIGEST.fullmatch(value) else BAD
    if name == "pane":                            # a session or thread id: a UUID is key-shaped to the redactor, so the shape is checked instead
        return Keep(value) if isinstance(value, str) and PANE.fullmatch(value) else BAD
    if name == "text":
        return _clip(value, kind[1]) if isinstance(value, str) else BAD
    if name == "int":
        return value if isinstance(value, int) and not isinstance(value, bool) else BAD
    if name == "num":
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else BAD
    if name == "when":                            # a timestamp as its source gave it: an epoch number, or the Codex echo's own "%Y-%m-%d %H:%M:%S ET" text
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else _clip(value, 60) if isinstance(value, str) else BAD
    if name == "bool":
        return value if isinstance(value, bool) else BAD
    if name == "list":                            # ("list", item kind, max items)
        if not isinstance(value, (list, tuple)):
            return BAD
        items = [_check(kind[1], v) for v in value[:kind[2]]]
        return BAD if any(i is BAD for i in items) else items
    if name == "map":                             # ("map", value kind, max keys): a name -> text map such as a chair's models
        if not isinstance(value, dict):
            return BAD
        items = {str(k)[:40]: _check(kind[1], v) for k, v in list(value.items())[:kind[2]]}
        return BAD if any(i is BAD for i in items.values()) else items
    raise ValueError(f"unknown kind {name}")


def project(rec, spec, where, problems):
    """The named fields of `rec` only. A missing or null field is omitted; a field of the wrong type is omitted and named in `problems`."""
    if not isinstance(rec, dict):
        problems.append(f"{where}: not a record")
        return None
    out = {}
    for key, kind in spec.items():
        if rec.get(key) is not None:
            got = _check(kind, rec[key])
            if got is BAD:
                problems.append(f"{where}.{key}: malformed")
            else:
                out[key] = got
    return out


def _section(name, build, problems, timings=None):
    """One section of a payload. A section that cannot be built says so by name; the others still serve. With `timings` (a dict the caller
    keeps for the room's own steward_read record), the section's milliseconds go in under its fixed name, a failed build included."""
    began = CLOCK()
    try:
        return build()
    except Exception as e:                        # noqa: BLE001: named in the payload, never a guess and never a failed brief
        problems.append(f"{name}: {type(e).__name__}")
        return {"unknown": f"{name} could not be built ({type(e).__name__})"}
    finally:
        if timings is not None:
            timings[name] = _ms(began)


def _ms(began):
    """Whole milliseconds since `began` on CLOCK, never negative. A number only: no payload, filter or body rides with it."""
    return max(0, round((CLOCK() - began) * 1000))


def _fit(out, cap, order):
    """The payload within `cap` bytes: the largest sections in `order` become a named oversize marker until it fits."""
    for name in order:
        if len(json.dumps(out, default=str).encode("utf-8")) <= cap:
            break
        if name in out:
            out[name] = {"unknown": f"{name} was over the {cap} byte cap"}
    if len(json.dumps(out, default=str).encode("utf-8")) > cap:
        raise ValueError(f"the payload is still over {cap} bytes")
    return out


# ---- the field maps --------------------------------------------------------------------------------------------------
ROSTER = {"chair": ("id",), "arc": ("id",), "status": ("text", 40), "state": ("text", 40), "presence": ("text", 40),
          "generation": ("int",), "unread": ("int",), "declared": ("bool",)}
NOTE = {"id": ("id",), "kind": ("id",), "chair": ("id",), "generation": ("int",), "text": ("text", 600),
        "refs": ("list", ("text", 40), 8), "key": ("text", 40), "files": ("list", ("text", 120), 12), "sha": ("digest",)}
ASK_ITEM = {"tag": ("id",), "text": ("text", 300), "state": ("text", 10)}
ASK = {"id": ("id",), "from": ("id",), "written_at": ("text", 40), "open": ("int",)}
PHASE = {"id": ("int",), "name": ("text", 120)}
LEDGER_COUNTS = {"total": ("int",), "done": ("int",), "deferred": ("int",)}       # P38: the whole ledger's items by effective state; open = total - done - deferred
USAGE_REPORTER = {"id": ("id",), "label": ("text", 40), "read_at": ("text", 40), "refresh": ("id",)}      # never `source` (a chair name) or `plan`
USAGE_WINDOW = {"id": ("id",), "label": ("text", 40), "minutes": ("int",), "used_pct": ("num",), "resets_at": ("text", 40)}
SEAT ={"vendor": ("id",), "roles": ("list", ("id",), 8), "mods": ("bool",), "stream": ("bool",), "mail": ("id",), "walk": ("bool",),
        "remote_control": ("bool",), "arc": ("id",), "models": ("map", ("text", 80), 6), "workspace": ("text", 300)}      # configured, as the room.toml says
# What the roster rows say about the seat's CURRENT occupant (observed): kept apart from the configured models and workspace above.
SEATING = {"chair": ("id",), "arc": ("id",), "state": ("text", 40), "presence": ("text", 40), "generation": ("int",), "vendor": ("id",),
           "occupant_pid": ("int",), "occupant_model": ("text", 80), "occupant_workspace": ("text", 300), "spawned_at": ("when",),
           "booted": ("bool",)}
LIFECYCLE = {"chair": ("id",), "generation": ("int",), "state": ("text", 40)}
HANDOFF = {"phase": ("text", 40), "candidate_generation": ("int",), "since": ("num",)}
HOLD = {"generation": ("int",), "until_turn": ("int",), "until_pct": ("num",), "expires_at": ("num",), "by": ("id",)}     # never the session
TARGET = {"vendor": ("id",), "models": ("map", ("text", 80), 6), "rev": ("int",), "at": ("num",)}                        # never the launch row
CONTEXT = {"used": ("num",), "window": ("num",), "pct": ("num",), "read_at": ("text", 40), "seam": ("num",), "limit": ("num",),
           "limit_source": ("text", 40), "limit_reason": ("text", 120)}               # seam and limit here are the WINDOW-ADJUSTED ones
LIMITS = {"seam": ("num",), "handoff": ("num",), "hard": ("num",)}                    # the configured numbers, or the defaults when none are set
REQUEST = {"id": ("id",), "kind": ("id",), "chair": ("id",), "generation": ("int",), "state": ("id",), "created_at": ("num",),
           "ended_at": ("num",)}
REQUEST_DOC = {"path": ("text", 300), "sha256": ("digest",)}
FAILURE = {"id": ("id",), "kind": ("id",), "chair": ("id",), "ts": ("text", 40)}
APPROVAL = {"approval": ("id",), "chair": ("id",), "generation": ("int",), "state": ("id",), "mode": ("id",), "reason": ("text", 120),
            "available": ("bool",)}
EVENT = {"id": ("id",), "seq": ("int",), "ts": ("text", 40), "from": ("id",), "kind": ("id",), "refs": ("list", ("text", 40), 10)}
EVENT_TEXT = {"subject": ("text", 200), "body": ("text", 1500)}


def _withheld(kind, raw):
    """Why a log event's subject and body are NOT exported ("" when they are): only prose a chair or the owner wrote, a decision ask, a
    non-approval order and the note/board system lines are served. A failure, approval, tool or any unclassified event is named by its
    event kind instead, so the same unsafe text is withheld from room_read(log) as it is from state."""
    meta = (raw or {}).get("meta") or {}
    event = meta.get("event") if isinstance(meta.get("event"), str) else ""
    if raw is None:
        return "unclassified"
    if kind in OPEN_KINDS:
        return ""
    if kind == "ask":
        return "approval ask" if desk.ask_type(raw) != desk.DECISION else ""
    if kind == "order":
        return "approval order" if event.startswith("approval") else ""
    if kind == "system":
        return "" if event in OPEN_SYSTEM else "system event"
    return "unclassified"


def _event(store, e, problems):
    raw = store.get(e.get("id"))
    row = project(e, EVENT, f"log[{e.get('id')}]", problems)
    if row is None:
        return None
    why = _withheld(e.get("kind"), raw)
    if why:
        row["withheld"] = why
        event = ((raw or {}).get("meta") or {}).get("event")
        got = _check(("id",), event) if event else BAD
        if got is not BAD:
            row["event"] = got
    else:
        row.update(project(e, EVENT_TEXT, f"log[{e.get('id')}]", problems) or {})
    return row


PUSH_ROW = {"id": ("id",), "ts": ("text", 40), "event": ("id",), "chair": ("id",), "destination": ("text", 100), "commit_oid": ("digest",),
            "ref": ("text", 100), "status": ("id",), "reason": ("text", 300), "attempt_id": ("digest",)}


def _short(oid):
    """The first 12 characters of a commit id; anything that is not a string stays as it is, so the projection names it malformed."""
    return oid[:12] if isinstance(oid, str) else oid


def _dict(value):
    return value if isinstance(value, dict) else {}


def _push_record(e):
    """One push-history row's source fields, from the two event shapes the room writes and from nothing else (S6c, orch#144): a push_refused
    system event (mcp._push: the chair, owner, repo and commit in its meta, the reason as its body after 'push refused: ') and a push_broker
    one (push_client.record: the broker's result and the request it answered). A field the event lacks stays None, so project omits it; the
    event's meta and body are never passed through, only these named fields."""
    meta = _dict(e.get("meta"))
    if meta.get("event") == "push_refused":
        owner, repo, body = meta.get("owner"), meta.get("repo"), e.get("body")
        return {"id": e.get("id"), "ts": e.get("ts"), "event": "push_refused", "chair": meta.get("chair"),
                "destination": f"{owner}/{repo}" if isinstance(owner, str) and isinstance(repo, str) else None,
                "commit_oid": _short(meta.get("commit_oid")),
                "reason": body[len("push refused: "):] if isinstance(body, str) and body.startswith("push refused: ") else None}
    result, request = _dict(meta.get("result")), _dict(meta.get("request"))
    return {"id": e.get("id"), "ts": e.get("ts"), "event": "push_broker", "chair": _dict(meta.get("actor")).get("chair"),
            "destination": result.get("destination"), "commit_oid": _short(result.get("commit_oid")), "ref": result.get("ref") or request.get("ref"),
            "status": result.get("status"), "reason": result.get("reason"), "attempt_id": result.get("attempt_id")}


def _push_rows(store, arc, limit, problems):
    """-> (rows, more): this arc's newest `limit` push events, newest first, fixed fields only (PUSH_ROW). Read from the two event buckets,
    never from the log's system bodies, which room_read(log) keeps withholding."""
    mine = [e for name in ("push_refused", "push_broker") for e in store.bucket(("event", name)) if e.get("arc") == arc]
    mine.sort(key=lambda e: -int(str(e.get("id", "room:0")).partition(":")[2] or 0))
    rows = [project(_push_record(e), PUSH_ROW, f"push[{e.get('id')}]", problems) for e in mine[:limit]]
    return [r for r in rows if r is not None], max(0, len(mine) - limit)


CONTROL_PENDING_MAX = 20
CONTROL_STATES = ("observed", "last-observed", "unavailable")
_REQUEST_ID, _COMMIT, _ASK = re.compile(r"[0-9a-f]{32}"), re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}"), re.compile(r"room:[0-9]{1,19}")


FINITE_MAX = 1e15            # a numeric magnitude ceiling for a time or a duration (epoch seconds, age_s, read_s): far past any real value


def finite(value):
    """A real number of bounded magnitude: not a bool, not nan or infinity, and below FINITE_MAX, so a huge int cannot swell a record past its cap."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value and abs(value) < FINITE_MAX


def _destination(value):
    """The broker's own owner/repo rule (policy.destination: each part 1 to 100 of [A-Za-z0-9_.-], neither . nor ..), so a blanked "owner/[redacted]"
    fails here instead of being stored as a destination."""
    parts = value.split("/") if isinstance(value, str) else ()
    try:
        return len(parts) == 2 and bool(policy.destination(*parts))
    except policy.Refused:
        return False


def _pending_row(p):
    """One pending request as exactly its four fields, or None (a bad id, destination, commit or time drops it). The destination is validated above and
    then Keep, like the ids, so the redactor's 32-character cut cannot blank a long real repo name."""
    if not (isinstance(p, dict) and isinstance(p.get("request_id"), str) and _REQUEST_ID.fullmatch(p["request_id"]) and _destination(p.get("destination"))
            and isinstance(p.get("commit_oid"), str) and _COMMIT.fullmatch(p["commit_oid"]) and finite(p.get("expires_utc"))):
        return None
    return {"request_id": Keep(p["request_id"]), "destination": Keep(p["destination"]), "commit_oid": Keep(p["commit_oid"]), "expires_utc": p["expires_utc"]}


def project_control(raw):
    """P36-26 2a: a room's push control view as ONLY the fixed shape, or None for anything else. Both ends use it (the room before it sends, the
    Steward before it stores), so what leaves is exactly what is kept. Never a copy: a missing or wrong-typed `reason` or `age_s` becomes None, a
    pending row with a bad id, oid, destination or time is dropped and counted in data.pending_omitted (with rows past CONTROL_PENDING_MAX, nearest
    expiry kept), and a bad state, broker_now or a non-null grant that fails its check makes the WHOLE view None, because a dropped grant would read as
    "no grant". asks keeps only a listed request's own ask id. No approved_utc, grant id, credential or room id leaves."""
    if not isinstance(raw, dict) or raw.get("state") not in CONTROL_STATES:
        return None
    reason, age = raw.get("reason"), raw.get("age_s")
    out = {"state": raw["state"], "reason": _clip(reason, 200) if isinstance(reason, str) else None,
           "age_s": age if finite(age) and age >= 0 else None, "data": None, "asks": {}}
    data = raw.get("data")
    if data is None:
        return out
    grant, pending = (data.get("grant"), data.get("pending")) if isinstance(data, dict) else (None, None)
    if not (isinstance(data, dict) and finite(data.get("broker_now")) and isinstance(pending, list)):
        return None
    if grant is not None:
        if not (isinstance(grant, dict) and _destination(grant.get("destination")) and finite(grant.get("expires_utc"))):
            return None
        grant = {"destination": Keep(grant["destination"]), "expires_utc": grant["expires_utc"]}
    rows = [r for r in (_pending_row(p) for p in pending) if r]
    carried = data.get("pending_omitted")
    omitted = (carried if isinstance(carried, int) and not isinstance(carried, bool) and carried > 0 else 0) + len(pending) - len(rows)
    rows.sort(key=lambda p: p["expires_utc"])
    omitted += max(0, len(rows) - CONTROL_PENDING_MAX)
    rows = rows[:CONTROL_PENDING_MAX]
    asks = raw.get("asks") if isinstance(raw.get("asks"), dict) else {}
    out["data"] = {"broker_now": data["broker_now"], "grant": grant, "pending": rows, "pending_omitted": omitted}
    out["asks"] = {p["request_id"]: Keep(asks[p["request_id"]]) for p in rows
                   if isinstance(asks.get(p["request_id"]), str) and _ASK.fullmatch(asks[p["request_id"]])}
    return out


def _control_out(control):
    """The `control` field of a push read: the injected cache-only provider's view through project_control. A provider that raises, or a view that
    is not the shape, is an explicit `unavailable` with its reason, never an absent field that an old room would also show."""
    try:
        got = project_control(control())
        why = "the push control view was malformed"
    except Exception as e:                              # noqa: BLE001: named by type only, the Steward reads "unavailable" and why
        got, why = None, f"the push control view could not be read ({type(e).__name__})"
    return got or {"state": "unavailable", "reason": why, "age_s": None, "data": None, "asks": {}}


DESK_ROW = {"id": ("id",), "ts": ("text", 40), "chair": ("id",), "tool": ("text", 40), "rung": ("text", 40), "decision": ("id",),
            "class": ("text", 80), "rule": ("text", 80)}


def _desk_rows(approvals, limit, problems):
    """-> (rows, more, horizon): the newest `limit` approval events of a DESK holder that were not allowed (a deny, an escalation, an
    overrule), newest first, from SQLite (approval is a capped kind: the store's bucket for it is refused once it has evicted anything).
    Only the newest DESK_SCAN approvals of ANY chair are read, so `horizon` says how many were scanned and whether older ones exist
    unread: an empty answer with older_unread true is "none in the window", never "none". Fixed fields only: the event body names the
    call, so it is never served; the class and rule name its shape (design r5, section 1)."""
    holders = set(roomconfig.current().holders("DESK", "*"))
    mine, scanned = [], approvals(DESK_SCAN + 1)                  # one extra row says whether anything older than the window exists
    horizon = {"scanned": min(len(scanned), DESK_SCAN), "older_unread": len(scanned) > DESK_SCAN}
    for e in reversed(scanned[-DESK_SCAN:]):
        meta = _dict(e.get("meta"))
        if meta.get("event") == "approval" and meta.get("chair") in holders and meta.get("decision") != "allow":
            mine.append({"id": e.get("id"), "ts": e.get("ts"), **{k: meta.get(k) for k in ("chair", "tool", "rung", "decision", "class", "rule")}})
    return [r for r in (project(m, DESK_ROW, f"desk[{m['id']}]", problems) for m in mine[:limit]) if r is not None], max(0, len(mine) - limit), horizon


GIT_TOP = {"main_tip": ("digest",), "prunable_sha": ("digest",), "branches_truncated": ("bool",)}
GIT_KEYS = ("worktree", "branch")             # one exact entry past the display caps; the answer then names only that entry
GIT_WORKTREE = {"path": ("text", 200), "branch": ("text", 100), "head": ("digest",), "detached": ("bool",), "flags": ("list", ("id",), 4),
                "bound_chair": ("id",), "dirty_count": ("int",), "inventory_truncated": ("bool",), "inventory_sha": ("digest",)}
GIT_ENTRY, GIT_BRANCH = {"path": ("text", 260), "xy": ("text", 2)}, {"name": ("text", 100), "tip": ("digest",), "merged_into_main": ("bool",)}


def _git_view(git, problems, params=None):
    """The room's own repo as the S7b `expect` contract reads it (steward_git.view): each field is projected, none passed through. A repo
    that cannot be read says so by name in `errors`. No `params` is the capped display read. `params` {worktree: path} or {branch: name} is
    the exact lookup: the complete read, answering that one entry (a branch also names the worktrees checked out on it) with its full oid,
    binding and, for a worktree, dirt; an entry the repo does not have is named in `errors`."""
    params = params or {}
    raw = git(only=[params["worktree"]] if "worktree" in params else []) if params else git()
    if not isinstance(raw, dict):
        problems.append("git: not a record")
        return {"unknown": "no git view"}
    out = project(raw, GIT_TOP, "git", problems)
    out["worktrees"] = []
    for w in raw.get("worktrees") or []:
        row = project(w, GIT_WORKTREE, f"git.worktrees[{_dict(w).get('path')}]", problems)
        if row is not None:
            if "inventory" in _dict(w):          # absent when its status failed or was not asked: never served as an empty (clean) list
                row["inventory"] = [p for p in (project(i, GIT_ENTRY, "git.inventory", problems) for i in _dict(w).get("inventory") or []) if p is not None]
            out["worktrees"].append(row)
    out["branches"] = [b for b in (project(b, GIT_BRANCH, "git.branches", problems) for b in raw.get("branches") or []) if b is not None]
    out["errors"] = [_clip(str(e), 200) for e in (raw.get("errors") or [])[:10]]
    if "worktree" in params:
        out["worktrees"], out["branches"] = [w for w in out["worktrees"] if w.get("path") == params["worktree"]], []
        if not out["worktrees"]:
            out["errors"].append(f"{_clip(params['worktree'], 100)} is not a worktree of this repo")
    elif "branch" in params:
        out["branches"] = [b for b in out["branches"] if b.get("name") == params["branch"]]
        out["worktrees"] = [w for w in out["worktrees"] if w.get("branch") == params["branch"]]
        if not out["branches"]:
            out["errors"].append(f"{_clip(params['branch'], 100)} is not a branch of this repo")
    return out


def _roster(store, arc, cfg, problems):
    from . import mcp                             # lazy: mcp imports this module's callers, never this module at load
    rows = []
    for r in mcp.roster_view(store)[0]:
        if r.get("arc") not in (None, arc):
            continue
        row = project(r, ROSTER, f"roster[{r.get('chair')}]", problems)
        if row is not None:
            row["roles"] = list(cfg.roles_of(r.get("chair")))
            rows.append(row)
    return rows


def _rows(store, arc):
    """This arc's chair rows as the cockpit draws them (hidden ones are not chairs here), -> None while the roster has never been built."""
    roster = [r for r in (store.roster or []) if isinstance(r, dict)]
    if not roster:
        return None
    return [r for r in roster if r.get("chair") and not r.get("hidden") and r.get("arc") in (None, arc)]


def _oc(arc, cfg):
    holders = sorted(cfg.holders("OC", arc))
    if len(holders) != 1:
        return None, {"unknown": "no OC holder" if not holders else "more than one OC holder"}
    return holders[0], None


def _pane(store, arc, chair):
    """The pane key of the one live session of OC `chair` on `arc`: the key web/panels/chair.js bindCenter would bind (a declared OC-seat
    row with a session on this arc) and chair.html?chair= takes, because a chair NAME can match several rows (orch#140 S2).
    -> (session id, None), or (None, why) for no live session or more than one."""
    rows = [r for r in (store.roster or []) if isinstance(r, dict) and r.get("session_id") and r.get("declared") and r.get("arc") == arc
            and (r.get("chair") or r.get("instance")) == chair
            and (r.get("seat") in OWNER_ROLES or r.get("role") in OWNER_ROLES or is_owner(r.get("roles") or ()))]
    if len(rows) == 1:
        sid = rows[0]["session_id"]
        # Keep: a UUID is key-shaped to the redactor, which would blank the one value this field exists to carry; the shape is checked instead.
        return (Keep(sid), None) if isinstance(sid, str) and PANE.fullmatch(sid) else (None, f"{chair}'s session id is not a pane key")
    return None, f"{chair} has no live session on {arc}" if not rows else f"{len(rows)} live sessions are named {chair} on {arc}"


# ---- brief (2.3) -----------------------------------------------------------------------------------------------------
def brief(store, arc, room_id, mode=None, phases=None, timings=None):
    """The room's current brief. `phases`: a callable returning the phase snapshot (None: that section says it is unavailable). `timings`:
    an optional dict that receives each section's milliseconds by name; it changes nothing in the answer."""
    cfg, problems = roomconfig.current(), []

    def oc_section():
        chair, unknown = _oc(arc, cfg)
        if unknown:
            return unknown
        manifest = ledger.manifest_of(store, chair)
        meta = (manifest or {}).get("meta") or {}
        pane, why = _pane(store, arc, chair)
        return {"chair": chair, "handoff_event": (manifest or {}).get("id"), "generation": meta.get("generation"),
                "handoff_next": _clip(meta["next"], 600) if isinstance(meta.get("next"), str) else None,
                **({"pane": pane} if pane else {"pane_unknown": why})}

    def notes_section():
        chair, unknown = _oc(arc, cfg)
        if unknown:
            return unknown
        rows = ledger.rows_view(store, arc, chair=chair, kind="note", limit=10)["rows"]
        return [p for p in (project(r, NOTE, f"notes[{r.get('id')}]", problems) for r in rows) if p is not None]

    def board_section():
        shown = board.show(board.build_board(board.events(store), store.roster), arc)
        return {"tobuild": [_clip(str(line), 240) for line in shown["tobuild"][:60]], "deferred": len(shown["deferred"]),
                "skipped": len(shown["skipped"])}

    snapshot = []                                 # the phase view, taken once for both sections below

    def phase_view():
        if not snapshot:
            snapshot.append(phases())
        return snapshot[0]

    def ledger_section():
        """P38: every item of every phase (passed ones included) by its effective state, the way ledger_tools.states reads it: an item is
        done or deferred when a live check or defer ruling names its phase and acceptance, else open. brief.phases keeps its own meaning."""
        if phases is None:
            return {"unknown": "no phase service on this daemon"}
        view = phase_view()
        live = {(r.get("phase"), r.get("observation")): r for r in view.get("observed", []) if isinstance(r, dict)}
        counts = {"total": 0, "done": 0, "deferred": 0}
        for phase in (p for p in view.get("phases", []) if isinstance(p, dict)):
            for item in (i for i in phase.get("observations", []) if isinstance(i, dict)):
                counts["total"] += 1
                ruling = live.get((phase.get("id"), item.get("acceptance")))
                if ruling is not None:
                    counts["deferred" if ruling.get("deferred") else "done"] += 1
        return project(counts, LEDGER_COUNTS, "ledger", problems)

    def phases_section():
        if phases is None:
            return {"unknown": "no phase service on this daemon"}
        view = phase_view()
        passed = {p.get("phase") for p in view.get("passed", []) if isinstance(p, dict)}
        rows = [project(p, PHASE, "phases", problems) for p in view.get("phases", []) if isinstance(p, dict) and p.get("id") not in passed]
        return [p for p in rows[:30] if p is not None]

    def asks_section():
        rows = [r for r in desk.build_desk(store.all_events())[0] if r.get("arc") == arc][:20]
        out = []
        for r in rows:
            ask = project(r, ASK, f"asks[{r.get('id')}]", problems)
            if ask is not None:
                ask["items"] = [p for p in (project(i, ASK_ITEM, f"asks[{r.get('id')}].items", problems) for i in r.get("items", [])[:10])
                                if p is not None]
                out.append(ask)
        return out

    out = {"room": {"room_id": room_id, "arc": arc, "mode": mode if isinstance(mode, str) else None},
           "roster": _section("roster", lambda: _roster(store, arc, cfg, problems), problems, timings),
           "oc": _section("oc", oc_section, problems, timings), "notes": _section("notes", notes_section, problems, timings),
           "board": _section("board", board_section, problems, timings), "phases": _section("phases", phases_section, problems, timings),
           "ledger": _section("ledger", ledger_section, problems, timings),
           "asks_to_jake": _section("asks_to_jake", asks_section, problems, timings)}
    out["problems"] = problems[:40]
    return _fit(scrub(out), BRIEF_BYTES, ("roster", "notes", "asks_to_jake", "board", "phases"))


# ---- state (2.4) -----------------------------------------------------------------------------------------------------
ROOTS = {"room_id": ("id",), "boot_id": ("digest",), "code_ref": ("digest",),      # boot_id is 12 hex and may start with a digit, which "id" refuses
         "home": ("text", 260), "chairs": ("text", 260), "state": ("text", 260)}      # the daemon's EFFECTIVE CONFIGURED paths (config's values after any env override, not resolved through junctions or aliases) and identity, nothing else


def roots_check(section, entry, boot_id, code_ref):
    """Whether a daemon's reported `roots` section agrees with its registry row on THIS boot and code_ref. -> (ok, why). Only an exact
    agreement of every field is ok; a missing or malformed field, a marker, a redacted value, another boot or another code_ref is
    (False, why), which a census relying on those paths treats as UNKNOWN and blocks on. Never equality by default. The paths compare
    as configured text after normpath/normcase; a junction or alias is not resolved, and this check alone does not close a census
    (the consumer must compare home, chairs and state and refuse every UNKNOWN)."""
    if not isinstance(section, dict) or "unknown" in section:
        return False, "the daemon reported no roots"
    if not (isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"]
            and isinstance(entry.get("room_home"), str) and os.path.isabs(entry["room_home"])):
        return False, "the registry entry is malformed"
    home = entry["room_home"]
    want = {"room_id": entry["id"], "boot_id": boot_id, "code_ref": code_ref,
            "home": home, "chairs": os.path.join(home, "chairs"), "state": os.path.join(home, "state")}
    for key, expect in want.items():
        got = section.get(key)
        if not isinstance(expect, str) or not expect:
            return False, f"the expected {key} is not known"
        if not isinstance(got, str) or not got:       # the causes below are named; none echoes a value
            return False, f"roots.{key} is missing" + (" (the daemon may not know its ref)" if key == "code_ref" else "")
        if "[redacted]" in got:
            return False, f"roots.{key} was redacted by the export scrub"
        if got.endswith("…"):
            return False, f"roots.{key} was clipped at the export cap"
        same = got == expect if key in ("room_id", "boot_id", "code_ref") else os.path.normcase(os.path.normpath(got)) == os.path.normcase(os.path.normpath(expect))
        if not same:
            return False, f"roots.{key} does not match"
    return True, ""


def state(store, arc, mode=None, requests=None, overrules=None, timings=None, roots=None):
    """Per-record field projections. `requests`: a callable returning the request records; `overrules`: Overrules (its Desk list is the
    safe approval preview: ids, hashes never, no call). Sections not served yet are named in `not_served`. `timings`: as in brief.
    `roots`: the daemon's {room_id, boot_id, code_ref, home, chairs, state}, projected through ROOTS (roots_check reads it)."""
    cfg, problems = roomconfig.current(), []

    def seats_section():
        out = {}
        for name, chair in sorted(cfg.chairs.items()):
            if cfg.arc_of(name) in (None, arc):
                got = project(vars_of(chair), SEAT, f"seats[{name}]", problems)
                if got is not None:
                    out[name] = got
        return out

    def requests_section():
        if requests is None:
            return {"unknown": "no request store on this daemon"}
        out = []
        for r in sorted(requests(), key=lambda r: -(r.get("created_at") or 0)):
            if not isinstance(r, dict) or r.get("arc") not in (None, arc):
                continue
            p = project(r, REQUEST, f"requests[{r.get('id')}]", problems)
            if p is not None:
                doc = project(r.get("doc") or {}, REQUEST_DOC, f"requests[{r.get('id')}].doc", problems)
                if doc:
                    p["doc"] = doc
                out.append(p)
        return out[:20]

    def seating_section():
        rows = _rows(store, arc)
        if rows is None:
            return {"unknown": "the roster has not been built yet"}
        out = []
        # P46 `booted`: true only when the log holds this generation's accepted boot ack (the room's own `booted` event, which only
        # occupancy.boot_ack writes), read from the event's own bucket (`booted` is not a capped kind, eviction.py CAPPED). False reads
        # "no such record in that bucket now": a seat whose ack the store no longer holds would read false, not proved unbooted.
        acked = {((e.get("meta") or {}).get("chair"), (e.get("meta") or {}).get("generation")) for e in store.bucket(("event", "booted")) if e.get("arc") == arc}
        for r in rows:
            rec = {"chair": r.get("chair"), "arc": r.get("arc"), "state": r.get("state"), "presence": r.get("presence"),
                   "generation": r.get("generation"), "vendor": r.get("vendor"), "occupant_pid": r.get("pid"),
                   "occupant_model": r.get("model"), "occupant_workspace": r.get("cwd"), "spawned_at": r.get("spawned_at"),
                   "booted": (r.get("chair"), r.get("generation")) in acked}
            row = project(rec, SEATING, f"seating[{r.get('chair')}]", problems)
            if row is not None:
                row["roles"] = list(cfg.roles_of(r.get("chair")))
                out.append(row)
        return out

    def lifecycle_section():
        """Read-only: the roster rows' own handoff, hold, pending-target and context fields. Never Requests.hold_for (it can clear a
        hold and write), never the hold's session, the target's launch row or a boot manifest."""
        rows = _rows(store, arc)
        if rows is None:
            return {"unknown": "the roster has not been built yet"}
        out = []
        for r in rows:
            where = f"lifecycle[{r.get('chair')}]"
            row = project(r, LIFECYCLE, where, problems)
            if row is None:
                continue
            for key, spec, source in (("handoff", HANDOFF, r.get("handoff")), ("hold", HOLD, r.get("handoff_override")),
                                      ("target", TARGET, r.get("oc_target")), ("context", CONTEXT, r.get("context"))):
                if isinstance(source, dict):
                    got = project(source, spec, f"{where}.{key}", problems)
                    if got:
                        row[key] = got
                elif source is not None:
                    problems.append(f"{where}.{key}: malformed")
            out.append(row)
        return out

    def limits_section():
        """The numbers only. `roles` and `seats` are the configured limits (the defaults when none are set); the window-adjusted ones a
        seat is actually held to ride lifecycle[*].context.seam and .limit."""
        table = cfg.role_limits or roomconfig.default_limits()
        return {"source": "configured" if cfg.role_limits else "defaults",
                "roles": {role: project(lim, LIMITS, f"role_limits.{role}", problems) for role, lim in sorted(table.items())},
                "seats": {name: project(cfg.limits_of(name), LIMITS, f"role_limits.seats[{name}]", problems)
                          for name in sorted(cfg.chairs) if cfg.arc_of(name) in (None, arc)}}

    def failures_section():
        events = [e for e in store.all_events() if e.get("arc") == arc and (e.get("meta") or {}).get("event") in FAILURE_EVENTS]
        return [p for p in (project({"id": e.get("id"), "kind": e["meta"]["event"], "chair": e["meta"].get("chair"), "ts": e.get("ts")},
                                    FAILURE, f"failures[{e.get('id')}]", problems) for e in events[-20:]) if p is not None]

    def usage_section():
        """P38: the room's own usage reporters (store.usage, room/usage.py), whitelisted. A meter not read yet says so, never an empty list."""
        meter = getattr(store, "usage", None)
        if not isinstance(meter, dict) or not isinstance(meter.get("reporters"), list):
            return {"unknown": "the usage meter has not been read yet"}
        out = []
        for r in meter["reporters"][:8]:
            row = project(r, USAGE_REPORTER, f"usage[{_dict(r).get('id')}]", problems)
            if row is not None:
                row["windows"] = [w for w in (project(w, USAGE_WINDOW, f"usage[{row.get('id')}].windows", problems)
                                              for w in (_dict(r).get("windows") or [])[:6] if isinstance(w, dict)) if w is not None]
                out.append(row)
        return {"reporters": out}

    def approvals_section():
        if overrules is None:
            return {"unknown": "no approvals service on this daemon"}
        view = overrules.rows(arc)
        pick = lambda rows, where: [p for p in (project(r, APPROVAL, where, problems) for r in rows[:20]) if p is not None]
        return {"open": pick(view["approvals"], "approvals.open"), "answered": pick(view["answered"], "approvals.answered"),
                "due": view["due"] if isinstance(view.get("due"), int) else None}

    out = {"mode": mode if isinstance(mode, str) else None,
           "roots": (project(roots, ROOTS, "roots", problems) if isinstance(roots, dict)
                     else {"unknown": "this daemon reports no roots" if roots is None else "roots was malformed"}),
           "seats": _section("seats", seats_section, problems, timings),
           "seating": _section("seating", seating_section, problems, timings),
           "lifecycle": _section("lifecycle", lifecycle_section, problems, timings),
           "role_limits": _section("role_limits", limits_section, problems, timings),
           "requests": _section("requests", requests_section, problems, timings),
           "failures": _section("failures", failures_section, problems, timings),
           "approvals": _section("approvals", approvals_section, problems, timings), "usage": _section("usage", usage_section, problems, timings),
           "not_served": NOT_SERVED}
    out["problems"] = problems[:40]
    return _fit(scrub(out), STATE_BYTES, ("requests", "failures", "approvals", "lifecycle", "seating", "seats", "role_limits"))


def vars_of(chair):
    """A Chair's fields as a dict for the whitelist: only the names SEAT maps are ever read."""
    return {k: getattr(chair, k, None) for k in SEAT if getattr(chair, k, None) is not None}


# ---- read (room_read) ------------------------------------------------------------------------------------------------
def _size(out):
    return len(json.dumps(out, default=str).encode("utf-8"))


def _cut(out, keys, from_front=False):
    """Trim the SCRUBBED answer to READ_BYTES, one item at a time from the longest list in `keys`, and name every cut in `cut`.
    -> {key: items removed}. Nothing left to cut while still over the cap is a refusal, never an oversize answer."""
    cut = {}
    while _size(out) > READ_BYTES:
        key = max((k for k in keys if out.get(k)), key=lambda k: len(out[k]), default=None)
        if key is None:
            raise ValueError(f"the answer is still over {READ_BYTES} bytes with nothing left to cut")
        out[key].pop(0 if from_front else -1)
        cut[key] = cut.get(key, 0) + 1
        out["cut"] = dict(cut)
    return cut


def _handoff_read(store, arc, params, requests, problems):
    rid, receipt = params.get("request"), params.get("receipt_id")
    if not isinstance(rid, str) or not re.fullmatch(r"rq-[a-z][a-z0-9_]{0,63}-g\d+-[0-9a-f]{8}", rid):
        raise ValueError("read handoff needs an exact request id")
    if receipt is not None and (not isinstance(receipt, str) or not re.fullmatch(r"[0-9a-f]{32}", receipt)):
        raise ValueError("read handoff receipt_id is 32 lowercase hex")
    if requests is None:
        return {"unknown": "no request store on this daemon"}
    matches = [r for r in requests() if isinstance(r, dict) and r.get("arc") == arc and r.get("id") == rid]
    if len(matches) != 1:
        return {"unknown": "request not found on this arc" if not matches else "request identity is ambiguous"}
    view = handoff_status.fold(matches[0], handoff_status.evidence(store, arc), receipt)
    out = project(view, {"request": ("id",), "chair": ("id",), "generation": ("int",), "candidate": ("int",),
                        "successor": ("int",), "state": ("id",), "reason": ("text", 600), "ack": ("id",),
                        "exchange": ("id",), "reconcile": ("id",), "stage": ("text", 40), "action": ("id",),
                        "evidence": ("map", ("id",), 8)}, "handoff", problems)
    out["doc"] = project(view["doc"], {"sha256": ("digest",), "size": ("int",), "availability": ("id",)}, "handoff.doc", problems)
    out["alert"] = project(view["alert"], {"state": ("id",), "opened": ("id",), "closed": ("id",),
                                           "resolution": ("id",), "superseding_request": ("id",),
                                           "superseding_generation": ("int",)}, "handoff.alert", problems)
    return out


ANCHOR_DOC = {"name": ("text", 120), "mode": ("id",), "sha256": ("digest",)}


def _anchor_read(store, arc, params, problems):
    """P46 kind `anchor`: BOOT-MANIFEST evidence, not an OC re-anchor (anchor_served is the OC's later one, and is not read here). What the
    newest accepted boot ack of one chair (default: this room's OC) was shown: the manifest's sha256 and count, and each doc's name, mode
    (read, import, index) and sha256 where it has one. The room's own `booted` event carries it (occupancy.boot_ack); no file is opened and
    no path is served. `unknown` names why when there is no chair, no ack or no docs: a caller treats that as not proved, never as green."""
    cfg = roomconfig.current()
    chair = params.get("chair")
    if chair is None:
        chair, why = _oc(arc, cfg)
        if chair is None:
            return {"arc": arc, **why}
    elif not (isinstance(chair, str) and chair in cfg.chairs and cfg.arc_of(chair) in (None, arc)):
        raise ValueError("read anchor takes the name of a chair of this room")
    ack = None
    for e in store.bucket(("event", "booted")):                  # uncapped, first-sight order: the later of two acks in one generation wins (a resumed generation can ack a new manifest)
        m = e.get("meta") or {}
        if e.get("arc") == arc and m.get("chair") == chair and type(m.get("generation")) is int and (ack is None or m["generation"] >= ack["generation"]):
            ack = m
    if ack is None:
        return {"arc": arc, "chair": chair, "unknown": "no accepted boot ack for this chair in the log"}
    docs = [d for d in (project(d, ANCHOR_DOC, f"anchor.docs[{i}]", problems) for i, d in enumerate(ack.get("docs") or ())
                        if isinstance(d, dict)) if d is not None]
    if not docs:
        return {"arc": arc, "chair": chair, "generation": ack["generation"], "unknown": "the boot event names no docs"}
    out = {"arc": arc, "chair": chair, "generation": ack["generation"], "source": "boot_manifest", "docs": docs}
    out.update(project(ack, {"sha256": ("digest",), "count": ("int",)}, "anchor", problems) or {})
    return out


GUEST = {"name": ("id",), "revoked": ("bool",), "unseated": ("bool",), "wake": ("id",), "joined": ("bool",), "added_by": ("id",), "unarmed_why": ("text", 200)}


def _guests_read(arc, guests, problems):
    """P46-8 kind `guests`: each guest's name, whether it is revoked and whether that revoke was an unseat (P46-38: a reseat can still seat the
    name; absent from an older room, which is not incomplete), its wake KIND (never a thread or session), whether it ever joined, who
    added it (steward:<receipt id> for a Steward add) and why its last join did not arm a wake. `complete` is true only for a whole,
    well-formed, uncut answer; a registry that will not read is `unknown`, never no guests."""
    if guests is None:
        return {"arc": arc, "complete": False, "unknown": "no guest registry on this daemon"}
    try:
        rows = guests()
    except Exception as e:                      # noqa: BLE001: named in the answer; the Steward reconciles, it never reads a failure as empty
        return {"arc": arc, "complete": False, "unknown": f"the guest registry could not be read ({type(e).__name__})"}
    shown = [p for p in (project(r, GUEST, f"guests[{i}]", problems) for i, r in enumerate(rows)) if p is not None]
    for i, p in enumerate(shown):                   # project() omits a missing or null field silently; added_by and unarmed_why may be null, these four may not
        problems += [f"guests[{i}].{k}: missing" for k in ("name", "revoked", "wake", "joined") if k not in p]
    return {"arc": arc, "guests": shown, "complete": not problems and len(shown) == len(rows)}


LIVE_SLOTS = ("current", "candidate", "prev", "seating", "appserver")
LIVE_THREAD = {"chair": ("id",), "generation": ("int",), "slot": ("id",), "thread_id": ("pane",)}


def read(store, arc, body, git=None, approvals=None, requests=None, threads=None, guests=None, control=None):
    """One of READ_KINDS. `git` () -> steward_git.view's record and `approvals` (n) -> the newest n approval events (SQLite) are the server's;
    a kind whose source is absent answers "unknown". `control` () -> this room's push control view (cache and store only, P36-26 2a) adds `control`
    to a push read, built before the scrub and kept out of the cut, so the cap trims rows and never it; None adds no field (an older room). `body` is {"kind": ..., "params": {...}}: unknown keys and params are refused by name (ValueError), a caller never
    names an arc, and the SCRUBBED answer is within READ_BYTES on every branch, each cut named. A log page's cursor follows the last event
    SERVED, so a trimmed event is the first of the next page; a bare tail trims its old end and says where it now starts."""
    from . import mcp
    if not isinstance(body, dict) or set(body) - {"kind", "params"} or body.get("kind") not in READ_KINDS:
        raise ValueError(f"read takes kind (one of {list(READ_KINDS)}) and optional params, nothing else")
    kind, params = body["kind"], body.get("params", {})
    allowed = {"log": LOG_KEYS, "rows": ROWS_KEYS, "board": BOARD_KEYS, "roster": (), "push": PUSH_KEYS, "git": GIT_KEYS,
               "desk": DESK_KEYS, "handoff": ("request", "receipt_id"), "live_threads": (), "anchor": ("chair",), "guests": ()}[kind]
    if not isinstance(params, dict) or set(params) - set(allowed):
        extra = sorted(set(params) - set(allowed)) if isinstance(params, dict) else ["params"]
        raise ValueError(f"read {kind} does not take {extra}; it takes {list(allowed)}")
    problems, tail, more = [], False, 0
    try:
        if kind == "log":
            limit = params.get("limit", LOG_LIMIT)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit > LOG_LIMIT:
                raise ValueError(f"read log limit is an integer of at most {LOG_LIMIT}")
            page = mcp.log_page(store, dict(params), arc)
            tail = bool(page.get("tail"))
            out = {"boot_id": page["boot_id"], "events": [r for r in (_event(store, e, problems) for e in page["events"]) if r is not None],
                   "cursor": page["cursor"], "more": bool(page.get("more"))}
            if tail:
                out.update(tail=True, older=bool(page.get("older")), oldest_seq=page.get("oldest_seq"))
            keys = ("events",)
        elif kind == "handoff":
            out, keys = _handoff_read(store, arc, params, requests, problems), ()
        elif kind == "anchor":
            out = _anchor_read(store, arc, params, problems)
            keys = ("docs",) if "docs" in out else ()
        elif kind == "guests":
            out = _guests_read(arc, guests, problems)
            keys = ("guests",) if "guests" in out else ()
        elif kind == "live_threads":                    # P42-3: ids only. complete is true only for a full, unmalformed, uncut answer from a restored room
            if threads is None:
                out, keys = {"arc": arc, "complete": False, "unknown": "no restored occupancy on this daemon"}, ()
            else:
                seats = [p for p in (project(r, LIVE_THREAD, "live_threads", problems) for r in threads()) if p is not None]
                for p in seats:                         # project() omits a missing or null field silently: a live id lost that way must not read as complete
                    need = ("thread_id", "slot") if p.get("slot") == "appserver" else ("thread_id", "slot", "chair", "generation")
                    problems += [f"live_threads.{k}: missing" for k in need if k not in p]
                    if p.get("slot") not in LIVE_SLOTS:
                        problems.append("live_threads.slot: not a known slot")
                out, keys = {"arc": arc, "seats": seats, "complete": not problems}, ("seats",)
        elif kind == "rows":
            page = mcp.rows_view_checked(store, arc, dict(params))
            more = page["more"]
            out = {"arc": arc, "rows": [p for p in (project(r, NOTE | {"roles": ("list", ("id",), 6)}, f"rows[{r.get('id')}]", problems)
                                                    for r in page["rows"]) if p is not None], "more": more}
            keys = ("rows",)
        elif kind == "board":
            shown = mcp.board_show(store, arc, dict(params))
            out = {"arc": arc, **{s: [_clip(str(line), 240) for line in shown[s][:100]] for s in ("tobuild", "deferred", "skipped")},
                   "built": shown["built"]["counts"]}
            keys = ("tobuild", "deferred", "skipped")
        elif kind == "push":
            limit = params.get("limit", 20)
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= PUSH_LIMIT:
                raise ValueError(f"read push limit is an integer from 1 to {PUSH_LIMIT}")
            rows, more = _push_rows(store, arc, limit, problems)
            out, keys = {"arc": arc, "rows": rows, "more": more}, ("rows",)
            if control is not None:
                out["control"] = _control_out(control)
        elif kind == "desk":
            limit = params.get("limit", 20)
            if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= DESK_LIMIT:
                raise ValueError(f"read desk limit is an integer from 1 to {DESK_LIMIT}")
            if approvals is None:
                out, keys = {"arc": arc, "unknown": "no approval history on this daemon"}, ()
            else:
                rows, more, horizon = _desk_rows(approvals, limit, problems)
                out, keys = {"arc": arc, "rows": rows, "more": more, "horizon": horizon}, ("rows",)
        elif kind == "git":
            if len(params) > 1 or any(not isinstance(v, str) or not 1 <= len(v) <= 200 for v in params.values()):
                raise ValueError("read git takes one worktree path or one branch name (a string of 1 to 200 characters), not both")
            out = {"arc": arc, **(_git_view(git, problems, params) if git else {"unknown": "no git view on this daemon"})}
            keys = ("worktrees", "branches")
        else:
            out, keys = {"roster": _roster(store, arc, roomconfig.current(), problems)}, ("roster",)
    except mcp.ToolError as e:
        raise ValueError(str(e)) from None
    out["problems"] = problems[:40]
    out = scrub(out)
    cut = _cut(out, keys, from_front=tail)
    if cut:
        if kind == "log":
            if not out["events"]:
                raise ValueError("a single event is over the read cap")
            if tail:
                out.update(older=True, oldest_seq=out["events"][0]["seq"])
            else:
                out.update(cursor=out["events"][-1]["seq"], more=True)
        elif kind in ("rows", "push", "desk"):
            out["more"] = more + cut["rows"]
        elif kind in ("live_threads", "guests"):
            out["complete"] = False                    # a trimmed list is not an inventory
    return out
