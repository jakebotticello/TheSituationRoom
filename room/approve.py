"""The approval ladder (p3 §4.2), serviced for a chair's PreToolUse hook: POST /api/approve.

    L1          rules.py      allow / deny / escalate, by rule
    L2          @OC           an `ask` to oc, through the room (and the bridge, while oc is a relay seat)
    L2 (<seat>) a rule's `to` an `ask` to that seat instead
    L2 (@VAL)   a test run    an `ask` to the Validator (oc#102); with no VAL ready, denied at once, never sent to @OC
    No decider              deny when no eligible OC or leased Desk can rule; never ask owner
    L4          the clock     deny, naming the ask, after `hold_s`; the ask stays open

An escalation holds the call while it polls for an answer FROM THE ASK'S TARGET OR OWNER, never from
anyone else and never from the asker. Only a room `answer` whose refs name the ask id counts (mcp `answer`, the
cockpit). A relay file never decides: its author is its filename, which anyone who can write the relay folder can set.
The answer's word decides:
    approve | allow | done -> allow · deny | withdrawn -> deny
    deferred               -> not a decision: skipped, and the hold keeps looking until L4
    no word at all         -> deny, "no disposition given"
    any other word         -> deny, naming the word. Never a guess.

The instrument: every decision is remembered by tool_use_id, and saw_post() marks the ones whose
PostToolUse fired. So report() says whether an `allow` was followed by the tool actually RUNNING (an
allow that never ran means something under the hook refused it) and whether a `deny` was obeyed.
"""
import collections
import hashlib
import json
import os
import subprocess
import threading
import time

from . import config, context, db, handoff_override, migrate, overcap, resolve, reviews, roomconfig, roster, seam_gate, slowreq, steward
from .codex import mask_userinfo
from . import roles as role_table
from .desk import APPROVAL
from .mcp import BODY_CAP, CAP_OPEN_TOOLS, ToolError, desk_may_answer_oc, resolved
from .rules import Rules, RulesError, quote
from .approval_overrule import Overrules

PAYLOAD_KEYS = ("tool_name", "tool_input", "tool_use_id", "session_id", "cwd", "permission_mode")
ALLOW_WORDS = {"approve", "allow", "done"}
DENY_WORDS = {"deny", "withdrawn"}
WAIT_WORDS = {"deferred"}
REMEMBER = 2000              # decisions kept for the instrument
UNRAN_AFTER_S = 60           # an allow with no PostToolUse this long after is counted as not run
SUMMARY_MAX = 300
GIT_TIMEOUT_S = 3            # per git call in tree_fingerprint: two calls, so at most 6 s before the hold clock starts
VAL_ASKS_MAX = 64            # open asks (test run or config surface) an identical retry can still join; the oldest go first
CFG_JOIN_TTL_S = 24 * 3600   # a config-surface answer is joined by an identical retry only this long after the ask was raised
FAILED_IDS_SHOWN, FAILED_IDS_CHARS = 40, 4000     # oc#276: failing test ids a seam result line names, whole ids only


def _what(tool_input):
    """The call's one telling field (command, path or url). A tool with none of them, like a Skill {skill, args}, a
    `query` or another MCP server's tool, shows its WHOLE input as sorted-key JSON, never "" (oc#64: OC approved blind)."""
    ti = tool_input if isinstance(tool_input, dict) else {}
    return str(ti.get("command") or ti.get("file_path") or ti.get("notebook_path") or ti.get("path") or ti.get("url")
               or json.dumps(ti, sort_keys=True, ensure_ascii=False, default=str))


def summarize(tool, tool_input):
    """A short LABEL for the log's approval record, never for an ask: authority-bearing text is `exact` (oc#53)."""
    what = mask_userinfo(" ".join(_what(tool_input).split()))
    return f"{tool} {what[:SUMMARY_MAX] + ('…' if len(what) > SUMMARY_MAX else '')}".strip()


def tree_fingerprint(cwd):
    """oc#176: a hash of the git tree at `cwd`: HEAD plus the size and mtime of every path git reports as changed or
    untracked. None when git cannot say (not a repo, a timeout): the caller then never joins an earlier ask. Status paths
    are relative to the repo's top level, whatever `cwd` is inside it, so they are joined onto that (Fable F1)."""
    def git(*args):
        # a status that takes no index lock (it must not fail a chair's concurrent add or commit) and runs no fsmonitor
        # hook out of the cwd repo's config, which would execute as the daemon (Fable F3, F4)
        done = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", cwd, *args],
                              capture_output=True, timeout=GIT_TIMEOUT_S, check=True)
        return done.stdout
    try:
        top_head, status = git("rev-parse", "--show-toplevel", "HEAD"), git("status", "--porcelain", "-z", "--no-renames",
                                                                         "--untracked-files=all")
    except (OSError, subprocess.SubprocessError):
        return None
    top, _, head = top_head.decode("utf-8", "replace").strip().partition("\n")
    h = hashlib.sha256(head.encode())
    for entry in sorted(e for e in status.split(b"\0") if e):          # -z ends in a NUL: the empty tail is no path
        h.update(entry + b"\0")
        try:
            st = os.stat(os.path.join(top, entry[3:].decode("utf-8", "replace")))
            h.update(f"{st.st_size}:{st.st_mtime_ns}".encode())
        except OSError:
            h.update(b"gone")
    return h.hexdigest()


# A subagent's ask names WHAT is spawned (oc#53b, oc room:17644): its type, its description and any model, each quoted.
# Its prompt is left out: it can run past BODY_CAP, and the spend OC approves is the agent, not the prompt's words. The
# fields that change WHAT runs (cxqc#1) are in: where it runs (isolation), whether it detaches, and its name.
AGENT_TOOLS = ("Agent", "Task")
AGENT_KEYS = ("subagent_type", "description", "model", "isolation", "run_in_background", "name")


def exact(tool, tool_input, show_change=True):
    """The call's complete command or path, and a mutation's change when present, for the ask OC approves. Quoting keeps
    spacing and newlines on one line; no summarizer or ellipsis touches it. A subagent call shows AGENT_KEYS instead.
    A config grant uses its separate complete change preview, so show_change=False avoids showing it twice."""
    if tool in AGENT_TOOLS:
        ti = tool_input if isinstance(tool_input, dict) else {}
        return " ".join([tool, *(f"{k}={quote(ti[k])}" for k in AGENT_KEYS if ti.get(k) is not None)])
    sandbox_flag = (" dangerouslyDisableSandbox=true" if isinstance(tool_input, dict)
                    and tool_input.get("dangerouslyDisableSandbox") else "")
    if show_change and tool in ("Edit", "Write", "MultiEdit", "NotebookEdit") and isinstance(tool_input, dict) and any(
            key in tool_input for key in ("old_string", "new_string", "content", "edits", "new_source")):
        return f"{tool} {json.dumps(tool_input, sort_keys=True, ensure_ascii=False, default=str)}"
    return f"{tool} {quote(_what(tool_input))}{sandbox_flag}"


def call_text(tool, tool_input, changes=None):
    """The whole call as the ask shows it and a config join keys on, raw and unmasked: a Codex patch is its complete change list
    (every path, kind, move target and diff), never the first path the judge was handed; any other call is `exact`."""
    if changes:
        return "Codex patch " + json.dumps(changes, sort_keys=True, ensure_ascii=False, default=str)
    return exact(tool, tool_input)


def failed_ids_line(receipt):
    """oc#276: the failing test ids of a seam receipt, for the end of its result line (outside the body's cut, so a long
    run keeps its names). Whole ids only, up to FAILED_IDS_SHOWN and FAILED_IDS_CHARS; the rest are counted, and the
    receipt in meta holds them all. A receipt with no `failed` (an older one) adds nothing."""
    ids = receipt.get("failed")
    if not isinstance(ids, list) or not ids:
        return ""
    ids = [str(i) for i in ids]
    shown, size = [], 0
    for i in ids[:FAILED_IDS_SHOWN]:
        if size + len(i) > FAILED_IDS_CHARS:
            break
        shown.append(i)
        size += len(i) + 2
    more = len(ids) - len(shown)
    return f" failed ids ({len(ids)}): " + "; ".join(shown) + (f"; +{more} more; full list in receipt meta" if more else "")


class ApprovalError(ValueError):
    pass


def cap_input(ref, ctx, started, now, cwd=None, vendor=None):
    """The hard stop's input for one chair (oc#182): None while it has no booted occupant, else {session, used,
    booted_s, cwd, path, error}. `ctx` is context.context_of for the occupant's own session, read at the call (a statusline
    naming another session is already dropped there); used is None when it holds no count, and then `cwd`, `path` and
    `error` say where the reader looked and why it found none (oc#226). booted_s counts from the boot ack, floored
    at the daemon's start `started` (occ room:44416): a restart's restored ref keeps its old spawn clock. `vendor`, `window`
    and `read_at` (the window's freshness) feed context.limits_with_window, the limits' one shared answer."""
    if ref is None or ref.booting is not None or not ref.session_id:
        return None
    used = (ctx or {}).get("used")
    return {"session": ref.session_id, "used": used if type(used) is int else None,
            "booted_s": now - max(ref.booted_at or ref.since, started),
            "cwd": cwd, "path": (ctx or {}).get("path"), "error": (ctx or {}).get("error"),
            "vendor": vendor, "window": (ctx or {}).get("window"), "read_at": (ctx or {}).get("read_at")}


MIGRATING = object()          # _target's answer while every OC holder is mid-migration
OC_SELF = object()            # _target's answer when the asker is the OC chair and no other OC can be reached
OC_SELF_DENY = ("ROOM: outside the OC chair's grants; use a room tool, or room.ask jake if you truly need him "
                "(an OC chair's own escalation has no other OC to ask)")
# The hard stop (owner room:43352, oc#182): what a capped chair may still call, by exact name; ToolSearch loads their
# deferred schemas. note stays open because an OC's handoff needs a note from its generation (note 73581). mcp.Room.call
# closes the same room tools, so a Codex chair's room calls meet it too (cc9#4).
CAP_OPEN = frozenset({f"mcp__room__{t}" for t in CAP_OPEN_TOOLS} | {"ToolSearch"})
OC_CAP_WHY = ("ROOM: the room has ended this OC generation's work: hand off now. say, note, handoff and inbox stay "
              "open, and the Desk holds OC's approvals until a new OC boots")
# A capped VAL has no authority to lend, so its test asks wait for a new VAL (oc g63 room:45015).
VAL_CAP_WHY = ("ROOM: the room has ended this VAL generation's work: hand off now. say, note, handoff and inbox stay "
               "open, and test asks wait for a new VAL")
CAP_WHY = "ROOM: the room has ended this generation's work: hand off now. say, note, handoff and inbox stay open"
VAL_ABSENT = object()         # _target's answer to a test ask when no VAL can rule on it
VAL_ABSENT_DENY = ("ROOM: no VAL can rule on this test run (none seated, or it is capped or booting), so it waits for "
                   "one. Test asks never go to OC instead (owner room:44088)")
NO_DECIDER = object()         # _target's answer when nobody may rule on the ask: a loud deny, never an ask to the owner
NO_DECIDER_DENY = ("ROOM: nobody can rule on this ask right now (no OC can be reached, or no eligible Desk on this ask's "
                   "arc is ready under the lease; the leased Desk may not rule a config-surface grant or its own ask), "
                   "so it is denied and the owner is not asked")
LEASE_WHY = "an all-hands focus on a fix and new OC"          # The owner's words, room:43352


class Approvals:
    def __init__(self, room, rules=None, workspace_of=None, clock=time.monotonic, sleep=time.sleep, poll_s=0.5,
                 session_of=None):
        self.room, self.rules = room, rules or Rules()
        self.workspace_of = workspace_of or (lambda chair: None)
        # session_of(chair) -> {"occupant_session", "vendor"} of the chair's CURRENT occupant, from occupancy (oc#48's
        # session proof, injected, never a global). None until the occupancy exists: nothing is session-bound then.
        self.session_of = session_of or (lambda chair: None)
        # cap_state(chair) -> None while the chair has no booted occupant, else cap_input's {session, used, booted_s}: the
        # hard stop's one input, set by __main__. None here, so a room with no context reader caps nothing.
        self.cap_state = lambda chair: None
        self.hold_for = lambda chair: None
        self._capped_told = set()                     # (chair, session, reason) already told
        self._last_used = {}                          # chair -> (session, used, when, limits) of its last good count
        self._dark = {}                               # chair -> (session, since) while a held count is unreadable
        self._lease = {}                              # arc -> the Desk's lease while that arc's OC is capped
        self._outages = set()                         # (arc, key) with no VAL / no decider ready (one line per outage)
        self.clock, self.sleep, self.poll_s = clock, sleep, poll_s
        self.decls_path = config.DECLS_PATH      # a Codex relay seat is only in the declarations, never the roster
        self._lock = threading.Lock()
        self._seen = collections.OrderedDict()        # tool_use_id -> decision row
        self._orphan_posts = 0
        self._holding = collections.Counter()         # chair -> escalations being held right now
        self._val_asks = {}                           # oc#176: _join_key -> the open test-run or config ask an identical retry joins
        self.seams = seam_gate.Ledger()               # focused test runs the gate allowed or VAL approved (oc g184)
        self.overrules = Overrules(self)

    # ---- the hook's call ------------------------------------------------------------------------
    def decide(self, chair, payload, generation=None, *, action_context=None, policy_deny=None):
        """-> {decision: allow|deny, reason, rung, class, rule, ask}. Raises ApprovalError on a bad body. `generation`: the
        caller's, from its verified credential at judge time (the gate's `who`, a Codex app-server's start), never a
        roster lookup after; the audit records "unknown" when there is none (oc#17, oc room:31880)."""
        if not isinstance(payload, dict):
            raise ApprovalError("approve body must be a JSON object")
        unknown = sorted(set(payload) - set(PAYLOAD_KEYS))
        if unknown:
            raise ApprovalError(f"/api/approve does not handle {unknown}; it accepts {list(PAYLOAD_KEYS)}")
        tool = payload.get("tool_name")
        if not isinstance(tool, str) or not tool:
            raise ApprovalError("tool_name is missing")
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        context = dict(self.session_of(chair) or {}, session_id=payload.get("session_id"))
        binding = self.overrules.bind(chair, payload, generation, action_context)
        audit = {"tool": tool, "tool_use_id": payload.get("tool_use_id"),
                 "generation": generation if generation is not None else "unknown",
                 "session_id": payload.get("session_id") or "unknown",
                 "permission_mode": payload.get("permission_mode")}
        admitted = self.overrules.retry(binding, dict(audit, **{"class": "overrule", "rule": "Jake overrule"}))
        if admitted:
            row = self._remember(payload.get("tool_use_id"), chair, tool, "Jake overrule", "allow")
            if row is not None:
                row["event_id"] = admitted["id"]
            return {"decision": "allow", "reason": admitted["body"], "rung": "Jake overrule",
                    "class": "overrule", "rule": "Jake overrule", "ask": None}
        past = self.past_hard(chair)
        capped = self._enforced(chair, past)
        arc = self.room._arc(chair) if self.room is not None else config.ROOM_ARC
        self.desk_lease(arc)                         # its start and its end are recorded where they happen
        if past == "hard" and not capped:
            self._tell_capped(chair, "oc_hard")
        if capped and tool not in CAP_OPEN:
            self._tell_capped(chair, capped)
            verdict = {"disposition": "deny", "why": self.cap_why(chair), "class": "cap", "rule": "cap"}
        elif policy_deny:
            verdict = {"disposition": "deny", "class": policy_deny["class"], "why": policy_deny["why"],
                       "rule": "adapter policy"}
        else:
            verdict = self.rules.evaluate(tool, tool_input, payload.get("cwd"), self.workspace_of(chair), chair=chair,
                                          context=context)
            checked = [verdict]
            if action_context and action_context.get("checks"):
                checked = [self.rules.evaluate(check["tool_name"], check["tool_input"], payload.get("cwd"),
                           self.workspace_of(chair), chair=chair, context=context) for check in action_context["checks"]]
                verdict = next((v for v in checked if v["disposition"] == "deny"),
                               next((v for v in checked if v["disposition"] == "escalate"), checked[0]))
            if verdict["disposition"] != "deny":
                verdict = self._unreviewed_commit(arc, checked) or verdict
        ask, seam = None, None
        if (verdict["disposition"] == "escalate" and verdict["class"] == "test run"
                and role_table.selector_address(verdict.get("to")) == "@" + role_table.with_behavior("validates")[0]):
            seam, verdict = self._seam_gate(chair, tool, tool_input, payload, verdict)
        pending = None
        if verdict["disposition"] in ("deny", "escalate"):
            pending = self.overrules.record(binding, dict(audit, **{"class": verdict["class"], "rule": verdict["rule"]}),
                                            f"{tool}: permission {verdict['disposition']}; complete call available privately.")
        if verdict["disposition"] == "escalate":
            changes = action_context.get("changes") if action_context else None
            with self._lock:
                self._holding[chair] += 1          # a held approval is outstanding: no handoff may cut over it
            try:
                rung, decision, reason, ask = self._escalate(chair, tool, tool_input, verdict,
                                                             self._join_key(chair, generation, context, payload, tool,
                                                                            tool_input, verdict, seam, changes), pending=pending,
                                                             **({"changes": changes} if changes else {}))
            finally:
                with self._lock:
                    self._holding[chair] -= 1
            if seam and decision == "allow":       # VAL approved a nonce run: it gets its row now, never on the ask alone
                decision, reason = self._seam_record(seam, chair, payload.get("tool_use_id"), reason)
        else:
            rung, decision, reason = "L1", verdict["disposition"], verdict["why"]
        if pending:
            ev = self.overrules.finish(pending, dict(audit, decision=decision, rung=rung,
                                       **{"class": verdict["class"], "rule": verdict["rule"]}),
                                       f"{tool}: {decision} at {rung}. {reason}"[:1900], ask)
            decision, rung = ev["meta"]["decision"], ev["meta"]["rung"]
            if rung == "Jake overrule":
                reason = ev["body"]
        else:
            ev = None
        row = self._remember(payload.get("tool_use_id"), chair, tool, rung, decision)
        if ev is None and (rung != "L1" or decision == "deny" or verdict["rule"] in ("ROUTINE", "SEAM_GATE")):
            # An L1 allow is the common case (every Read); logging each would bury the stream. Every
            # other outcome is an event, so the stream shows each approval asked and who answered it. A ROUTINE allow
            # is logged too (oc#48): it is a call that used to ask, so the audit keeps what went through without one.
            ev = db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system",
                      body=f"{summarize(tool, tool_input)}: {decision} at {rung}. {reason}"[:1900], arc=arc,
                      refs=[ask] if ask else [],
                      meta={"event": "approval", "chair": chair,
                            "generation": generation if generation is not None else "unknown",
                            "session_id": payload.get("session_id") or "unknown",
                            "tool": tool, "rung": rung, "decision": decision,
                            "class": verdict["class"], "rule": verdict["rule"],
                            "tool_use_id": payload.get("tool_use_id"),
                            "permission_mode": payload.get("permission_mode")})
        if row is not None and ev is not None:
            row["event_id"] = ev["id"]        # so `ran` can point back at the approval it answers
        return {"decision": decision, "reason": reason, "rung": rung, "class": verdict["class"],
                "rule": verdict["rule"], "ask": ask}

    def _unreviewed_commit(self, arc, verdicts):
        """P54-35: the deny for a commit that would land bytes still due for review, else None. A projection or a file
        that cannot be read refuses too."""
        commits = [v["commit"] for v in verdicts if "commit" in v]
        if not commits:
            return None
        try:
            events = self.room.store.bucket(("event", reviews.EVENT))
            due = [row for tree, paths in commits for row in reviews.unreviewed(events, arc, tree, paths)]
        except Exception as e:                  # noqa: BLE001 — named in the refusal, never a silent allow
            why = f"ROOM: cannot check this commit for reviews still due ({type(e).__name__}: {e})"
        else:
            if not due:
                return None
            why = "ROOM: this commit holds bytes still due for review; the reviewer posts review op=result first: " + "; ".join(
                f"{row['path']} (review {row['review_id']}, {row['reviewer'] or 'no named reviewer'})" for row in due)
        return {"class": "git commit", "disposition": "deny", "why": why, "rule": "review due"}

    # ---- the focused test run (oc g184 room:171705, REV room:170328 and 171690) --------------------------------------------
    def _seam_gate(self, chair, tool, tool_input, payload, verdict):
        """(candidate or None, verdict). An ENG chair's exact nonce run on a worktree bound to it is allowed here, only after
        the ledger row is on disk; a refusal or any error leaves the @VAL ask, with the gate's reason added to its why."""
        cand = None
        try:
            cand, why = seam_gate.candidate(tool, tool_input, payload.get("cwd"), chair, self.rules.roles(chair))
            if not cand:
                return None, verdict
            stale = self.seams.last_open(chair, cand["wt"])
            if stale and not seam_gate.check(stale)[1]:
                self._seam_close(chair, stale, late=True)       # a valid receipt is the report; no receipt stays a hold
            ok, why = self.seams.issue(cand, chair, payload.get("tool_use_id"), "auto")
        except Exception as e:                      # noqa: BLE001: fails closed, to the ask VAL already answers
            # cand survives an issue error, so a VAL approval of that ask still reaches _seam_record (no untracked run)
            return cand, dict(verdict, why=f"{verdict['why']} [seam gate error: {type(e).__name__}: {e}]")
        if ok:
            return cand, {"class": "seam gate", "disposition": "allow", "rule": "SEAM_GATE", "to": None,
                          "why": f"a focused run on {cand['wt']}, recorded as {cand['nonce']} (oc g184)"}
        return cand, dict(verdict, why=f"{verdict['why']} [seam gate: {why}]")

    def _seam_record(self, cand, chair, tool_use_id, reason):
        """-> (decision, reason) after VAL approved a nonce run: the run's row is written now, so its receipt can be matched.
        A write that fails or a nonce already issued denies loudly; an untracked nonce run never executes."""
        try:
            ok, why = self.seams.issue(cand, chair, tool_use_id, "val")
        except Exception as e:                      # noqa: BLE001
            ok, why = False, f"{type(e).__name__}: {e}"
        if ok:
            return "allow", reason
        return "deny", f"ROOM: VAL approved this run, but the room could not record it ({why}); it is refused so no run goes untracked"

    def _seam_report(self, chair, tool_use_id):
        """A PostToolUse for a recorded run: read its receipt, close the row, and log one system line (never mail, so it wakes
        nobody; VAL reads `log kind=system q=seam run result` when it judges a landing)."""
        row = self.seams.take(tool_use_id)
        if row and row["chair"] == chair:
            self._seam_close(chair, row)

    def _seam_close(self, chair, row, late=False):
        """Read the row's receipt, close the row, log the result line. late: closed after PostToolUse, at the chair's next run or by
        seam_recover, because this run's PostToolUse never reached take (a red exit fires no PostToolUse, or a restart lost the
        pending key) or fired before the receipt was written. P54-9: a backgrounded run fires PostToolUse when the harness moves
        it, 70-82 s before seam_run writes the receipt (room:1488223), so a receipt still absent inside GRACE_S leaves the row
        open and logs nothing; seam_recover reads it again."""
        receipt, why = seam_gate.check(row)
        if why and not late and why.startswith(seam_gate.MISSING) and seam_gate.age_s(row) < seam_gate.GRACE_S:
            return
        self.seams.close(row["nonce"], "reported" if not why else "no_receipt")
        counts = (f"ran {receipt.get('ran')}, failures {receipt.get('failures')}, errors {receipt.get('errors')}, "
                  f"skipped {receipt.get('skipped')}, ok {receipt.get('ok')}, {seam_gate.bytes_line(receipt)}"
                  if receipt and not why else f"NO VALID RECEIPT: {why}")
        db.record(self.room.log, self.room.store, frm="room", to=["room"], kind="system", arc=self.room._arc(chair),
                  body=(f"seam run result{' (recovered late)' if late and not why else ''}: {chair} {row['tool_use_id']} on "
                        f"{row['wt']} ({row['via']}) {row['nonce']}, {' '.join(row['modules'])}: {counts}")[:1900]
                       + (failed_ids_line(receipt) if receipt and not why else ""),
                  meta={"event": "seam_run_result", "chair": chair, "wt": row["wt"], "nonce": row["nonce"],
                        "modules": row["modules"], "via": row["via"], "tool_use_id": row["tool_use_id"], "valid": not why,
                        "late": late, "receipt": receipt if not why else None, "problem": why})

    def seam_recover(self):
        """P54-9 (orch#539): the poller's second look at the ledger's open and no_receipt rows. A valid receipt closes its row
        `reported` and logs the result; an open row still without one past GRACE_S closes `no_receipt`, once. A no_receipt row
        without a valid receipt is left alone, so nothing logs per tick. A ledger that cannot be read raises, named, and the poller
        records it under "seams" (a missing file is no runs, as open_rows has it)."""
        try:
            rows = self.seams.open_rows()
        except (OSError, ValueError) as e:
            raise ValueError(f"the seam ledger cannot be read: {type(e).__name__}: {e}") from e
        for row in rows:
            if (problem := seam_gate.row_problem(row)):
                raise ValueError(f"the seam ledger cannot be read: {problem}")
            if not seam_gate.check(row)[1] or (row["state"] == "open" and seam_gate.age_s(row) >= seam_gate.GRACE_S):
                self._seam_close(row["chair"], row, late=True)

    def rules_pass(self):
        """cc1#3: the poller's check that rules.toml still parses. A refused reload keeps the last good rules serving, so
        it raises here and the poller records it in /api/state errors under "rules"; a good reload clears it."""
        self.rules.current()
        if self.rules.error or self.rules.warning:
            raise RulesError(self.rules.error or self.rules.warning)

    # ---- the hard stop and the Desk's lease (owner room:43352, oc g61 room:43560, oc#182) -----------------------------
    def capped(self, chair):
        """None, or why the room closes this chair's work: past_hard's answer, except that the CURRENT OC is never closed
        for "hard" (owner 10-4, oc g204 room:214319: "keeping a context starved OC is better than having no OC at all").
        It rules until a successor is current, and then it is `prev`, which the lease gate already limits to room tools."""
        return self._enforced(chair, self.past_hard(chair))

    def _enforced(self, chair, why):
        arc = self.room._arc(chair) if self.room is not None else config.ROOM_ARC
        return None if why == "hard" and any(chair in roomconfig.current().holders(r, arc)
                                           for r in role_table.with_behavior("never_hard_stopped")) else why

    def oc_past_hard(self, chair):
        """True for an OC holder at or past its hard stop: the room presses its handoff, and a successor that acked is
        promoted over it (occupancy._predecessor_free)."""
        return self.past_hard(chair) == "hard" and self._enforced(chair, "hard") is None

    def past_hard(self, chair):
        """None, or "hard", its used tokens at or past its hard stop
        (RoomConfig.limits_of; the owner's hold lifts it); "unknown", a count the room cannot read once its occupant has been
        booted CAP_GRACE_S. Fails CLOSED on an unknown count: a reader that went dark is a loud stop, not a silent lift.
        But a missed sample is not a dark reader: an unreadable count falls back to this session's last good one for
        CAP_READ_STALE_S, and the hard check runs on it (a 2 s blip closed OC four times, each with a Desk page). Never
        another session's count; one `cap_flap` per unreadable episode, one more when it reads again.
        A chair with no booted occupant is never capped here; a candidate meets its lease."""
        lim = roomconfig.current().limits_of(chair)
        st = self.cap_state(chair) if lim else None
        if not st:
            return None
        used, session, now, told = st.get("used"), st.get("session"), self.clock(), None
        with self._lock:
            good = self._last_used.get(chair)
            if used is not None:
                lim = context.limits_with_window(lim, st.get("vendor"), st, time.time())[0]
                self._last_used[chair] = (session, used, now, lim)
                dark = self._dark.pop(chair, None)
                told = ("end", dark) if dark else None
            elif good and good[0] == session and now - good[2] < config.CAP_READ_STALE_S:
                used, lim = good[1], good[3]               # the limits that went with that count, not a blip's bare ones
                if chair not in self._dark:
                    self._dark[chair] = (session, now)
                    told = ("start", good)
        if told:
            self._tell_flap(chair, st, now, *told)
        if used is not None:
            hard = handoff_override.limits(bool(self.hold_for(chair)), lim)["hard"]
            return "hard" if used >= hard else None
        return "unknown" if (st.get("booted_s") or 0) >= config.CAP_GRACE_S else None

    def _tell_flap(self, chair, st, now, state, held):
        """The room's record that a chair's count blipped, or read again, with oc#226's fields: the cause stays findable
        while the stop no longer fires on it. A system row to the chair and the Desk, as _tell_capped's."""
        meta = {"event": "cap_flap", "state": state, "chair": chair, "session_id": st.get("session")}
        if state == "start":
            meta.update(cwd=st.get("cwd"), path=st.get("path"), error=st.get("error"), last_used=held[1],
                        age_s=int(now - held[2]))
            body = (f"{chair}'s context count was unreadable ({st.get('error') or 'no reason given'}); its last good read, "
                    f"{held[1]} tokens {meta['age_s']} s ago, stands for up to {config.CAP_READ_STALE_S} s.")
        else:
            meta.update(dark_s=int(now - held[1]))
            body = f"{chair}'s context count reads again after {meta['dark_s']} s."
        db.record(self.room.log, self.room.store, frm="room", to=[chair, *roomconfig.current().holders(role_table.with_behavior("stands_in_for_escalations")[0], self.room._arc(chair))],
                  kind="system", arc=self.room._arc(chair), body=body, meta=meta)

    def cap_why(self, chair):
        """The deny reason a capped chair gets: OC's names the Desk's lease, VAL's the test asks that wait."""
        roles = roomconfig.current().roles_of(chair)
        if role_table.has_behavior(roles, "receives_escalations"):
            return OC_CAP_WHY
        return VAL_CAP_WHY if role_table.has_behavior(roles, "validates") else CAP_WHY

    def _tell_capped(self, chair, reason):
        """Once per (chair, session, reason): the chair and the Desk are told why its work is closed."""
        st = self.cap_state(chair) or {}
        session = st.get("session")
        with self._lock:
            if (chair, session, reason) in self._capped_told:
                return
            self._capped_told.add((chair, session, reason))
        meta = {"event": {"hard": "capped", "oc_hard": "past_hard"}.get(reason, "cap_unknown"), "chair": chair,
                "session_id": session, "reason": reason}
        if reason == "oc_hard":
            body = (f"{chair} is past its hard stop and keeps ruling until a successor is current: hand off now; the room "
                    f"promotes an acked candidate over it.")
        elif reason == "hard":
            body = f"{chair}'s work is closed by the room at its hard stop: hand off now."
        else:
            # oc#226: where the reader looked and what it said, so a stop on an unreadable count names its cause.
            meta.update(cwd=st.get("cwd"), path=st.get("path"), error=st.get("error"))
            body = (f"The room cannot read {chair}'s context (no token count for its session), so its work is closed until "
                    f"it can: check its statusline or rollout. It read cwd {st.get('cwd')}"
                    f"{', transcript ' + str(st['path']) if st.get('path') else ''}: {st.get('error') or 'no reason given'}.")
        db.record(self.room.log, self.room.store, frm="room", to=[chair, *roomconfig.current().holders(role_table.with_behavior("stands_in_for_escalations")[0], self.room._arc(chair))],
                  kind="system", arc=self.room._arc(chair), body=body, meta=meta)

    def desk_lease(self, arc=None):
        """True while the Desk holds OC's approvals: some OC holder is capped and none is a booted, uncapped occupant that
        can rule. It ends when a new OC boots. Its start and end are each one audited event, a say to the Desk and the
        OC holders (no ask on the owner's Desk, oc 214014). Session-scoped: the lease names the capped sessions it began for."""
        arc = arc or self.room.arc
        holders = roomconfig.current().holders(role_table.with_behavior("receives_escalations")[0], arc)
        capped = {h: self.capped(h) for h in holders}
        free = [h for h in holders if not capped[h] and self.cap_state(h)]
        active = any(capped.values()) and not free
        with self._lock:
            was = self._lease.get(arc)
            if active and was is None:
                self._lease[arc] = {"capped": {h: (self.cap_state(h) or {}).get("session") for h, r in capped.items() if r}}
            elif not active:
                self._lease.pop(arc, None)
            now = self._lease.get(arc)
        if now is not None and was is None:
            desk = list(roomconfig.current().holders(role_table.with_behavior("stands_in_for_escalations")[0], arc))
            occ = getattr(self.room, "occupancy", None)       # a start that names a candidate fell in a handoff window
            cand = {h: c.generation for h in holders if occ is not None and (c := occ.ref(h, "candidate")) is not None}
            db.record(self.room.log, self.room.store, frm="room", to=roomconfig.current().oversight_to(arc), kind="system",
                      arc=arc, body=(f"OC's approvals are under the Desk lease: {LEASE_WHY} (owner, room:43352). @OC asks may "
                            "go only to an eligible, ready DESK on this arc until an OC can rule again; with none, they "
                            "are denied. A config-surface grant and the Desk's own asks are denied meanwhile."),
                      meta={"event": "desk_lease", "state": "start", "capped": now["capped"], "desk": desk,
                            **({"candidate": cand} if cand else {})})
        elif was is not None and now is None:
            db.record(self.room.log, self.room.store, frm="room", to=roomconfig.current().oversight_to(arc),
                      kind="system", arc=arc, body="An OC can rule again; the Desk lease ended.",
                      meta={"event": "desk_lease", "state": "end", "capped": was["capped"]})
        return now is not None

    def boot_door_verdict(self, occupancy, chair, generation, payload):
        """A booting handoff candidate's one door past the lease (oc#88), the ONE composition the hook's gate (server
        _approve) and a Codex callback (__main__ judge) both call before their lease deny: the allow verdict when
        `generation` is the chair's booting candidate and this call is its canon boot read (rules' "boot grant") or a
        ToolSearch or Skill load that L1 allows, else None and the caller's lease deny stands. Never decide(): no hold,
        no ask."""
        if occupancy is None or generation is None or not occupancy.boot_door(chair, generation):
            return None
        if not isinstance(payload, dict) or not isinstance(payload.get("tool_name"), str):
            return None
        tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        verdict = self.rules.evaluate(payload["tool_name"], tool_input, payload.get("cwd"), self.workspace_of(chair),
                                      chair=chair)
        # Its room tools are deferred, so it must load mcp__room__say's schema to ack: ToolSearch only loads a schema, and
        # every tool it finds still meets the lease at its own call (cc7#7, cxc2 room:38550). L1 must allow it all the same.
        # Its ignition also names its posture Skill, so Skill gets the same door (orch#7): loading one grants nothing to the
        # tools it then calls, which meet their own gates.
        loading = payload["tool_name"] in ("ToolSearch", "Skill") and verdict["disposition"] == "allow"
        if not loading and (verdict["disposition"] != "allow" or verdict["rule"] != "boot grant"):
            return None
        return {"decision": "allow", "reason": verdict["why"], "rung": "L1", "class": verdict["class"],
                "rule": verdict["rule"], "ask": None}

    def _target(self, chair, verdict):
        """Who an escalation asks: `@OC` when a chair other than the asker holds OC and is reachable (a live room
        occupant; a relay seat cannot answer, so it never counts), else NO_DECIDER: a loud deny, never an ask to the owner (oc 214014).
        With no OC configured that is NO_DECIDER too. An explicit rules.toml target (jake included) is its own."""
        to = role_table.selector_address(verdict.get("to"))
        escalation = role_table.with_behavior("receives_escalations")[0]
        stand_in = role_table.with_behavior("stands_in_for_escalations")[0]
        escalation_to, desk_to = "@" + escalation, "@" + stand_in
        if to == "@" + role_table.with_behavior("validates")[0]:
            return self._val_target(chair)
        if to and to != escalation_to:
            return to
        cfg = roomconfig.current()
        arc = self.room._arc(chair)
        if cfg.holders(escalation, arc) and self.desk_lease(arc):
            # oc g61 room:43560: the Desk rules OC's asks while it holds the lease, but never a config-surface ask
            # and never its own ask (the asker is not the decider): both are denied. A capped Desk rules nothing
            # (oc#182), so with none ready the lease has no decider; one already held on it runs out to the hook's deny.
            def ready(holders):
                return any(self.room_reachable(h) and not self.capped(h) for h in holders)
            # The outage is the Desk's, whoever asks: the Desk's own ask meeting no OTHER Desk is a refusal, not an outage.
            self._decider_outage(arc, ready(cfg.holders(stand_in, arc)))
            desk = [h for h in resolved([desk_to], chair)[desk_to] if h in cfg.holders(stand_in, arc)]
            return desk_to if verdict.get("class") != "config surface" and ready(desk) else NO_DECIDER
        if cfg.holders(escalation, arc):
            occ = self.room.occupancy
            others = resolved([escalation_to], chair)[escalation_to]      # who @OC reaches from this asker: the say route's own rule
            if occ is not None and any(occ.migrating(h) for h in others):
                return MIGRATING                  # oc `_396` §E: refused, never rerouted to an away owner
            if any(self.room_reachable(h) for h in others):      # a relay seat cannot answer: only a room chair decides
                self._decider_outage(arc, True)
                return escalation_to
            # oc _916: the OC chair's own @OC has no other OC to reach, and a Desk click only blocks the owner (Canon §2.4).
            if chair in cfg.holders(escalation, arc):
                # The Steward room's only owner is Stew: no other owner can rule, and its own @OC is not a self-approval, so it asks the person
                # (P37-28b, revw 892604). Any other owner chair escalating its own call is still denied.
                return "jake" if chair == steward.PRIMARY and steward.is_steward_room() else OC_SELF
            self._decider_outage(arc, False)      # an OC is dead and uncapped: an ENG escalation is denied (oc 214014)
            return NO_DECIDER
        self._decider_outage(arc, False)          # no chair holds OC here, and a relay seat's file cannot answer (R1)
        return NO_DECIDER

    def _decider_outage(self, arc, ready):
        self._outage(arc, "decider", ready, "no_decider",
                     "Nobody can rule on escalations (no reachable OC, and no ready Desk under the lease): each is denied "
                     "until an OC is seated.", "An escalation has a decider again.")

    def _outage(self, arc, key, ready, event, start, end):
        """One line to OC and the Desk when an (arc, key) service goes unavailable and one when it returns, so someone seats
        it: `ready` is the current state, and only a change of it speaks."""
        with self._lock:
            was_out = (arc, key) in self._outages
            if ready:
                self._outages.discard((arc, key))
            else:
                self._outages.add((arc, key))
        if was_out == ready:
            db.record(self.room.log, self.room.store, frm="room", to=roomconfig.current().oversight_to(arc), kind="system",
                      arc=arc, meta={"event": event, "state": "end" if ready else "start"}, body=end if ready else start)

    def _val_target(self, chair):
        """`@VAL` when a VAL holder other than the asker is a live, booted, uncapped room occupant, else VAL_ABSENT: a test
        ask fails closed and never falls back to @OC (owner room:44088, oc g63 room:45015). An outage's start and its end
        are each one line to OC and the Desk, so someone seats a VAL."""
        occ = self.room.occupancy
        arc = self.room._arc(chair)
        target = "@" + role_table.with_behavior("validates")[0]
        ready = any(self.room_reachable(h) and occ.ref(h).booting is None and not self.capped(h)
                    for h in resolved([target], chair)[target])
        self._outage(arc, "val", ready, "val_absent", "No VAL can rule on test asks (none seated, or capped or booting): "
                     "each is denied until one is.", "A VAL is ruling on test asks again.")
        return target if ready else VAL_ABSENT

    def _relay_seat(self, instance, arc=None):
        arc = arc or (self.room.arc if self.room is not None else config.ROOM_ARC)
        with self.room.store.lock:
            if roster.relay_row(self.room.store.roster, instance, arc) is not None:
                return True
        return bool(self.decls_path and migrate.declared(instance, arc, (), self.decls_path))

    def reachable(self, chair):
        """The ladder's own reachability test: a live room occupant, or a relay seat declared on this arc (the ladder's
        ask crosses to a relay seat through Room._relay_out)."""
        return self._reachable(chair)

    def room_reachable(self, chair):
        """A live ROOM occupant only: the occupancy half of `reachable`, a second named test (occ room:11330). For a
        reader that sends with db.record alone, which rings a room chair's doorbell and never crosses to a relay seat
        (the silence alarm; Fable room:11301)."""
        occ = self.room.occupancy
        return occ is not None and occ.live(chair)

    def _reachable(self, chair, arc=None):
        return self.room_reachable(chair) or self._relay_seat(chair, arc or self.room._arc(chair))

    def _val_key(self, chair, generation, context, payload, tool, tool_input, verdict, seam):
        """oc#176: what an identical retry of a test-run ask is matched on, or None when none applies: the chair's
        generation and session, the cwd, the exact call (a seam run's SEAM_RUN_ID included), and the fingerprint of the tree
        it runs in (HEAD plus each changed path's size and mtime; a seam run's is its worktree), so a grant that landed
        after the files moved is never joined."""
        if (verdict.get("class") != "test run"
                or role_table.selector_address(verdict.get("to")) != "@" + role_table.with_behavior("validates")[0]):
            return None
        session = (context or {}).get("session_id")
        if generation is None:          # REV room:195474: only a verified generation joins; a caller-supplied session cannot stand in
            return None
        cwd = payload.get("cwd")
        call = exact(tool, tool_input)
        if not seam and "_scratch" in call:        # the cwd repo's status cannot see a gitignored worktree (Fable F2)
            return None
        tree = os.path.join(str(config.SOURCE_ROOT), "_scratch", "wt", seam["wt"]) if seam else cwd
        fingerprint = tree_fingerprint(tree) if isinstance(tree, str) and tree else None
        if fingerprint is None or not isinstance(cwd, str):
            return None
        return (chair, generation, session if isinstance(session, str) else None, resolve.real(cwd), call, fingerprint)

    def _join_key(self, chair, generation, context, payload, tool, tool_input, verdict, seam, changes=None):
        """What an identical retry is matched on: a config-surface call keys on the chair, its resolved cwd and the whole call
        (`call_text`), with no generation or session, so a successor of the same chair redeems a late answer. Only a verified
        caller (a known generation) creates or redeems one. Policy has already escalated THIS call, so a call that now denies
        never gets here. Any other class is `_val_key`'s."""
        if verdict.get("class") != "config surface":
            return self._val_key(chair, generation, context, payload, tool, tool_input, verdict, seam)
        cwd = payload.get("cwd")
        if generation is None or not isinstance(cwd, str):
            return None
        return ("config", chair, resolve.real(cwd), call_text(tool, tool_input, changes))

    def _escalate(self, chair, tool, tool_input, verdict, hold_key=None, pending=None, changes=None):
        if pending and self.overrules.held_issued(pending):
            return "Jake overrule", "allow", "The owner issued permission for the original held call", None
        target = self._target(chair, verdict)
        if target is MIGRATING:
            return "L2", "deny", "ROOM: OC migrating; retry", None
        if target is OC_SELF:                     # a rule that names jake as its target still reaches him
            return "L2", "deny", OC_SELF_DENY, None
        if target is VAL_ABSENT:
            return "L2 (@VAL)", "deny", VAL_ABSENT_DENY, None
        if target is NO_DECIDER:
            return "L2", "deny", NO_DECIDER_DENY, None
        rung = {"oc": "L2", "@" + role_table.with_behavior("receives_escalations")[0]: "L2",
                "@" + role_table.with_behavior("validates")[0]: "L2 (@VAL)", "jake": "L3"}.get(target, f"L2 ({target})")
        shown = target if target.startswith("@") else f"@{target}"
        config_ask = verdict.get("class") == "config surface"
        # P37-6A R11d: a Codex patch is approved whole, so the ask shows every change (path, kind, move target, diff), not the one
        # path the judge was handed.
        call = call_text(tool, tool_input, changes)
        item =f"D1: allow {mask_userinfo(call)}? {verdict['why']}"      # display only: the hold key and hash are raw
        size = len(("- " + item).encode("utf-8"))
        where = "the call is in the body"
        if size > BODY_CAP:
            # oc#53 (oc room:14561) and occ Q3: OC approves only what it can read whole. P54-17 (owner 1512856): an ask that would
            # not fit names a file holding all of it; when that file cannot be written and read back, the call is denied.
            try:
                path = overcap.save(chair, tool, verdict["why"], size, tool_input, changes)
            except OSError as e:
                return rung, "deny", self._over_cap_deny(chair, tool, shown, size, pending, e), None
            item = overcap.item(tool, mask_userinfo(call), size, path, verdict["why"])
            where = "the whole call is in the file the body names"
        with self._lock:
            held = self._val_asks.get(hold_key) if hold_key else None
        if held and (not self.room.store.known(held["ask"]) or self._stranded(held, target, chair)
                     or (held.get("ttl") and self.clock() - held["at"] > held["ttl"])):
            held = None
        if held:                # oc#176: an identical retry joins its own ask, so a grant that landed late is not lost
            ask_id = held["ask"]
        else:
            try:
                out = self.room._ask(chair, {"to": target, "items": [item]}, ask_type=APPROVAL, config_grant=config_ask,
                                     subject=f"approval ask: {chair} wants {tool} ({where}, secrets redacted)")
            except ToolError as e:
                return rung, "deny", f"ROOM: this needs {shown} and the ask could not be sent: {e}", None
            ask_id = out["id"]
            if hold_key:
                with self._lock:
                    self._val_asks.pop(hold_key, None)           # re-inserted last, so size pruning drops the oldest ask
                    self._val_asks[hold_key] = {"ask": ask_id, "at": self.clock(), "ttl": CFG_JOIN_TTL_S if config_ask else None}
                    while len(self._val_asks) > VAL_ASKS_MAX:
                        del self._val_asks[next(iter(self._val_asks))]
        hold = self.rules.hold_s()
        deadline = self.clock() + hold
        slowreq.stage("hold", hold)
        while True:
            if pending and self.overrules.held_issued(pending):
                return "Jake overrule", "allow", "The owner issued permission for the original held call", ask_id
            found = self._answer(ask_id, target, chair)
            if found:
                if hold_key and not self._claim(hold_key, ask_id):
                    # Fable F2 (REV room:195474): the answer was taken by an identical call holding the same ask
                    return rung, "deny", (f"ROOM: ask {ask_id} was answered, but an identical call already in flight used "
                                          f"that answer; retry once if you still need it"), ask_id
                word, text, who = found
                why = f" {text}" if text else ""
                if word is None:
                    return rung, "deny", (f"ROOM: {who} answered ask {ask_id} with no disposition given; "
                                          f"ask again with mcp__room__ask"), ask_id
                if word in ALLOW_WORDS:
                    return rung, "allow", f"ROOM: {who} approved ask {ask_id}.{why}", ask_id
                if word in DENY_WORDS:
                    return rung, "deny", f"ROOM: {who} denied ask {ask_id}.{why}", ask_id
                return rung, "deny", (f"ROOM: {who} answered ask {ask_id} with '{word}', which is neither "
                                      f"approve nor deny; ask again with mcp__room__ask"), ask_id
            if self.clock() >= deadline:
                return "L4", "deny", (f"ROOM: escalated as ask {ask_id} to {shown}, no answer in {hold}s. "
                                      f"It stays open; when it is answered you will be told, then retry."), ask_id
            self.sleep(self.poll_s)

    def _over_cap_deny(self, chair, tool, shown, size, pending, error):
        """The deny for an over-cap call that could not be saved (P54-17): no ask exists, never a cut one, so the call goes by a
        script that OC releases by a §2.14 note only after REV inspects it whole (P23-13: no split route). -> the reason."""
        route = ("too long to approve: put it in a script under _scratch and ask @OC for a §2.14 release citing this deny; "
                 "OC releases it only by a note after REV inspects the whole script, and you do not run it until OC "
                 "instructs you")
        named = f" (approval {pending})" if pending else ""
        if pending:       # P23-13: no ask exists, so OC is told here and can flag the call for the owner's one-call overrule
            arc, sha = self.room._arc(chair), self.overrules.call_sha(pending)
            db.record(self.room.log, self.room.store, frm="room", to=roomconfig.current().oversight_to(arc), kind="say",
                      arc=arc, refs=[pending], meta={"event": "approval_over_cap", "chair": chair, "approval": pending},
                      body=f"{chair}: a {tool} call ({size} bytes) was denied as over the {BODY_CAP}-byte ask cap, so no ask "
                           f"exists. Approval {pending}, call hash {sha[:12]}. The complete call is recorded privately. To put an "
                           f"eligible live deny on the owner's Desk Open list, flag it with note jake_needed=[{pending}].")
        return (f"ROOM: this is too long to show {shown} whole ({size} bytes, over the {BODY_CAP}-byte ask cap){named}; "
                f"saving it whole failed ({error}); {route}")

    def _stranded(self, held, target, asker):
        """True for a held ask that has an answer yet no decision (a `deferred`, a withdrawal): the room refuses a second
        answer, so an identical retry joining it would wait out the hold on nothing (Fable F1)."""
        answered = bool(self.room.log.answers_of(held["ask"]))
        return answered and self._answer(held["ask"], target, asker) is None

    def _claim(self, key, ask_id):
        """True for the ONE poller that takes the answer to `ask_id`: the entry goes with it, and only while it still
        holds that ask, so a late poller can neither reuse an answer nor evict a newer ask's entry (Fable F2, F4)."""
        with self._lock:
            held = self._val_asks.get(key)
            if held is None or held["ask"] != ask_id:
                return False
            del self._val_asks[key]
            return True

    def _answer(self, ask_id, target, asker):
        """(word | None, text, who) for the first DECISIVE answer to this ask, or None while there is none.

        Only the target or jake may answer, and never the asker: the ladder exists so the one asking is
        not the one deciding. A `deferred` is skipped, so a later decisive answer (the owner's Desk after
        oc's deferral) still closes it. An administrative close (oc#55) is never a ruling here, whatever its word: the
        room refuses one on an approval ask, and this ignores one that got into the log anyway (cxc2 room:21881)."""
        # A role is answered by whoever holds it now, never by the asker: the say route's own rule (Fable F1 on oc#64).
        ask = self.room.store.get(ask_id)
        arc = (ask or {}).get("arc") or self.room._arc(asker)
        cfg = roomconfig.current()
        target = role_table.selector_address(target)
        stand_in = role_table.with_behavior("stands_in_for_escalations")[0]
        if target.startswith("@"):
            scope = arc if target == "@" + stand_in else role_table.role_scope(target[1:], arc)
            holders = set(cfg.holders(target[1:], scope))
        else:
            holders = {target}
        if target == "@" + role_table.with_behavior("receives_escalations")[0] and ask and desk_may_answer_oc(ask, self.desk_lease):
            holders |= set(cfg.holders(stand_in, arc))   # an @OC ask still open when the lease began (43560)
        allowed = (holders | {"jake"}) - {asker}
        # P37-17: the indexed answers to THIS ask (committed before the Store publishes them), not a copy and scan of every hot
        # event: the hold polls this every 0.5 s, and the scan was a quarter of the daemon's CPU (py-spy, room:877851).
        for ev in self.room.log.answers_of(ask_id):
            who = (ev.get("from") or "").lower()
            if (ev.get("meta") or {}).get("administrative"):
                continue
            if (ev.get("source") or {}).get("type") == "relay_file" or (ev.get("meta") or {}).get("source_file"):
                continue                  # a filename is not an identity: a raw relay file, or the answer the Desk
                                          # import made from one, never decides a tool call
            word = ((ev.get("meta") or {}).get("disposition") or "").lower() or None
            # Anyone may withdraw any open ask (oc _934), and desk.answered counts it, so the hold must end on it too
            # (P37-6 R23a): a withdrawal from outside `allowed` is a deny word, never an allow.
            if who not in allowed and word != "withdrawn":
                continue
            if word not in WAIT_WORDS:
                return word, (ev.get("body") or "").strip(), who
        return None

    # ---- the instrument: did an allowed call RUN? ---------------------------------------
    def _remember(self, tool_use_id, chair, tool, rung, decision):
        """The decision row, or None when the call carried no id."""
        if not isinstance(tool_use_id, str) or not tool_use_id:
            return None
        with self._lock:
            row = {"chair": chair, "tool": tool, "rung": rung, "decision": decision,
                   "at": self.clock(), "ran": False, "event_id": None}
            self._seen[tool_use_id] = row
            while len(self._seen) > REMEMBER:
                self._seen.popitem(last=False)
            return row

    def saw_post(self, chair, tool_use_id, tool_name=None):
        """A PostToolUse fired: that call RAN. Cheap (one dict lookup, no I/O), safe on every tool call,
        and never raises."""
        if not isinstance(tool_use_id, str):
            return
        try:
            self._seam_report(chair, tool_use_id)
        except Exception as e:                      # noqa: BLE001: the instrument below must still run
            self.room.store.set_error("approvals", f"seam_report: {type(e).__name__}: {e}")
        with self._lock:
            row = self._seen.get(tool_use_id)
            if row is None or row["chair"] != chair:
                self._orphan_posts += 1
                return
            first, row["ran"] = not row["ran"], True
        # Walk observation 4's second half: the tool an ESCALATION allowed actually ran. An L1 allow is
        # every Read and stays a counter; anything that reached a rung says so once, beside its approval.
        if first and row["rung"] != "L1":
            db.record(self.room.log, self.room.store, frm="room", to=[chair], kind="system", arc=self.room._arc(chair),
                      body=f"{row['tool']} ran after {row['decision']} at {row['rung']}",
                      refs=[row["event_id"]] if row["event_id"] else [],
                      meta={"event": "ran", "chair": chair, "tool": row["tool"], "rung": row["rung"],
                            "decision": row["decision"], "tool_use_id": tool_use_id})

    def outstanding(self, chair):
        """Approvals this chair has in flight: escalations still held, and allows whose tool has not yet reported
        running (inside UNRAN_AFTER_S: past that the instrument counts it as not run, and it no longer blocks)."""
        now = self.clock()
        with self._lock:
            unran = sum(1 for r in self._seen.values() if r["chair"] == chair and r["decision"] == "allow"
                        and not r["ran"] and now - r["at"] < UNRAN_AFTER_S)
            return self._holding[chair] + unran

    def report(self):
        now = self.clock()
        with self._lock:
            rows = list(self._seen.items())
            orphans = self._orphan_posts
        allowed = [(i, r) for i, r in rows if r["decision"] == "allow"]
        unran = [i for i, r in allowed if not r["ran"] and now - r["at"] >= UNRAN_AFTER_S]
        denied_ran = [i for i, r in rows if r["decision"] == "deny" and r["ran"]]
        return {"decisions": len(rows), "allowed": len(allowed), "allowed_ran": sum(r["ran"] for _, r in allowed),
                "allowed_not_run": unran[-20:], "denied_but_ran": denied_ran[-20:], "posts_without_decision": orphans}
