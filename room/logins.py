"""P54-29: Settings > Logins. One row per outside service the room's chairs and the owner rely on, each with the state its own CLI reports and a
Sign in button that opens that CLI's own login in its own visible console window.

    probe(service)   -> {service, label, state, account, why}   one status command, run with a timeout, reduced to these fields
    probe_all()      -> [probe(s) for s in SERVICES], run in parallel
    launch(service)  -> None   opens `cmd.exe /k <the vendor's login command>` in a new console; nothing it prints is captured

state is one of STATES. A probe that fails, times out, cannot start or prints a shape the parser does not know reads `unknown` with a fixed
reason, never `signed_out`: only Claude's `loggedIn: false` (a verified shape) reads signed out. The credential stays in each vendor's own store and
the daemon never opens a token file. Raw CLI output is dropped inside `probe`: it reaches no log, reply, note or chair tool, and `why` and `account`
are fixed words or a validated login/email, never CLI text. Every argv below is a constant: nothing a caller sends reaches a command line but the
service key, which must be one of SERVICES."""
import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

from . import cli_path

SERVICES = ("claude", "codex", "github", "supabase", "railway")
STATES = ("signed_in", "signed_out", "not_installed", "unknown")
TIMEOUT_S = 20
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
CMD_METACHARS = "&|^%<>"
# {service: (row label, status argv tail, login argv tail)}. `gh auth status` never takes --show-token; supabase has no status verb, so its
# probe is the cheapest authenticated read.
SPEC = {
    "claude": ("Claude subscription", ("auth", "status"), ("auth", "login")),
    "codex": ("Codex subscription", ("login", "status"), ("login",)),
    "github": ("GitHub", ("auth", "status"), ("auth", "login")),
    "supabase": ("Supabase CLI", ("orgs", "list"), ("login",)),
    "railway": ("Railway CLI", ("whoami",), ("login",)),
}
EXE = {"claude": "claude", "codex": "codex", "github": "gh", "supabase": "supabase", "railway": "railway"}
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,38}")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,255}")
GH_ACCOUNT = re.compile(r"✓ Logged in to github\.com account (\S+)")
API_KEY_STATUS = re.compile(r"API key configured - (?:\*\*\*|[A-Za-z0-9_-]{8}\*\*\*[A-Za-z0-9_-]{5})\nAuthentication is checked when you send a request\.")
RAILWAY_LINE = re.compile(r"Logged in as (\S+)")
SUPABASE_HEADER = re.compile(r"^\s*ID\s*\|\s*NAME\s*$", re.M)
TOKEN_ENV = ("GH_TOKEN", "GITHUB_TOKEN")
QUIET = {"NO_COLOR": "1", "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GH_PAGER": "", "GH_SPINNER_DISABLED": "1"}


class LoginError(Exception):
    """A refusal the cockpit can show: its text is ours, never CLI output."""


def _row(service, state, account="", why=""):
    return {"service": service, "label": SPEC[service][0], "state": state, "account": account, "why": why}


def _claude(code, out):
    try:
        data = json.loads(out)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("loggedIn"), bool):
        return None
    if not data["loggedIn"]:
        return "signed_out", ""         # the one verified signed-out shape, read whatever the exit code
    if code:
        return None
    email, method = data.get("email"), data.get("authMethod")
    return "signed_in", email if isinstance(email, str) and EMAIL.fullmatch(email) else (method if method in ("claude.ai", "console") else "")


def _codex(code, out):
    """The two shapes the pinned Codex 0.164.0 prints for `login status` on stderr (codex-rs/cli/src/login.rs, run_login_status, tag rust-v0.164.0;
    both strings are also in the pinned exe): "Logged in using ChatGPT", and for an API key "API key configured - <safe_format_key>" then the notice line,
    where safe_format_key is "***" for a key of 13 characters or fewer, else the key's first 8 characters, "***" and its last 5. Any other text, or any
    extra line, is unknown. The text is never echoed: the account word is ours."""
    text = out.replace("\r\n", "\n").strip()
    if code:
        return None
    if text == "Logged in using ChatGPT":
        return "signed_in", "ChatGPT"
    return ("signed_in", "API key") if API_KEY_STATUS.fullmatch(text) else None


def _github(code, out):
    """Signed in when the block marked `Active account: true` is a `✓ Logged in` one; its login is the label. Any other shape is unknown."""
    if code:
        return None
    account = None
    for line in out.splitlines():
        found = GH_ACCOUNT.search(line)
        if found:
            account = found.group(1)
        elif account and line.strip() == "- Active account: true":
            return ("signed_in", account) if LOGIN.fullmatch(account) else None
        elif line.strip() == "- Active account: false":
            account = None
    return None


def _railway(code, out):
    found = RAILWAY_LINE.search(out)
    return ("signed_in", found.group(1)) if not code and found and EMAIL.fullmatch(found.group(1)) else None


def _supabase(code, out):
    if code or not SUPABASE_HEADER.search(out):
        return None
    rows = [ln for ln in out.splitlines() if "|" in ln and "-|-" not in ln and not SUPABASE_HEADER.match(ln)]
    return "signed_in", f"{len(rows)} organization{'' if len(rows) == 1 else 's'}"


PARSERS = {"claude": _claude, "codex": _codex, "github": _github, "supabase": _supabase, "railway": _railway}


def find_exe(service, which=shutil.which, env=None):
    """-> the CLI's path, or None. Claude has its own lookup (the native installer's folder is not on the daemon's PATH); Codex is the room's pinned build."""
    if service == "claude":
        return cli_path.find("claude")      # the resolver the seats launch with, so a preview machine's pinned CLI is the one logged in
    if service == "codex":
        from . import codex       # the chairs' pinned exe first: the account they run as is the one this reads
        if codex.MANIFEST["exe"] and os.path.isfile(codex.MANIFEST["exe"]):      # None on an unpinned machine (P49-9): then the PATH lookup below
            return codex.MANIFEST["exe"]
    return which(EXE[service])


def _argv(exe, tail):
    """A .cmd or .bat shim (npm installs railway so) needs cmd.exe to run it; every other file is its own program."""
    return ["cmd.exe", "/c", exe, *tail] if exe.lower().endswith((".cmd", ".bat")) else [exe, *tail]


def _base_env(service, base):
    """The daemon's environment without an inherited GH_TOKEN or GITHUB_TOKEN for gh: its row and its login both use gh's own stored login, never a token the daemon happened to inherit."""
    return {k: v for k, v in (os.environ if base is None else base).items() if not (service == "github" and k.upper() in TOKEN_ENV)}


def _env(service, base):
    return {**_base_env(service, base), **QUIET}      # the probe's prompts and colour are off; the login window keeps its own


def probe(service, run=subprocess.run, which=shutil.which, env=None):
    """-> the service's row. `run`, `which` and `env` exist for tests."""
    if service not in SERVICES:
        raise LoginError(f"unknown service {service!r}")
    exe = find_exe(service, which, env)
    if not exe:
        return _row(service, "not_installed")
    try:
        result = run(_argv(exe, SPEC[service][1]), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT_S, shell=False,
                     stdin=subprocess.DEVNULL, env=_env(service, env), cwd=tempfile.gettempdir(), creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return _row(service, "unknown", why="the status check timed out")
    except OSError:
        return _row(service, "unknown", why="the status check could not start")
    text = (result.stdout or "") if service != "codex" else ((result.stdout or "") or (result.stderr or ""))      # the pinned Codex prints its status on stderr
    parsed = PARSERS[service](result.returncode, text)      # the raw text ends here: only the reduced pair goes on
    if parsed is None:
        return _row(service, "unknown", why=f"the status check exited {result.returncode}" if result.returncode else "the status check printed an unexpected shape")
    return _row(service, parsed[0], parsed[1])


def probe_all(**kw):
    with ThreadPoolExecutor(len(SERVICES)) as pool:
        return list(pool.map(lambda s: probe(s, **kw), SERVICES))


def launch(service, popen=subprocess.Popen, which=shutil.which, env=None):
    """Open the vendor's own login in its own new visible console window (`cmd /k`, so the window stays up when the login ends). Nothing is captured
    and nothing is waited on; the row's state comes from a later probe."""
    if service not in SERVICES:
        raise LoginError(f"unknown service {service!r}")
    exe = find_exe(service, which, env)
    if not exe:
        raise LoginError(f"{SPEC[service][0]} is not installed on this machine")
    if any(c in exe for c in CMD_METACHARS):
        raise LoginError(f"a path carries one of {CMD_METACHARS}, which cmd.exe would run as a command")
    line = f'cmd.exe /s /k ""{exe}" {" ".join(SPEC[service][2])}"'      # one string: /s strips only the outer pair, so the path stays quoted whatever it holds
    try:
        popen(line, creationflags=NEW_CONSOLE, cwd=tempfile.gettempdir(), close_fds=True, env=_base_env(service, env))
    except OSError as e:
        raise LoginError(f"could not open a console window: {type(e).__name__}") from e
