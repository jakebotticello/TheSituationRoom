"""P46-5 (c) (Phase 46, G119): the Create Room flow's push step. The first push of the new room's local main to its GitHub repo.
Built to the spine contract rev 3 (_scratch/engi3/P46-0_step_interface.md §2, "push") as a create_flow.Step.

The step orders the push through the Steward link (steward_link.call), so it is the NEW room's own push client and broker credential that
submit, judged by the broker's grant, bound repo and workspace guards exactly as for a chair's push; this step names owner, repo, commit
and `expect`, and nothing else. It holds no credential and reads no key.

    prepare   local main's tip, the intent {owner, repo, tip}; `kept` when the remote head already is the tip.
    apply     read the remote head, then submit once: head absent -> expect {absent: true} (the broker creates the branch); head an
              ancestor of the tip -> expect {head: <that oid>}; head the tip -> nothing to send; any other head -> refused, no force.
    readback  the remote head again, a read.
    verdict   head == tip: done/kept; a submitted push the broker has not finished, or a head that cannot be read: waiting; a head that is
              neither the tip nor the one the push was made against: failed.

Provenance needs no stamp: a remote head equal to the tip of THIS repo's main can only be this create's push (the tip is a commit the git
step made), so "ours" is that equality and nothing else; a differing head is never adopted or overwritten (apply refuses it by name).

The broker answers a first submit that has no grant with a refusal ("approval pending; resubmit after the tap", the owner's J3): apply records it
as the applied outcome "approval pending" (nothing failed), the step reads `waiting`, "approval pending: tap, then Resume", and a Resume
resubmits under a NEW steward receipt id derived from the create, the tip and the step's attempt number (the steward receipt is once-only,
so a reused id would replay the refusal). The verdict's `again=True` is what lets the runner apply once more, for that outcome and no
other but its sibling below, and its named prompt keeps the watch from resubmitting before the tap.

This step owns the broker's readiness (P46-19, orch 1020115; the remote step reads only gh). The broker's order is: the owner's credential (refused
before any ask: "owner has no enrolled credential", recorded as the applied outcome and read as the owner's J1 wait, again=True, so Resume resubmits once
the key is enrolled), then the ask and the owner's tap (J3), then the binding of the room to its repo. Until the tap the broker's head read refuses
the room by name ("room is not bound to a repo yet; no push has been approved"); that exact refusal reads as `absent` (the remote step proved the repo empty through gh, and
`expect: absent` is still the broker's lease), so the first submit can raise the ask. Any other refusal keeps its own text and fails; a 409 head read
or a 200 failed read that says the credential is missing waits on J1 too. That J1 wait is for a form with no account (or a race between the two
enrollment reads): a form that chose an account fails `account_changed` ("pick the account again") first, in prepare and apply, and a Resume with
the SAME enrolled label recovers once the key is enrolled.
A push whose answer was lost (a timeout after the request began to leave) is recorded `ambiguous` and never resubmitted: the step waits and reads the
remote head. Two readbacks end it failed instead of waiting, and only the owner's Resume (which clears `applied`) re-reads and submits again under the lease:
an `ambiguous` or `submitted` push read back as the exact unbound refusal (an unbound room has no grant, so nothing is in flight), and an `already`
outcome whose head is no longer readable as the tip. An extra submission after a crash is harmless because the lease (`expect`) refuses it once the first one landed."""
import hashlib
import re
import secrets
import subprocess

from pushbroker import policy

from . import create_flow, steward, steward_link

TIMEOUT_S = 60
OID = re.compile(r"[0-9a-f]{40}\Z")
MAIN = "refs/heads/main"
PROMPT = "J3: tap the push approval"     # the named owner prompt a waiting step carries (spine contract §3)
J1 = "J1: enroll the GitHub owner's key"       # the other one: the owner has no credential the broker can use
APPROVAL = "approval pending"          # the broker's own refusal text for a push with no grant (pushbroker/grants.py admit), and the applied outcome that records it
UNBOUND = "room is not bound to a repo yet; no push has been approved"       # the broker's exact refusal of a head read for a room whose first push was never tapped (grants.read_account)
UNBOUND_READ = f"the room answered 409: {UNBOUND}"      # remote_head's reason for exactly that refusal; only an equal reason reads as absent (revw 1020961)
NO_CREDENTIAL = "owner has no enrolled credential"      # the broker's refusal when no single account is enrolled for the owner (grants._account); also the applied outcome


def destination(form):
    """(owner, repo) lowercased as the broker has them, or the step's named refusal. Shared with the remote step."""
    try:
        return policy.destination(form.get("owner"), form.get("repo"))
    except policy.Refused as exc:
        raise create_flow.StepError(400, f"owner and repo must name a GitHub repository ({exc})") from None


_CLIENT_OF = [None]      # bound once by the Create host: () -> the composed, running Steward runtime's push client, or None


def bind_accounts(client_of):
    """The Create host's one binding for the account read (orch 996969, revw 996926): `client_of()` returns THIS process's Steward runtime push
    client while that runtime is up, else None. Nothing else is ever read: no other room's client, and no standalone fallback."""
    _CLIENT_OF[0] = client_of


def read_accounts():
    """The broker's enrolled [{label, owner}] through the bound Steward push client. Anything that stops it (nothing bound, a standalone
    switchboard, a runtime that is not up, a refused or unreachable broker) is a StewardLinkError named "account list unavailable"; never an empty list."""
    client = _CLIENT_OF[0]() if _CLIENT_OF[0] else None
    if client is None:
        raise steward_link.StewardLinkError("unavailable", "account list unavailable: this process has no running Steward runtime to read the broker with")
    try:
        return client.accounts({"chair": "steward", "generation": 0, "session": secrets.token_hex(16)})
    except policy.Refused as exc:
        raise steward_link.StewardLinkError("unavailable", f"account list unavailable: {exc}"[:150]) from None


def step_call(room_id, endpoint, body=None, receipt_id=None, **kw):
    """The Create steps' default call: the `accounts` read runs in-process (read_accounts), every other endpoint goes over the Steward link."""
    if endpoint == "accounts":
        return 200, {"accounts": read_accounts()}, ""
    return steward_link.call(room_id, endpoint, body, receipt_id, **kw)


def account_problem(call, form, owner):
    """None when the broker lists the form's chosen account for the owner right now; else the named refusal text. The form's `account` is the
    broker's opaque label picked in the Create form's dropdown (which also set the owner). The check reads the broker's enrollment again each time
    it is asked (in-process through the Create host's own Steward push client, read_accounts): a label that is gone or now belongs to another owner is
    `account_changed`, an unreadable list is `account_unreadable` (fail closed, never a guess). A form with no `account` is an older caller:
    nothing is checked and nothing is claimed."""
    account = form.get("account")
    if account is None:
        return None
    if not isinstance(account, str):
        return "account_changed: the form's account must be a label from the account list"
    try:
        status, body, _ = call(steward.ROOM_ID, "accounts", {})
    except steward_link.StewardLinkError as exc:
        return f"account_unreadable: the broker's account list could not be read ({exc.kind}: {str(exc)[:100]})"
    rows = body.get("accounts") if status == 200 and isinstance(body, dict) else None
    if not isinstance(rows, list):
        return f"account_unreadable: the broker's account list could not be read (the room answered {status})"
    if not any(isinstance(row, dict) and row.get("label") == account and str(row.get("owner", "")).lower() == owner for row in rows):      # owner is lowercased here; the broker keeps the enrolled case
        return f"account_changed: account {account} is not enrolled for {owner} now; pick the account again"
    return None


def _said(answer):
    """The room's own sentence from a refusal: server._error answers {"error": <kind>, "detail": <text>}, so the text is in `detail`
    and `error` is only the kind (guest_step reads it the same way)."""
    return str(answer.get("detail") or answer.get("error") or "") if isinstance(answer, dict) else ""


def remote_head(call, room_id, owner, repo):
    """The remote head of main through the room's own broker read: {status: head|absent|refused|failed|unknown, oid, reason}. A read: no
    receipt, nothing changes, and a failure is a named status, never a guess. Shared by the push step and the flow's Verify."""
    try:
        status, body, _ = call(room_id, "remote", {"owner": owner, "repo": repo})
    except steward_link.StewardLinkError as exc:
        return {"status": "unknown", "oid": None, "reason": f"{exc.kind}: {exc}"[:150]}
    if status != 200 or not isinstance(body, dict):
        said = _said(body)
        why = f"the room answered {status}" + (f": {said[:100]}" if said else "")      # name the cause the room gave
        # steward_push.remote: 409 is a policy refusal (bound elsewhere, invalid destination) and 400 a bad request, and 503 (no push client) can clear by waiting.
        # This raw read, which Verify shares, reports every 409 as `refused`; only PushStep reads two of them as recoverable (unbound at the tap, no credential at enrollment).
        return {"status": "refused" if status in (400, 409) else "unknown", "oid": None, "reason": why}
    found, oid = body.get("status"), body.get("oid")
    if found == "head" and isinstance(oid, str) and OID.fullmatch(oid):
        return {"status": "head", "oid": oid, "reason": None}
    if found == "absent":
        return {"status": "absent", "oid": None, "reason": None}
    return {"status": "failed" if found == "failed" else "unknown", "oid": None, "reason": str(body.get("reason") or "no usable answer")[:150]}


class PushStep(create_flow.Step):
    name = "push"

    def __init__(self, call=step_call, run=subprocess.run):
        self.call, self.run = call, run

    def _git(self, ctx, *args):
        try:
            return self.run(["git", "-C", ctx.form["project_dir"], *args], capture_output=True, text=True, timeout=TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as exc:
            raise create_flow.StepError(409, f"git {args[0]}: {type(exc).__name__}") from None

    def _tip(self, ctx):
        result = self._git(ctx, "rev-parse", "--verify", "-q", f"{MAIN}^{{commit}}")
        tip = (result.stdout or "").strip()
        if result.returncode or not OID.fullmatch(tip):
            raise create_flow.StepError(409, "local main has no commit to push")
        return tip

    def _head(self, ctx, owner, repo):
        return remote_head(self.call, ctx.room_id, owner, repo)

    def _read(self, ctx, owner, repo):
        """The remote head as the step uses it. The broker binds a room to its repo only at the owner's first tap, and its head read refuses an unbound
        room by name, so that exact refusal reads as `absent`: the remote step proved the repo empty through gh, and the submit's `expect: absent`
        lease still refuses a branch that exists. Every other refusal, a lookalike that merely contains the phrase included, keeps its own text."""
        seen = self._head(ctx, owner, repo)
        if seen["status"] == "refused" and seen["reason"] == UNBOUND_READ:
            return {"status": "absent", "oid": None, "reason": None, "unbound": True}      # the marker is how the verdict tells "unbound" from a genuinely absent branch
        return seen

    @staticmethod
    def _j1(echo=None, again=False):
        return create_flow.Result("waiting", "the owner has no enrolled credential: enroll the key, then Resume", echo, J1, again)

    def prepare(self, ctx):
        if "owner" not in ctx.form and "repo" not in ctx.form:      # a create that names no GitHub repository: the form did not ask
            return create_flow.skipped("the form named no GitHub repository")
        if ((ctx.prior("remote") or {}).get("echo") or {}).get("action") == "established":
            return create_flow.skipped("the repository already has history and this create made no commit; whether main matches is left to the room's first push, not claimed here")
        if not ctx.room_id:
            raise create_flow.StepError(409, "the push step needs the registry step done first")
        owner, repo = destination(ctx.form)
        problem = account_problem(self.call, ctx.form, owner)
        if problem:
            return create_flow.failed(problem)
        tip = self._tip(ctx)
        seen = self._read(ctx, owner, repo)
        if seen["status"] == "head" and seen["oid"] == tip:
            return create_flow.kept("already pushed", {"remote": "head", "tip": tip})
        if seen["status"] == "refused":
            return self._j1() if NO_CREDENTIAL in seen["reason"] else create_flow.failed(f"the remote head read was refused: {seen['reason']}")
        if seen["status"] in ("failed", "unknown"):       # nothing is recorded to apply; a key that is not enrolled is the owner's J1
            return create_flow.Result("waiting", f"the remote head could not be read: {seen['reason']}", None, J1 if "credential not enrolled" in seen["reason"] else None)
        return {"owner": owner, "repo": repo, "tip": tip}

    def _expect(self, ctx, intent, seen):
        if seen["status"] == "absent":
            return {"absent": True}
        if seen["status"] != "head":
            raise create_flow.StepError(409, f"the remote head could not be read: {seen['reason']}")
        ancestor = self._git(ctx, "merge-base", "--is-ancestor", seen["oid"], intent["tip"]).returncode == 0
        if not ancestor:
            raise create_flow.StepError(409, f"remote main is {seen['oid'][:12]}, not an ancestor of the local tip {intent['tip'][:12]}; nothing was forced")
        return {"head": seen["oid"]}

    def apply(self, ctx, intent):
        problem = account_problem(self.call, ctx.form, intent["owner"])      # the enrollment can change between prepare and the tap: recheck before the submit
        if problem:
            raise create_flow.StepError(409, problem)
        seen = self._read(ctx, intent["owner"], intent["repo"])
        if seen["status"] == "head" and seen["oid"] == intent["tip"]:
            return {"outcome": "already", "against": seen["oid"]}
        attempt = (ctx.prior(self.name) or {}).get("attempt", 0)
        receipt = hashlib.sha256(f"{ctx.create_id}:push:{intent['tip']}:{attempt}".encode()).hexdigest()[:32]
        if seen["status"] == "refused" and NO_CREDENTIAL in seen["reason"]:      # the key went away after prepare (a form that chose an account fails account_changed above first): nothing is sent, J1 and a Resume
            return {"outcome": NO_CREDENTIAL, "against": None, "receipt_id": receipt}
        expect = self._expect(ctx, intent, seen)
        body = {"owner": intent["owner"], "repo": intent["repo"], "commit_oid": intent["tip"], "expect": expect}
        against = seen["oid"]
        try:
            status, answer, _ = self.call(ctx.room_id, "push", body, receipt)
        except steward_link.StewardLinkError as exc:
            if "nothing was sent" not in str(exc) and (exc.kind == "timeout" or "had begun to leave" in str(exc)):      # a request that may have left (steward_link's MaybeSent) is never "not sent"
                return {"outcome": "ambiguous", "against": against, "receipt_id": receipt}
            raise create_flow.StepError(409, f"the push was not sent: {exc.kind}: {exc}"[:200]) from None
        if status != 200 or not isinstance(answer, dict):
            detail = _said(answer) or f"the room answered {status}"
            if APPROVAL in detail:                    # The owner's J3: nothing failed, the tap is owed and Resume resubmits (reapply)
                return {"outcome": APPROVAL, "against": against, "receipt_id": receipt}
            if NO_CREDENTIAL in detail:               # The owner's J1: the broker refused before it queued any ask; enroll the key, then Resume resubmits
                return {"outcome": NO_CREDENTIAL, "against": against, "receipt_id": receipt}
            raise create_flow.StepError(409, f"the push was refused: {detail[:160]}")
        outcome = answer.get("outcome")
        if outcome not in ("submitted", "ambiguous"):
            raise create_flow.StepError(409, f"the room's push answer named no outcome ({str(outcome)[:40]!r})")
        return {"outcome": outcome, "against": against, "receipt_id": receipt, "status": answer.get("status"), "attempt_id": answer.get("attempt_id")}

    def readback(self, ctx, intent):
        return self._read(ctx, intent["owner"], intent["repo"])

    def provenance(self, ctx, intent, observed):
        return "ours" if observed["status"] == "head" and observed["oid"] == intent["tip"] else "none"

    def adopted(self, ctx, intent, observed):
        return {"outcome": "already", "against": intent["tip"]}

    def verdict(self, ctx, intent, applied, observed):
        echo = {"remote": observed["status"], "tip": intent["tip"], "outcome": applied.get("outcome"), "status": applied.get("status")}
        if observed["status"] == "head" and observed["oid"] == intent["tip"]:
            return create_flow.kept("already pushed", echo) if applied.get("outcome") == "already" else create_flow.done(echo)
        if applied.get("outcome") == NO_CREDENTIAL:        # nothing was sent: before any head read is judged, again=True lets the owner's one Resume submit once the key is enrolled
            return self._j1(echo, True)
        if observed["status"] == "refused":
            return self._j1(echo) if NO_CREDENTIAL in observed["reason"] else create_flow.failed(f"the remote head read was refused: {observed['reason']}", echo)
        if observed["status"] in ("failed", "unknown"):
            return create_flow.Result("waiting", f"the remote head could not be read: {observed['reason']}", None,
                                      J1 if "credential not enrolled" in observed["reason"] else None)
        if applied.get("outcome") == APPROVAL:
            # the one outcome the runner may apply again (again=True clears `applied`); the prompt keeps the watch from resubmitting on its own
            return create_flow.Result("waiting", "approval pending: tap, then Resume", echo, PROMPT, True)
        if observed.get("unbound") and applied.get("outcome") in ("ambiguous", "submitted"):
            # an unbound room has no grant, so nothing can be in flight: the earlier push did not land and waiting would never end. A failed step's
            # Resume clears `applied`, re-reads and submits again under the lease; nothing replays by itself (qc_a 1022279, f-r F2)
            return create_flow.failed("the room is still not bound to its repo, so the earlier push did not land; Resume to submit again", echo)
        if applied.get("outcome") == "already" and observed["status"] != "head":
            # the head was the tip when apply looked, and a usable read now says it is gone (f-r F5): never "submitted". Resume re-reads and pushes under the lease
            return create_flow.failed("the remote head was the local tip when this step looked and is not now; Resume to push again", echo)
        if observed["status"] == "head" and observed["oid"] != applied.get("against"):
            return create_flow.failed(f"remote main moved to {observed['oid'][:12]}, not the local tip {intent['tip'][:12]}", echo)
        attempt =f" (attempt {str(applied['attempt_id'])[:12]})" if applied.get("attempt_id") else ""      # only an id the room's answer carried; a timeout has none
        if applied.get("outcome") == "ambiguous":
            return create_flow.waiting(f"the push may have reached the broker{attempt}; its outcome is in the room's log and it is not resubmitted")
        return create_flow.waiting(f"the push is submitted{attempt} and the broker has not finished it; it is not resubmitted")
