"""P46-5 (b) (Phase 46, G119): the Create Room flow's remote step. The GitHub repo exists, private, empty and stamped for this create.
Built to the spine contract rev 3 §2 ("remote") as a create_flow.Step over room/gh_remote.py, under revw 984780/984811 and
Stew 984880. No gh is run by this module's tests.

    prepare   G2 (the effective login), G2b (the owner's type, when the owner is not the login), G3 (the repo); the confirmation checks.
    apply     G2 again, then G4 `gh repo create` (or nothing, for an adopted existing repo).
    readback  G3 again.
    verdict   stamped, empty and private: done. gh's own readback is the whole verdict.

Authorization is the Create form's own click, bound server-side to this create: the form carries `gh_confirm: {"login": <the account the form
showed>}`; the step compares it with the login G2 observes now and again just before G4, and a plain Resume is never proof. A personal owner that is
not the active login fails by name (`owner_not_login`); an organization owner proceeds only on that exact login confirmation; a gh account is never
switched. Visibility is private only. A repo that exists is never adopted on a bare match: this create's stamp (`TSaR create <create_id>` as its
description) and emptiness make it ours; an unstamped empty repo is used only on an explicit adopt Resume; a repo with history never is.

An error is read back before any retry: a failed apply leaves the intent, and the runner reads back first. A create that timed out is recorded
`unknown` and judged by the readback.

The one broker read here is the enrolled-account list for the form's chosen account (`account_problem`, in-process, before G4, so no repo is made
for an account the broker no longer pairs with the owner); a form with no account reads nothing and claims nothing. Broker readiness is NOT read
here (P46-19, orch 1020115/1020342): the broker binds a room to its repo only when the owner taps the push approval, so a new room has no binding while
this step runs and the broker's remote head read refuses an unbound room by name. Readiness (credential, binding, head) is the push step's, where
its own submit raises J1 and J3 in the order the broker needs them."""
from . import create_flow, gh_remote, resolve
from .push_step import account_problem, destination, step_call


class RemoteStep(create_flow.Step):
    name = "remote"

    def __init__(self, gh=None, call=step_call):
        self._gh, self.call = gh, call

    @property
    def gh(self):
        if self._gh is None:                      # a neutral folder, never a repo, so gh reads no checkout's remotes or config
            self._gh = gh_remote.product_gh(str(create_flow.creates_dir().parent), str(resolve.gh_config_dir()))
        return self._gh

    @staticmethod
    def _refusal(exc):
        """A GhError as the runner's named refusal."""
        return create_flow.StepError(409, f"{exc.name}: {exc.detail}"[:200])

    def _confirmed(self, ctx, login):
        confirm = ctx.form.get("gh_confirm")
        seen = str(confirm.get("login", ""))[:39] if isinstance(confirm, dict) else ""
        if seen.lower() != login.lower():
            return create_flow.failed(f"confirm_missing: the Create form must confirm the effective GitHub account {login}"
                                      + (f" (it confirmed {seen!r})" if seen else ""))
        return None

    def _echo(self, intent, action, empty=True):
        return {"gh": "found", "account": intent["login"], "credential": gh_remote.credential_source(), "repo": f"{intent['owner']}/{intent['repo']}",
                "action": action, "visibility": "private", "empty": empty, "org": intent["org"]}

    @staticmethod
    def _established(ctx):
        """True when the git step's record shows this folder's origin AND its local history both existed before this create: its echo reads origin
        `kept` (not `set` by this create) and root commit `kept-existing` (not one this create made or stamped). A fresh scaffold that set its own
        origin, or made its own root commit, is never established."""
        git = ctx.prior("git") or {}
        echo = git.get("echo") or {}
        return git.get("state") in ("done", "kept") and (echo.get("origin") or {}).get("action") == "kept" \
            and (echo.get("root_commit") or {}).get("action") == "kept-existing"

    def prepare(self, ctx):
        if "owner" not in ctx.form and "repo" not in ctx.form:      # a create that names no GitHub repository (the Steward's older form): the form did not ask
            return create_flow.skipped("the form named no GitHub repository")
        if not ctx.room_id:
            raise create_flow.StepError(409, "the remote step needs the registry step done first")
        owner, repo = destination(ctx.form)
        problem = account_problem(self.call, ctx.form, owner)            # the dropdown's chosen account must still be the broker's for this owner
        if problem:
            return create_flow.failed(problem)
        try:
            login = self.gh.login()
            confirmed = self._confirmed(ctx, login)
            if confirmed:
                return confirmed
            kind = "User" if owner == login.lower() else self.gh.owner_type(owner)
            if kind == "User" and owner != login.lower():
                return create_flow.failed(f"owner_not_login: the active GitHub account is {login}, the form's owner is {owner}; no account is switched")
            found = self.gh.view(owner, repo)
        except gh_remote.GhError as exc:
            return create_flow.waiting(f"{exc.name}: {exc.detail}") if exc.name == "gh_timeout" else create_flow.failed(f"{exc.name}: {exc.detail}")
        intent = {"owner": owner, "repo": repo, "login": login, "org": owner != login.lower(), "description": gh_remote.stamp(ctx.create_id), "action": "create"}
        if found is None:
            return intent
        if not found["empty"] and found["private"] and self._established(ctx):       # established: nothing is created, adopted or pushed by this create
            return create_flow.kept("an existing private repository with history, the one this folder's own origin already names", self._echo(intent, "established", empty=False))
        if not found["empty"]:
            return create_flow.failed(f"repo_exists_with_history: {owner}/{repo} exists and is not empty; it is not adopted")
        if not found["private"]:
            return create_flow.failed(f"repo_not_private: {owner}/{repo} exists and is public; v1 creates and adopts private repos only")
        if found["description"] == intent["description"]:
            return create_flow.kept("already created by this create", self._echo(intent, "kept"))
        if not ctx.adopt:
            return create_flow.failed(f"repo_exists_unstamped: {owner}/{repo} exists, empty and private, and is not this create's; "
                                      "Resume with adopt to use it as it is")
        return {**intent, "action": "adopt"}

    def apply(self, ctx, intent):
        problem = account_problem(self.call, ctx.form, intent["owner"])
        if problem:
            raise create_flow.StepError(409, problem)               # before G4: nothing is created on an account the broker no longer pairs with this owner
        try:
            login = self.gh.login()
            if login.lower() != intent["login"].lower():
                raise create_flow.StepError(409, f"the effective GitHub account changed from {intent['login']} to {login}; nothing was created")
            if intent["action"] == "adopt":
                return {"created": False}
            try:
                self.gh.create(intent["owner"], intent["repo"], ctx.create_id)
            except gh_remote.GhError as exc:
                if exc.name != "gh_timeout":
                    raise
                return {"created": "unknown"}          # it may have been made: the readback decides, never a blind retry
            return {"created": True}
        except gh_remote.GhError as exc:
            raise self._refusal(exc) from None

    def readback(self, ctx, intent):
        try:
            return {"repo": self.gh.view(intent["owner"], intent["repo"]), "error": None}
        except gh_remote.GhError as exc:
            return {"repo": None, "error": f"{exc.name}: {exc.detail}"}

    def provenance(self, ctx, intent, observed):
        if observed["error"]:             # an unreadable G3 is not "no trace": nothing is created until the repo can be read (Resume reads again)
            raise create_flow.StepError(409, f"the repository could not be read back ({observed['error']}); nothing was created"[:200])
        repo = observed["repo"]
        if repo is None:
            return "none"
        stamped = repo["description"] == intent["description"] or intent["action"] == "adopt"
        return "ours" if stamped and repo["empty"] and repo["private"] else "foreign"

    def adopted(self, ctx, intent, observed):
        return {"created": False}

    def verdict(self, ctx, intent, applied, observed):
        if observed["error"]:
            return create_flow.waiting(f"the repository could not be read back: {observed['error']}")
        repo = observed["repo"]
        if repo is None:
            if applied.get("created") == "unknown":     # the create timed out and G3 confirms nothing is there: a person's Resume reads back, then creates again
                return create_flow.Result("failed", "the create timed out and the repository is not visible; Resume to try again", None, None, True)
            if applied.get("created") is True:
                return create_flow.waiting("the new repository is not visible yet")
            return create_flow.failed(f"the repository {intent['owner']}/{intent['repo']} does not exist")
        if not repo["empty"]:
            return create_flow.failed(f"repo_exists_with_history: {intent['owner']}/{intent['repo']} is not empty")
        if not repo["private"]:
            return create_flow.failed(f"repo_not_private: {intent['owner']}/{intent['repo']} is public")
        unstamped = intent["action"] == "create" and repo["description"] != intent["description"]
        adopting = unstamped and ctx.adopt and applied.get("created") is False      # an explicit adopt Resume that reached this step first (Flow clears adopt after it)
        if unstamped and not adopting:
            return create_flow.failed(f"repo_exists_unstamped: {intent['owner']}/{intent['repo']} exists and is not this create's")
        if intent["action"] == "adopt" or adopting:
            return create_flow.kept("adopted by an explicit Resume: an existing empty private repo", self._echo(intent, "adopted"))
        return create_flow.done(self._echo(intent, "created"))
