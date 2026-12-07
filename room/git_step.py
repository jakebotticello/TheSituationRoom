"""P46-3 (Phase 46, G119): the Create Room flow's git step. The repo's local identity, `origin` and, when HEAD has none, the root commit.
Built to the spine contract rev 3 (_scratch/engi3/P46-0_step_interface.md §2, revw 983718): three phases, and only the runner writes the record.

    prepare(ctx)           pure reads -> an Intent dict, or a final result {"state", "reason", "echo"} (a dict with "state") when nothing is
                           left to do or the state is already wrong
    apply(ctx, intent)     the one side effect, each part idempotent -> Applied {"identity": [keys set], "origin": bool, "branch": str|None,
                           "root": sha|None}; a Failed it raises is the runner's "Failed: text"
    readback(ctx, intent)  pure reads -> Observed {"identity", "origin", "branch", "head", "roots", "stamped", "missing", "conflict", "echo"}:
                           `missing` names the intent parts not in place, `conflict` is set when a root commit is not this create's.
                           The runner compares `stamped == [applied root]` when it holds the sha.
GitStep (below) is the runner's view of them; there is no other production entry.

`ctx` carries `form` (exactly FIELDS; any other key is refused by name, Project Canon §0.4), `create_id` and, for a test, `run` (a
subprocess.run stand-in). Form: project_dir (the repo's own folder, absolute), git_name and git_email (the repo's local identity), owner and
repo (the GitHub destination), created (true when this create's scaffold ran `git init` here), paths (the scaffold's own files, relative to
project_dir; None only with created, since the folder was then empty and everything in it is the scaffold's).

Provenance is by stamp, never by a bare match: the root commit this step makes ends in a `Create-Id: <create_id>` trailer. A root commit
that carries it is this create's (a crash after the commit, before the record, is adopted). History whose root does not carry it is not:
identity and origin are still set, no commit is made, and the step is `kept`, "history exists, not made by this create". A root commit that
appears unstamped after the intent was written (a commit was planned) is a conflict, which readback reports and the runner fails. A repo that
already has history, however many roots, is never committed to: identity and origin are set and the step is `kept`. A crash adoption trusts the
mode (created or not) and paths the intent recorded before the crash.

Other rules: identity keys already set are kept and reported, never overwritten; a fresh repo's unborn HEAD is pointed at main (`git init`
may default to master) and any other branch is only reported, never renamed; origin is git@github.com:<owner>/<repo>.git, the form the
broker builds (orch 983250), an existing origin for the same owner/repo in any form is kept and one for another repo fails by name; a root
commit takes only the named paths (never `add -A` on a repo not created here) and refuses a pre-staged path that is not one of them.
It never contacts the remote and takes no credential in or out. Signing, hooks and the user's own git config apply as for any commit."""
import os
import pathlib
import re
import subprocess
import types

from pushbroker import policy

from . import create_flow

FIELDS = frozenset({"project_dir", "git_name", "git_email", "owner", "repo", "created", "paths"})
REQUIRED = frozenset({"project_dir", "git_name", "git_email", "owner", "repo"})
CREATE_ID = re.compile(r"[A-Za-z0-9_-]{8,64}\Z")     # a trailer value: one token, no space or newline
HOST = r"github[-.][A-Za-z0-9.-]+"                    # github.com, or an ssh alias of it (github-acme, github-deploy, github.com-x); any other host is not recognised
GITHUB_URL = re.compile(rf"(?:git@{HOST}[:/]+|ssh://git@{HOST}(?::\d+)?/+|https://(?:[^/@]+@)?github\.com[:/]+)([^/]+)/(.+?)(?:\.git)?/?\Z", re.IGNORECASE)
USERINFO = re.compile(r"(?<=://)[^/\s]*@")           # user[:password]@ in a URL's authority: a credential never goes into an echo or a reason
MAIN = "main"
SUBJECT = "Root commit: project scaffold"
TRAILER = "Create-Id"
TIMEOUT_S = 60


class Failed(Exception):
    pass


def _dest(owner, repo):
    """policy.destination (the broker's own rule, lowercased) plus one clause of ours: a name ending in .git would make a `x.git.git` origin."""
    try:
        pair = policy.destination(owner, repo)
    except policy.Refused:
        raise Failed("owner and repo must be GitHub names (letters, digits, . _ -)") from None
    if any(part.endswith(".git") for part in pair):
        raise Failed("owner and repo must not end in .git")
    return pair


def _scrub(text):
    """`text` with any URL userinfo removed (an origin may carry a token: https://user:token@github.com/...). Applied to every origin that is
    echoed or put in a reason, and to git's own stderr, never to the value compared against the repo."""
    return USERINFO.sub("", text) if isinstance(text, str) else text


def _line(value, what):
    if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise Failed(f"{what} must be one non-empty line of text")
    if value.strip().startswith("-"):                # `git config key -x` would read the value as an option
        raise Failed(f"{what} must not start with '-'")
    return value.strip()


def _check(ctx):
    form = ctx.form
    if not isinstance(ctx.create_id, str) or not CREATE_ID.fullmatch(ctx.create_id):
        raise Failed("create_id must be one token of letters, digits, _ or -")
    if not isinstance(form, dict):
        raise Failed("the git step takes an object")
    if set(form) - FIELDS:
        raise Failed(f"the git step does not handle {sorted(set(form) - FIELDS)}; it takes {sorted(FIELDS)}")
    if REQUIRED - set(form):
        raise Failed(f"the git step needs {sorted(REQUIRED - set(form))}")
    root = form["project_dir"]
    if not isinstance(root, str) or not os.path.isabs(root):
        raise Failed("project_dir must be an absolute path string")
    name, email = _line(form["git_name"], "git_name"), _line(form["git_email"], "git_email")
    if "@" not in email or any(c.isspace() for c in email):
        raise Failed("git_email must be an address with no spaces")
    created, paths = form.get("created", False), form.get("paths")
    if not isinstance(created, bool):
        raise Failed("created must be true or false")
    if paths is None and not created:
        paths = []
    if paths is not None:
        if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
            raise Failed("paths must be a list of relative paths")
        for p in paths:
            if os.path.isabs(p) or ".." in pathlib.PurePath(p).parts or ":" in p:
                raise Failed(f"path {p!r} is not inside the project folder")
    owner, repo = _dest(form["owner"], form["repo"])
    return root, {"user.name": name, "user.email": email}, owner, repo, created, paths


def _git(ctx, *args):
    run = getattr(ctx, "run", subprocess.run)
    try:
        return run(["git", "--literal-pathspecs", "-C", ctx.form["project_dir"], *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                   stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)      # utf-8 both ways: a non-ASCII identity reads back as written; no stdin: git never waits on a prompt
    except (OSError, subprocess.SubprocessError) as exc:
        raise Failed(f"git {args[0]}: {type(exc).__name__}: {exc}") from None


def _must(ctx, *args):
    result = _git(ctx, *args)
    if result.returncode:
        raise Failed(f"git {args[0]} exited {result.returncode}: {_scrub((result.stderr or '').strip())[:200]}")
    return (result.stdout or "").strip()


def _config(ctx, key):
    """A local config value, or None when unset (git config --get exits 1)."""
    found = _git(ctx, "config", "--local", "--get", key)
    if found.returncode not in (0, 1):
        raise Failed(f"git config exited {found.returncode}: {_scrub((found.stderr or '').strip())[:200]}")
    return (found.stdout or "").strip() if found.returncode == 0 else None


def origin_pair(url):
    """(owner, repo) lowercased from an origin url in any form GITHUB_URL knows, else None. Only the names are compared: the host is never used."""
    match = GITHUB_URL.fullmatch(url or "")
    return (match.group(1).lower(), match.group(2).lower()) if match else None


def _same_repo(url, owner, repo):
    return origin_pair(url) == (owner, repo)


def _read_config(root, key, run):
    """git's own answer for `key` in the repo at `root` (local, then global), or None when it is unset or cannot be read."""
    try:
        found = run(["git", "-C", root, "config", "--get", key], capture_output=True, text=True, encoding="utf-8", errors="replace",
                    stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    return (found.stdout or "").strip() or None if found.returncode == 0 else None


def fill_blanks(body, run=subprocess.run):
    """The Create form's blank git fields, from the repo that is already there: a blank owner or repo takes the origin's, a blank git_name or git_email
    the identity git itself resolves in that repo (local, then global). Pure reads, once, before the flow, so the stored form carries the values and
    every later step reads them as typed. Only a form that names a git setting at all (the step is opt-in), only a folder that holds `.git`, and only a
    key that is missing or blank: a given value always wins, and anything git cannot answer is left blank for the step's own named refusal."""
    root, keys = body.get("project_dir"), REQUIRED - {"project_dir"}
    if not (isinstance(root, str) and os.path.isabs(root) and os.path.exists(os.path.join(root, ".git")) and keys & set(body)):
        return body
    blank = [key for key in sorted(keys) if body.get(key) is None or (isinstance(body[key], str) and not body[key].strip())]
    pair = origin_pair(_read_config(root, "remote.origin.url", run)) if {"owner", "repo"} & set(blank) else None
    found = {"owner": pair[0] if pair else None, "repo": pair[1] if pair else None,
             "git_name": _read_config(root, "user.name", run) if "git_name" in blank else None,
             "git_email": _read_config(root, "user.email", run) if "git_email" in blank else None}
    return {**body, **{key: found[key] for key in blank if found[key]}}


def _facts(ctx, wanted):
    """The repo's real state now: every read the three phases share."""
    top = _git(ctx, "rev-parse", "--show-toplevel")
    if top.returncode:
        raise Failed(f"{ctx.form['project_dir']} is not a git repository")
    top = (top.stdout or "").strip()
    if os.path.normcase(os.path.realpath(top)) != os.path.normcase(os.path.realpath(ctx.form["project_dir"])):
        raise Failed(f"{ctx.form['project_dir']} sits inside the repository at {top}; nothing was written to it")      # a write there would change the parent's config
    head = _git(ctx, "rev-parse", "--verify", "-q", "HEAD").returncode == 0
    branch = _git(ctx, "symbolic-ref", "--short", "-q", "HEAD")
    roots = _must(ctx, "rev-list", "--max-parents=0", "HEAD").split() if head else []
    stamped = [r for r in roots if ctx.create_id in _must(ctx, "show", "-s", f"--format=%(trailers:key={TRAILER},valueonly)", r).split()]
    return {"identity": {key: _config(ctx, key) for key in wanted}, "origin": _config(ctx, "remote.origin.url"),
            "branch": (branch.stdout or "").strip() if branch.returncode == 0 else None, "unborn": not head,
            "head": _must(ctx, "rev-parse", "HEAD") if head else None, "roots": roots, "stamped": stamped}


def _named(path, paths):
    """True when a staged path is one of the named paths or sits under a named folder."""
    named = [p.replace("\\", "/").rstrip("/") for p in paths]
    return any(path == p or path.startswith(p + "/") for p in named)


def _stageable(ctx, created, paths):
    """Refuse, by name, a root commit that could sweep in work the scaffold did not add."""
    staged = _must(ctx, "-c", "core.quotepath=off", "diff", "--cached", "--name-only").splitlines()
    if not created and not all(_named(path, paths) for path in staged):
        raise Failed("the index holds staged paths the scaffold did not add; commit or unstage them, then resume")     # an earlier run's own `add` passes
    if paths is not None and not paths:
        raise Failed("the repo has no commit and no scaffold-added path is named to commit (none was added, or the scaffold's record does not name them); "
                     "commit the project's own files, then resume")


def _unignored(ctx, paths):
    """The named paths git does not ignore. The scaffold's own .gitignore covers some files it writes (trash/.gitignore), `add -A` leaves them
    out and `git add -- <path>` would refuse the whole call naming one, so a named path that is ignored is left out the same way."""
    keep = []
    for path in paths:
        found = _git(ctx, "--no-literal-pathspecs", "check-ignore", "-q", "--", path).returncode      # 0 ignored, 1 not, else an error
        if found not in (0, 1):
            raise Failed(f"git check-ignore exited {found} for {path!r}")
        if found == 1:
            keep.append(path)
    return keep


def _echo(wanted, facts, intent):
    sets = (intent or {}).get("identity", {})
    root = facts["roots"][0] if len(facts["roots"]) == 1 else None
    ours = bool(facts["stamped"]) and facts["stamped"] == facts["roots"]
    return {"identity": {key: {"action": "set" if key in sets else "kept", "value": facts["identity"][key]} for key in wanted},
            "origin": {"action": "set" if (intent or {}).get("origin") else "kept", "url": _scrub(facts["origin"])},
            "branch": facts["branch"], "root_commit": {"action": "made" if ours and (intent or {}).get("commit") else "kept" if ours else "kept-existing",
                                                       "head": facts["head"], "root": root, "ours": ours}}


def prepare(ctx):
    try:
        root, wanted, owner, repo, created, paths = _check(ctx)
        facts = _facts(ctx, wanted)
        if facts["origin"] is not None and not _same_repo(facts["origin"], owner, repo):
            raise Failed(f"origin is already {_scrub(facts['origin'])}, not {owner}/{repo}; it was not changed")
        intent = {"stamp": f"{TRAILER}: {ctx.create_id}", "project_dir": root,
                  "identity": {key: value for key, value in wanted.items() if facts["identity"][key] is None},
                  "origin": f"git@github.com:{owner}/{repo}.git" if facts["origin"] is None else None,
                  "branch": MAIN if facts["unborn"] and created and facts["branch"] != MAIN else None, "commit": None}
        if facts["unborn"]:
            _stageable(ctx, created, paths)
            intent["commit"] = {"paths": paths, "created": created, "message": f"{SUBJECT}\n\n{TRAILER}: {ctx.create_id}\n"}
        echo = _echo(wanted, facts, None)
        if not (intent["identity"] or intent["origin"] or intent["branch"] or intent["commit"]):
            adopted = echo["root_commit"]["ours"]
            reason = "adopted: HEAD's root commit is this create's" if adopted else "history exists, not made by this create" if facts["head"] else "already in place"
            return {"state": "kept", "reason": reason, "echo": echo}
        return intent
    except Failed as exc:
        return {"state": "failed", "reason": str(exc), "echo": {}}


def apply(ctx, intent):
    applied = {"identity": [], "origin": False, "branch": None, "root": None}
    for key, value in intent["identity"].items():
        if _config(ctx, key) is None:                     # a key set since prepare is left alone; readback names it
            _must(ctx, "config", "--local", key, value)
            applied["identity"].append(key)
    if intent["branch"] and _git(ctx, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        _must(ctx, "symbolic-ref", "HEAD", f"refs/heads/{intent['branch']}")
        applied["branch"] = intent["branch"]
    if intent["origin"] and _config(ctx, "remote.origin.url") is None:
        _must(ctx, "remote", "add", "origin", intent["origin"])
        applied["origin"] = True
    commit = intent["commit"]
    if commit and _git(ctx, "rev-parse", "--verify", "-q", "HEAD").returncode != 0:
        paths = commit["paths"]
        _stageable(ctx, commit["created"], paths)
        _must(ctx, "add", *(("-A",) if paths is None else ("--", *_unignored(ctx, paths))))      # paths None is the fresh scaffold, created here
        if _git(ctx, "--no-pager", "diff", "--cached", "--quiet").returncode == 0:
            raise Failed("nothing was staged for the root commit (every named path is ignored)")        # a missing path fails the add itself, by git's name
        _must(ctx, "commit", "-m", commit["message"])
        applied["root"] = _must(ctx, "rev-parse", "HEAD")
    return applied


def readback(ctx, intent):
    wanted = {key: None for key in ("user.name", "user.email")}
    facts = _facts(ctx, wanted)
    missing = [f"identity {key}" for key, value in intent["identity"].items() if facts["identity"][key] != value]
    if intent["origin"] and facts["origin"] != intent["origin"]:
        missing.append("origin")
    if intent["branch"] and facts["branch"] != intent["branch"]:
        missing.append("branch")
    conflict = None
    if intent["commit"]:
        if facts["unborn"]:
            missing.append("root commit")
        elif len(facts["roots"]) != 1 or facts["stamped"] != facts["roots"]:
            conflict = "HEAD's root commit is not stamped for this create; history exists, not made by this create"
    return {**facts, "origin": _scrub(facts["origin"]), "missing": missing, "conflict": conflict, "echo": _echo(wanted, facts, intent)}


def _provenance(scaffold):
    """(created, paths) from the scaffold step's record, by what the scaffold itself says it did (scaffold.scaffold()'s `mode` and `added`):
    new: it ran `git init` in an empty folder, so everything there is its own (created, paths None). adopt: an existing repo, so only the files it
    wrote, plus `.gitignore` when it appended lines to the user's. Every other mode (a crash adoption, which records no files; kept; a skipped
    scaffold) names no file, so the root commit is refused rather than guessed at, and `kept` is never read as 'created here'."""
    applied = scaffold.get("applied") or {}
    mode = applied.get("mode") or (scaffold["state"] if scaffold["state"] in ("kept", "skipped") else None)
    if mode == "new":
        return True, None
    if mode == "adopt":
        added = list(applied.get("added") or [])
        return False, added + ([".gitignore"] if applied.get("gitignore_added") and ".gitignore" not in added else [])
    if mode in ("fill", "resume", "kept", "skipped"):
        return False, []
    raise create_flow.StepError(409, f"the scaffold step's applied record has no known mode ({mode!r}); the git step will not guess")


class GitStep(create_flow.Step):
    """The runner's view of the four phases above (create_flow.Step): it builds the phases' context from the create's form and the
    scaffold step's record, and turns a Failed into the runner's named refusal. `created` and `paths` are the scaffold's to say."""
    name = "git"

    def __init__(self, run=subprocess.run):
        self.run = run

    def _core(self, ctx):
        scaffold = ctx.prior("scaffold")
        if scaffold is None or scaffold["state"] not in ("done", "kept", "skipped"):
            raise create_flow.StepError(409, "the git step needs the scaffold step done first")
        created, paths = _provenance(scaffold)
        form = {key: ctx.form[key] for key in ("project_dir", "git_name", "git_email", "owner", "repo") if key in ctx.form}
        return types.SimpleNamespace(form={**form, "created": created, "paths": paths}, create_id=ctx.create_id, run=self.run)

    def prepare(self, ctx):
        got = prepare(self._core(ctx))
        if "state" not in got:
            return got
        return create_flow.kept(got["reason"], got["echo"]) if got["state"] == "kept" else create_flow.failed(got["reason"])

    def apply(self, ctx, intent):
        try:
            return apply(self._core(ctx), intent)
        except Failed as exc:
            raise create_flow.StepError(409, str(exc)) from None

    def readback(self, ctx, intent):
        try:
            return readback(self._core(ctx), intent)
        except Failed as exc:
            raise create_flow.StepError(409, str(exc)) from None

    def provenance(self, ctx, intent, observed):
        """ours: every part of the intent is in place (so a crash after the work is adopted); none: apply again, it is idempotent;
        foreign: a root commit this create did not stamp where it meant to make one."""
        if observed["conflict"]:
            return "foreign"
        return "none" if observed["missing"] else "ours"

    def adopted(self, ctx, intent, observed):
        return {"identity": [], "origin": False, "branch": None, "root": observed["stamped"][0] if intent["commit"] and observed["stamped"] else None}

    def verdict(self, ctx, intent, applied, observed):
        echo = observed["echo"]
        if observed["conflict"]:
            return create_flow.kept(observed["conflict"], echo) if ctx.adopt else create_flow.failed(observed["conflict"], echo)
        if observed["missing"]:
            return create_flow.failed(f"not in place after apply: {', '.join(observed['missing'])}", echo)
        if applied.get("root") and observed["stamped"] != [applied["root"]]:
            return create_flow.failed("HEAD's root commit is not the one this step made", echo)
        if observed["head"] and not echo["root_commit"]["ours"]:
            return create_flow.kept("history exists, not made by this create", echo)        # identity and origin are still set (rev 3 §2, git)
        return create_flow.done(echo)
