"""P46-5 (b) (Phase 46, G119): the product's one use of the GitHub CLI, to make the new room's repo. No chair or seat shell runs it (revw 984780, 984811:
a daemon-run `gh` is a product call within owner 119298); the switchboard process runs it, and only through the four functions below.

    Gh(run=subprocess.run, which=current_which, env=os.environ, cwd=None, timeout_s=30, config_dir=None)
      .login()                      G2  `gh api --hostname github.com user --jq .login`                 -> the active account's login
      .owner_type(owner)            G2b `gh api --hostname github.com users/<owner> --jq .type`          -> "User" | "Organization"
      .view(owner, repo)            G3  `gh repo view <o>/<r> --json nameWithOwner,description,isEmpty,visibility`
                                                                                                        -> None (absent) | {name, description, empty, private}
      .create(owner, repo, cid)     G4  `gh repo create <o>/<r> --private --description "TSaR create <cid>"`   -> None

Every call is a list argv with shell=False, a neutral cwd (never a repo), no stdin, a 30 s timeout, UTF-8 decoding (undecodable bytes replaced), GH_HOST
pinned to github.com and gh's prompts, colour, pager and update notice switched off. The environment it gives gh drops every inherited GH_TOKEN and GITHUB_TOKEN; a given
`config_dir` (GH_CONFIG_DIR, overriding any inherited one) is pinned too, so gh never falls back to the shared keyring login's active account. With a `config_dir`
the credential is the product account's own login already stored by gh. The account is the machine config's `gh_account` (P49-7, product_gh), else the login
gh itself observes as active in that pinned folder (one `gh api user`, no GH_TOKEN, nothing switched or written, LOGIN-checked, read once per client): before
each call `Gh.account_token` runs `gh auth token --hostname github.com --user <account>`
(no shell, GH_TOKEN absent, the pinned config dir, the neutral cwd), which reads that user's stored token and neither switches, logs in nor writes any slot, and its
captured stdout goes straight into the gh child's GH_TOKEN: never argv, output, log or error text, never returned and never the daemon's own environment. No stored
token for the account, a token that is not token-shaped, or one over TOKEN_MAX is a gh_not_logged_in refusal before the call's own gh process starts, with no
fallback to the active account or the unkeyed slot; gh answering "bad credentials" reads the same way. That is the one source function; a different source is a swap of it.
`credential_source()` says "stored": gh's stored login for the product's account, never a token the daemon inherited. No `--source`, `--clone`, `--push`,
`--public`, `--template`, `--license` or `--gitignore`: the repo is created empty and private and nothing in the local checkout is read or changed here.

A failure is a GhError whose `name` is one of NAMES; its text is one allow-listed phrase or `gh exited <code>`, never raw stderr, and anything shaped
like a token is dropped first. "Absent" is a successful G3 (None), never an error: a read error is a GhError, so the two stay distinct."""
import json
import os
import re
import shutil
import subprocess

from . import machine_config

NAMES = ("gh_missing", "gh_not_logged_in", "gh_timeout", "gh_read_failed", "name_taken", "permission_denied", "rate_limited", "create_failed")
STAMP = "TSaR create {create_id}"
TOKEN = re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")
TOKEN_FULL = re.compile(TOKEN.pattern)    # fullmatch: the whole value is a token, nothing else
TOKEN_ENV = ("GH_TOKEN", "GITHUB_TOKEN")
TOKEN_MAX = 255                     # characters: a GitHub token is under 100, so a longer answer is not one
LOGIN = machine_config.LOGIN
QUIET = {"GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GH_PAGER": "", "GH_SPINNER_DISABLED": "1"}
HOST = {"GH_HOST": "github.com"}    # every call lands on github.com, whatever GH_HOST the daemon inherited: `repo view` and `repo create` take no --hostname
PHRASES = (("not logged in", "gh_not_logged_in"), ("gh auth login", "gh_not_logged_in"), ("authentication required", "gh_not_logged_in"),
           ("bad credentials", "gh_not_logged_in"), ("http 401", "gh_not_logged_in"),
           ("name already exists", "name_taken"), ("rate limit", "rate_limited"),
           ("http 403", "permission_denied"), ("resource not accessible", "permission_denied"), ("must have admin rights", "permission_denied"))
ABSENT = ("could not resolve to a repository", "http 404")


class GhError(Exception):
    def __init__(self, name, detail):
        super().__init__(f"{name}: {detail}")
        self.name, self.detail = name, detail


def stamp(create_id):
    return STAMP.format(create_id=create_id)


def credential_source():
    """Always "stored": gh's stored login for the product's account (Gh.account_token), never a token inherited from the daemon's
    environment: TOKEN_ENV is dropped before the product's token is set."""
    return "stored"


def _phrase(stderr, code, default):
    text = TOKEN.sub("", stderr or "").lower()
    for needle, name in PHRASES:
        if needle in text:
            return name, needle
    return default, f"gh exited {code}"


def product_gh(cwd, config_dir):
    """The product's gh client (P49-7): the account is the machine config's `gh_account`, or None, which Gh reads as "observe the login"."""
    return Gh(cwd=cwd, config_dir=config_dir, account=machine_config.load().get(machine_config.GH_KEY))


def _registry_path():
    """P49-28: the machine PATH then the user PATH as Windows holds them now, not as this process saw them at start. Absolute entries only, so a
    hit is always an absolute path. A missing key or value, an OSError or a box without winreg adds nothing; this never raises."""
    try:
        import winreg
    except ImportError:
        return []
    found = []
    for hive, key in ((winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"), (winreg.HKEY_CURRENT_USER, "Environment")):
        try:
            with winreg.OpenKey(hive, key) as handle:
                value, _ = winreg.QueryValueEx(handle, "Path")
        except OSError:
            continue
        if isinstance(value, str):
            found += [entry for entry in map(os.path.expandvars, value.split(os.pathsep)) if entry and os.path.isabs(entry)]
    return found


def current_which(name):
    """P49-28: shutil.which on the daemon's own PATH first, so a working gh is never swapped for another after an installer reorders PATH; only on a
    miss, the current registry PATH, so a gh installed after the host started is found. None when neither has it (the caller's gh_missing)."""
    found = shutil.which(name)
    if not found:
        dirs = _registry_path()
        found = shutil.which(name, path=os.pathsep.join(dirs)) if dirs else None
    return os.path.abspath(found) if found else None      # shutil.which may answer ".\\gh.exe" on Windows: gh always runs by an absolute path


class Gh:
    def __init__(self, run=subprocess.run, which=current_which, env=None, cwd=None, timeout_s=30, config_dir=None, account=None, token=None):
        """`account`: the product's GitHub login; None means account_token observes it once. `token`: a zero-argument callable answering the
        product's token or raising GhError; with a `config_dir` and none given it is account_token. With neither, gh gets no token from here."""
        if account is not None and not (isinstance(account, str) and LOGIN.fullmatch(account)):
            raise ValueError("account is not a GitHub login")
        self.run, self.which, self.cwd, self.timeout_s, self.account = run, which, cwd, timeout_s, account
        base = {key: value for key, value in (os.environ if env is None else env).items() if key.upper() not in TOKEN_ENV}
        self.env = {**base, **QUIET, **HOST, **({"GH_CONFIG_DIR": str(config_dir)} if config_dir else {})}
        self.token = token or (self.account_token if config_dir else None)

    def _observed(self):
        """-> the login gh holds active in the pinned config dir: one `gh api user` with no GH_TOKEN, which never goes through account_token
        (that needs the account this finds). An unusable answer is a GhError, so Create refuses by name before it makes anything."""
        login = self.login(bare=True)
        if not LOGIN.fullmatch(login):
            raise GhError("gh_read_failed", "gh answered no usable login")
        return login

    def account_token(self):
        """-> the product account's stored token, read by `gh auth token --hostname github.com --user <account>` with no GH_TOKEN
        and the pinned config dir. Only the captured stdout carries the token and it goes nowhere but the caller; stderr is never
        read. gh answering anything but a token (an account it holds none for included) is a gh_not_logged_in refusal."""
        if self.account is None:
            self.account = self._observed()
        result = self._run(("auth", "token", "--hostname", "github.com", "--user", self.account), self.env)
        if result.returncode:
            raise GhError("gh_not_logged_in", "gh holds no stored token for the product's GitHub account")
        return (result.stdout or "").strip()

    def _child_env(self):
        """The gh child's environment: the token read now and checked, in the child's GH_TOKEN alone. Refuses before the call's process starts."""
        if self.token is None:
            return self.env
        token = self.token()
        if not isinstance(token, str) or len(token) > TOKEN_MAX or not TOKEN_FULL.fullmatch(token):
            raise GhError("gh_not_logged_in", "the product's GitHub token is not a usable token")
        return {**self.env, "GH_TOKEN": token}

    def _gh(self, *args):
        return self._run(args, self._child_env())

    def _run(self, args, env):
        exe = self.which("gh")
        if not exe:
            raise GhError("gh_missing", "gh was not found on the daemon's PATH")
        try:
            return self.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=self.timeout_s,
                            shell=False, stdin=subprocess.DEVNULL, env=env, cwd=self.cwd)
        except subprocess.TimeoutExpired:
            raise GhError("gh_timeout", f"gh gave no answer within {self.timeout_s} s") from None
        except OSError as exc:
            raise GhError("gh_missing", f"gh could not start ({type(exc).__name__})") from None

    def _read(self, *args, bare=False):
        result = self._run(args, self.env) if bare else self._gh(*args)
        if result.returncode:
            name, detail = _phrase(result.stderr, result.returncode, "gh_read_failed")
            raise GhError(name if name in ("gh_not_logged_in", "rate_limited", "permission_denied") else "gh_read_failed", detail)
        return (result.stdout or "").strip()

    def login(self, bare=False):
        login = self._read("api", "--hostname", "github.com", "user", "--jq", ".login", bare=bare)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,39}", login):
            raise GhError("gh_read_failed", "gh answered no usable login")
        return login

    def owner_type(self, owner):
        kind = self._read("api", "--hostname", "github.com", f"users/{owner}", "--jq", ".type")
        if kind not in ("User", "Organization"):
            raise GhError("gh_read_failed", "gh answered no usable owner type")
        return kind

    def view(self, owner, repo):
        result = self._gh("repo", "view", f"{owner}/{repo}", "--json", "nameWithOwner,description,isEmpty,visibility")
        if result.returncode:
            if any(needle in (result.stderr or "").lower() for needle in ABSENT):
                return None
            name, detail = _phrase(result.stderr, result.returncode, "gh_read_failed")
            raise GhError(name if name in ("gh_not_logged_in", "rate_limited", "permission_denied") else "gh_read_failed", detail)
        try:
            found = json.loads(result.stdout)
            record = {"name": str(found["nameWithOwner"]).lower(), "description": found.get("description") or "", "empty": found["isEmpty"] is True,
                      "private": str(found["visibility"]).upper() == "PRIVATE"}
        except (ValueError, KeyError, TypeError):
            raise GhError("gh_read_failed", "gh answered no usable repository record") from None
        if record["name"] != f"{owner}/{repo}".lower():                    # gh follows a renamed or transferred repo: that is not the one asked for
            raise GhError("gh_read_failed", "gh answered a different repository")
        return record

    def create(self, owner, repo, create_id):
        result = self._gh("repo", "create", f"{owner}/{repo}", "--private", "--description", stamp(create_id))
        if result.returncode:
            name, detail = _phrase(result.stderr, result.returncode, "create_failed")
            raise GhError(name, detail)
