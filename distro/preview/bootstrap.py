"""distro.preview.bootstrap: the friends-preview setup as a library of probe-then-act stages, with a thin CLI.

    python -m distro.preview.bootstrap run --product-root <clone> --python <exe> --git <exe> --runtime-cache <dir> --universal <dir>
        --universal-docs A.md B.md --providers claude [codex] [--ref HEAD] [--time-zone <IANA>] [--with-auth] [--stage NAME]
    python -m distro.preview.bootstrap status

Every stage first PROBES the machine's actual state (the installed ref, the seeded files, a listener, the vendor CLI's own status) and skips when
the state is already what it wants, acts when it is absent, and refuses by name, changing nothing, when something else is there. No stage keys on a
stored pid, an old environment variable or its own earlier record: the state file is a report for the person, never an input.

The default stages, in order: check (conflicts first), deps (the envelope's job; probes only), seed (room.init --preview), then, when Codex is
selected, cli:codex (its pinned CLI, room.preview_setup.install_step) and pin:codex (room.pin_codex on the recorded exe), so the host, the Steward and
every room boot WITH the pin; install (the sample room's files excluded in the clone, then room.install with the explicit offline cache), host (the switchboard answers and the bundled room is seeded,
paused), room (a running bundled room is restarted). Setup stops there, exits 0 and opens the frame: sign-in, Claude's CLI install and the automatic start of the one chair (seeded auto_start)
belong to the app. auth and connect for the provider the chair runs on (the vendor CLI's own signed-in status with a bounded wait for the person, then
room.vendor_mcp) run only on `--with-auth` or an explicit `--stage`, for a hand run or a diagnosis; they are preceded by cli. `providers` is
the set the person selected; the provider the single chair runs on is DERIVED from it (Claude whenever Claude is selected, Codex only for a Codex-only
selection), never passed.

The same run is a fresh install, a re-run and an owned update. An installed version equal to the clone's `ref` is up to date; one that is an
ancestor of it is updated by room.install, which stages and verifies the new version before selecting it and keeps the old one; a version that is
not part of this clone's history is refused by name. A default port held by something that is not TSaR is not refused here: room.install picks and saves another. Every run applies the install with
--start-host --force-host (a stopped host is started, a running one is moved even on the same version) and then restarts the bundled room through
its lifecycle owner when that proves it RUNNING (a stopped room stays stopped, and so does one a failed restart left stopped: the person starts it from
the cockpit), so a widening Claude -> Both or Codex -> Both, or a pin, that an earlier run wrote and did not finish applying to the host is applied by
this one. A widening is the one change a seeded machine takes: the seed's `first`, the create id,
the claim and the seats stay, and narrowing or a swap is refused by name.

Exit codes: 0 done, 1 refused (a named conflict, nothing changed), 2 failed (retry), 3 waiting on the person (only with auth: sign-in not complete).
"""
import argparse
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
from dataclasses import dataclass, field

STATE_VERSION = 1
HOST_PORT = 8780                                # the default; the port the host listens on is the one room.ports saved (host_port)
PROVIDERS = ("claude", "codex")
EXIT = {"done": 0, "refused": 1, "failed": 2, "waiting": 3}
ROOM_FILES = ("/CLAUDE.md", "/AGENTS.md", "/canon/BOOT.md", "/canon/changelog/", "/canon/foundation/")      # exclude_room_files
from room import ports
from room.machine_config import CODEX_PIN_KEY, VENDORS_KEY
from room.preview_setup import ISSUE, PIN_REQUIRED, Failed, Refusal, Waiting, install_step, probe, read_seed, run_command, start_login, vendor_exe      # the functions the Switchboard shares, in the payload  # noqa: F401


def _listening(port):
    with socket.socket() as sock:
        sock.settimeout(1.0)
        return sock.connect_ex(("127.0.0.1", port)) == 0


@dataclass
class Ctx:
    """What a run knows. The runner, popen, listening, clock and sleep are the only doors to the machine, so a test replaces them."""
    product_root: str
    python: str
    runtime_cache: str
    universal: str
    universal_docs: tuple
    providers: tuple = ("claude",)
    ref: str = "HEAD"
    time_zone: str = None
    git: str = "git"                            # the absolute git.exe Setup recorded; every git call and every room.* child uses it, never a PATH lookup
    local: pathlib.Path = None
    runner: object = run_command
    popen: object = subprocess.Popen
    install: object = install_step              # the door to the vendor CLI's pinned install (room/preview_setup.py), which a test replaces
    progress: object = None                     # progress(done_bytes, total_bytes), called by that install while it downloads
    listening: object = _listening
    clock: object = time.time
    sleep: object = time.sleep
    auth_wait_s: float = 600.0
    host_wait_s: float = 60.0
    poll_s: float = 2.0
    resolved: str = None                        # wanted_ref's answer, so one run installs the commit it checked

    def __post_init__(self):
        if self.local is None:
            base = os.environ.get("LOCALAPPDATA")
            if not base:
                raise Refusal("LOCALAPPDATA is not set", "run this from the person's own Windows account")
            self.local = pathlib.Path(base) / "TSaR"
        if not self.providers or any(p not in PROVIDERS for p in self.providers) or len(set(self.providers)) != len(self.providers):
            raise Refusal(f"providers {list(self.providers)} must be one or both of claude, codex", "choose Claude, Codex or both")

    @property
    def oc_vendor(self):
        """The one provider the sample chair runs on. A seeded machine keeps the `first` its seed recorded (a Codex machine widened to Both still runs
        its chair on Codex); before any seed it is derived: Claude whenever it is selected, Codex only for a Codex-only selection."""
        held = (self.json_file(self.machine("bundled_room.json")) or {}).get("first")
        return held if held in PROVIDERS else "claude" if "claude" in self.providers else "codex"

    def env(self):
        """-> the environment for a child that runs git (room.install resolves the commit with a bare `git`): this process's, with the recorded git's
        folder first. None (inherit) when the git is not a recorded absolute path, so nothing changes for a hand run."""
        if not os.path.isabs(self.git):
            return None
        return {**os.environ, "PATH": os.path.dirname(self.git) + os.pathsep + os.environ.get("PATH", "")}

    def run_here(self, argv):
        """-> (exit code, output) of a child run in the clone with env(): every room.* child goes through here."""
        return self.runner(argv, cwd=self.product_root, env=self.env())

    @property
    def preference(self):
        """The person's selection as the seed names it: claude, codex or both."""
        return "both" if len(self.providers) == 2 else self.providers[0]

    def machine(self, name):
        return self.local / "machine" / name

    def json_file(self, path):
        """-> the parsed file, None when absent; a file that will not parse is a refusal (never repaired here)."""
        try:
            return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise Refusal(f"{path} will not read ({type(exc).__name__})", f"do not delete it; {ISSUE}") from None


def installed_ref(ctx):
    """-> the ref room.install has selected (None when none), by asking room.install itself."""
    code, text = ctx.run_here([ctx.python, "-m", "room.install", "--status"])
    try:
        current = json.loads(text.splitlines()[-1])["current"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise Failed(f"room.install --status gave no readable answer (exit {code})", f"run again; if it repeats {ISSUE}") from None
    if current.get("error"):
        raise Refusal(f"the installed version is unusable: {current['error']}", f"do not change it; {ISSUE}")
    return current.get("ref")


def host_port(ctx):
    """-> the switchboard port room.install chose and saved (the default before any is saved), read fresh from the machine's ports file: a held
    default makes install pick another, so the import-time constant is not the host's port."""
    try:
        return ports.load(ctx.machine("ports.json"))["switchboard"]
    except ports.PortsError as exc:
        raise Failed(f"the switchboard port could not be read: {exc}", f"do not edit it; {ISSUE}") from None


def wanted_ref(ctx):
    if ctx.resolved is None:
        code, text = ctx.runner([ctx.git, "-C", ctx.product_root, "rev-parse", "--verify", "--quiet", f"{ctx.ref}^{{commit}}"])
        sha = text.strip()
        if code or len(sha) != 40:
            raise Refusal(f"{ctx.ref} does not resolve to a commit in {ctx.product_root}", "the clone is incomplete; pull it again, then run setup again")
        ctx.resolved = sha
    return ctx.resolved


def is_ancestor(ctx, older, newer):
    """Whether commit `older` is part of `newer`'s history in the clone. A commit the clone does not hold reads False, like any other answer but yes."""
    return ctx.runner([ctx.git, "-C", ctx.product_root, "merge-base", "--is-ancestor", older, newer])[0] == 0


# --- stages: each is (probe, act). probe -> "done" (nothing to do) | "todo"; it raises Refusal for a conflict. ---

def check_probe(ctx):
    ref = installed_ref(ctx)
    if ref is not None:                                         # a held default port is room.install's to route around (it picks and saves another)
        wanted = wanted_ref(ctx)
        if ref != wanted and not is_ancestor(ctx, ref, wanted):
            raise Refusal(f"the installed version ({ref[:8]}) is not an earlier version of this clone ({wanted[:8]})", f"setup does not replace it; run git pull in the clone, then setup again; if it repeats {ISSUE}")
    return "done"


def deps_probe(ctx):
    for name in (ctx.python, ctx.git):
        if not (pathlib.Path(name).is_file() or ctx.runner(["where.exe", name])[0] == 0):
            raise Refusal(f"{name} is not available", f"run Setup.exe again, which supplies it; if it repeats {ISSUE}")
    return "done"


def seed_probe(ctx):
    config, trigger = ctx.json_file(ctx.machine("config.json")), ctx.json_file(ctx.machine("bundled_room.json"))
    if config is None and trigger is None:
        return "todo"
    if config is None or trigger is None:
        raise Refusal("the machine is partly seeded", f"do not delete anything; {ISSUE}")
    held, wanted, vendors = trigger.get("preference"), ctx.preference, config.get(VENDORS_KEY)
    if os.path.normcase(config.get("product_root", "")) != os.path.normcase(ctx.product_root) or trigger.get("roster") != []:
        raise Refusal("this machine was seeded for something else", f"setup never overwrites it; {ISSUE}")
    if vendors not in (None, held) and not (vendors == wanted == "both"):       # config first, then the seed: both-over-single is a widen the last run left half done
        raise Refusal(f"this machine's vendors setting ({vendors}) does not match its seed ({held})", f"do not edit it; {ISSUE}")
    return "done" if held == wanted == vendors else "todo"


def seed_act(ctx):
    """A fresh machine is seeded by room.init (the first provider derived there). A seeded one is only ever widened, by the one writer that owns it, which
    refuses a narrowing or a swap by name and finishes a widen an earlier run left half done; first, the create id, the claim and the seats stay."""
    if ctx.json_file(ctx.machine("bundled_room.json")) is not None:
        code, text = ctx.run_here([ctx.python, "-m", "room.bundled_room", "widen", ctx.preference])
        if code:
            raise Refusal(f"room.bundled_room widen refused: {text[-300:]}", f"If you changed assistants, choose the previous one or Both; otherwise run setup again; if it repeats {ISSUE}")
        return
    argv = [ctx.python, "-m", "room.init", "--universal", ctx.universal, "--universal-docs", *ctx.universal_docs, "--product-root", ctx.product_root,
            "--preview", "--provider", ctx.preference]
    code, text = ctx.run_here(argv + (["--time-zone", ctx.time_zone] if ctx.time_zone else []))
    if code:
        raise Refusal(f"room.init refused: {text[-300:]}", f"setup stopped before changing anything else; {ISSUE}")


def install_probe(ctx):
    """Always todo: every run applies the install. room.install on the version already selected is idempotent, starts a stopped host, and with
    --force-host moves a running one, so a pin or a selection that an earlier run wrote and then died before applying is applied by the next run.
    Nothing here can prove what configuration a running process loaded, and state.json is a report, never an input."""
    return "todo"


def selection_report(ctx, wanted):
    """What a failed install left: the requested and the selected version read back from room.install itself, and whether the host answers. A read
    that fails says the selection is unconfirmed; this never claims a rollback, because room.install can select the new version and then fail."""
    try:
        selected = installed_ref(ctx)
    except (Failed, Refusal):
        return f"requested {wanted[:8]}; the selected version could not be read back, so the selection is unconfirmed"
    try:
        host = "answering" if ctx.listening(host_port(ctx)) else "not answering"
    except Failed:
        host = "unknown (its port file would not read)"
    return f"requested {wanted[:8]}, selected {selected[:8] if selected else 'none'}, host {host}"


def exclude_room_files(ctx):
    """The sample room writes its own project files into the clone (room/scaffold.py), and a release ships none of them (export-ignore), so Git would
    show them as the person's changes. They are excluded in this clone's own info/exclude, never the tracked .gitignore; only missing lines are added."""
    code, text = ctx.runner([ctx.git, "-C", ctx.product_root, "rev-parse", "--git-path", "info/exclude"])
    if code or not text.strip():
        raise Failed(f"git did not name the clone's exclude file (exit {code})", f"run setup again; if it repeats {ISSUE}")
    path = pathlib.Path(ctx.product_root) / text.strip()            # relative to the clone, or already absolute
    try:
        held = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        missing = [line for line in ROOM_FILES if line not in held.splitlines()]
        if missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as stream:
                stream.write(("\n" if held and not held.endswith("\n") else "") + "".join(f"{line}\n" for line in missing))
    except OSError as exc:
        raise Failed(f"{path} could not be updated ({type(exc).__name__})", f"run setup again; if it repeats {ISSUE}") from None


def install_act(ctx):
    exclude_room_files(ctx)
    wanted = wanted_ref(ctx)
    code, text = ctx.run_here([ctx.python, "-m", "room.install", wanted, "--runtime-cache", ctx.runtime_cache, "--start-host", "--force-host"])
    if code:
        raise Failed(f"room.install failed (exit {code}): {text[-300:]}; {selection_report(ctx, wanted)}", f"run setup again, which finishes or repairs it; if it repeats {ISSUE}")
    try:                                                        # the success report: which ports the host and the Steward will use (state.json, and the run's printed stages)
        chosen = json.loads(text.splitlines()[-1])["ports"]
        return f"host port {chosen['switchboard']}, steward port {chosen['steward']} ({'chosen' if chosen['source'] == 'picked' else 'kept'})"
    except (ValueError, KeyError, IndexError, TypeError):
        return "room.install's answer did not name its ports"


def host_probe(ctx):
    port = host_port(ctx)
    deadline = ctx.clock() + ctx.host_wait_s
    while True:
        trigger = ctx.json_file(ctx.machine("bundled_room.json")) or {}
        if trigger.get("state") == "failed":
            raise Refusal(f"the sample room was not registered: {trigger.get('reason')}", f"{ISSUE}; never edit that file")
        if ctx.listening(port) and trigger.get("state") == "seeded":
            return "done"
        if ctx.clock() >= deadline:
            raise Failed(f"the switchboard did not come up with the sample room within {ctx.host_wait_s:.0f}s", "run setup again")
        ctx.sleep(ctx.poll_s)


def bundled_room_id(ctx):
    """-> the registry id of the room on this clone (the bundled TSaR room), None when the host has not registered it yet."""
    rooms = (ctx.json_file(ctx.machine("rooms.json")) or {}).get("rooms")
    here = os.path.normcase(os.path.normpath(ctx.product_root))
    return next((room_id for room_id, row in (rooms or {}).items() if os.path.normcase(os.path.normpath(str(row.get("project_dir", "")))) == here), None)


def room_probe(ctx):
    """Done when there is no bundled room, or its lifecycle owner proves it STOPPED: a clean answer (exit 0, no error, nothing listening on its port, its
    task not Running). A stopped room stays stopped and is never started here. Todo only for a room the owner proves RUNNING: its process read the
    machine config at boot and cannot see a widened selection or a new pin. Anything else the owner can say (an error, a port held by another room
    or by several listeners, an identity that cannot be read, a Running task with nothing answering, a non-zero exit, an unreadable answer) fails by name."""
    room_id = bundled_room_id(ctx)
    if room_id is None:
        return "done"
    code, text = ctx.run_here([ctx.python, "-m", "room.room_tasks", "status", room_id])
    unreadable = Failed(f"room.room_tasks status gave no readable answer for {room_id} (exit {code})", f"run setup again; if it repeats {ISSUE}")
    try:
        state = json.loads(text.splitlines()[-1])
        up, error, occupied, task = state["up"], state.get("error"), state.get("occupied"), state.get("task_state")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise unreadable from None
    if code or type(up) is not bool:
        raise unreadable
    if error:
        raise Failed(f"room {room_id} cannot be told apart from a stopped one: {str(error)[:300]}", f"{ISSUE}; setup changed nothing about the room")
    if up:
        return "todo"
    if occupied or task == "Running":
        raise Failed(f"room {room_id} is not answering but its port is held or its task is Running", f"{ISSUE}; setup changed nothing about the room")
    return "done"


def room_act(ctx):
    """Restart the running bundled room through its lifecycle owner (new boot proved there), so it reads the current machine config. The create, its
    seats and data are untouched. There is no recovery here: a restart that fails (the stop can succeed and the start fail) leaves the room as its
    owner reports it, which may be stopped, and a stopped room is never started by setup, so the person starts it from the cockpit."""
    room_id = bundled_room_id(ctx)
    code, text = ctx.run_here([ctx.python, "-m", "room.room_tasks", "restart", room_id])
    if code:
        raise Failed(f"restarting room {room_id} failed (exit {code}): {text[-300:]}; the room may now be stopped",
                     "the machine settings are written; start the TSaR room from the cockpit")


def _noop(ctx):
    return None


def cli_probe(ctx, provider):
    return "done" if vendor_exe(provider, ctx.local) else "todo"


def cli_act(ctx, provider):
    """The provider's CLI at its pinned version, for a hand run or a diagnosis; the app calls the same install_step itself."""
    ctx.install(provider, ctx)


def pin_probe(ctx, provider):
    """The machine config already pins the provider's recorded exe. It reads the config's own key; whether the build still matches its hashes is the
    app's pin_ready check and room.pin_codex's own comparison, never repeated here."""
    config = ctx.json_file(ctx.machine("config.json")) or {}
    pin, exe = config.get(CODEX_PIN_KEY), vendor_exe(provider, ctx.local)
    if not pin:
        return "todo"
    if exe is None or os.path.normcase(os.path.normpath(pin.get("exe", ""))) != os.path.normcase(os.path.normpath(str(exe))):
        raise Refusal(f"{provider} is already pinned to a different build ({pin.get('exe')})", f"setup never replaces a pin; {ISSUE}")
    return "done"


def pin_act(ctx, provider):
    """Pin the recorded exe BEFORE the host starts, so the host, the Steward and every room boot with it. room.pin_codex checks the build answers
    --version, hashes it and its schema, writes the one key and reads it back; it needs no sign-in. No --replace: a different pin is a named refusal."""
    exe = vendor_exe(provider, ctx.local)
    if exe is None:
        raise Failed(f"{provider}'s command line is not installed, so it cannot be pinned", "run setup again")
    code, text = ctx.run_here([ctx.python, "-m", "room.pin_codex", "--exe", str(exe)])
    if code:
        raise Failed(f"room.pin_codex did not pin {provider} (exit {code}): {text[-300:]}", f"nothing else was changed; run setup again, and if it repeats {ISSUE}")


def auth_probe(ctx, provider):
    status = probe(provider, ctx.runner, ctx.local)
    if status in ("missing_cli", "failed"):
        raise Failed(f"{provider}'s command line is {'not installed' if status == 'missing_cli' else 'not running'}", "install it, then run setup again")
    return "done" if status == "signed_in" else "todo"


def auth_act(ctx, provider):
    """Open the vendor's own sign-in (a fresh attempt every run) and wait, bounded, for the person to finish it in their browser."""
    start_login(provider, ctx.popen, ctx.local)
    deadline = ctx.clock() + ctx.auth_wait_s
    while ctx.clock() < deadline:
        if probe(provider, ctx.runner, ctx.local) == "signed_in":
            return
        ctx.sleep(ctx.poll_s)
    raise Waiting(f"{provider} sign-in was not completed in time", "setup is installed; run it again to open a fresh sign-in")


def connect_probe(ctx, provider):
    return "todo"                               # vendor_mcp is itself idempotent: an equal entry reads "unchanged", a different one is refused by name


def connect_act(ctx, provider):
    if probe(provider, ctx.runner, ctx.local) != "signed_in":
        raise Waiting(f"{provider} is not signed in", "finish the sign-in first")
    code, text = ctx.run_here([ctx.python, "-m", "room.vendor_mcp", f"--{provider}", "--signed-in"])
    try:
        outcome = json.loads(text.splitlines()[-1])[provider]
    except (ValueError, KeyError, IndexError):
        raise Failed(f"room.vendor_mcp gave no readable answer (exit {code})", "run setup again") from None
    if code or outcome.startswith("refused"):
        raise Refusal(f"{provider}: {outcome}", f"nothing was overwritten; {ISSUE}")


def stages(ctx, auth=False):
    """-> [(name, probe, act)] for this run: check, deps, seed, then for each selected provider that needs a pin its cli and pin (before the host exists,
    so every process boots with the pin), then install, host, and with `auth` the auth and connect of the one provider the sample chair runs on (a
    second selected provider is the app's to guide after first value, never forced here)."""
    out = [("check", check_probe, _noop), ("deps", deps_probe, _noop), ("seed", seed_probe, seed_act)]
    for provider in (p for p in ctx.providers if p in PIN_REQUIRED):
        out += [(f"cli:{provider}", lambda c, p=provider: cli_probe(c, p), lambda c, p=provider: cli_act(c, p)),
                (f"pin:{provider}", lambda c, p=provider: pin_probe(c, p), lambda c, p=provider: pin_act(c, p))]
    out += [("install", install_probe, install_act), ("host", host_probe, _noop), ("room", room_probe, room_act)]
    if auth:
        provider = ctx.oc_vendor
        if provider not in PIN_REQUIRED:                      # a pin-required provider's cli stage is already above
            out.append((f"cli:{provider}", lambda c: cli_probe(c, provider), lambda c: cli_act(c, provider)))
        out += [(f"auth:{provider}", lambda c: auth_probe(c, provider), lambda c: auth_act(c, provider)),
                (f"connect:{provider}", lambda c: connect_probe(c, provider), lambda c: connect_act(c, provider))]
    return out


@dataclass
class Report:
    rows: dict = field(default_factory=dict)
    code: int = 0


def state_path(ctx):
    return ctx.local / "preview" / "state.json"


def _write_state(ctx, report):
    path = state_path(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"version": STATE_VERSION, "providers": list(ctx.providers), "oc_vendor": ctx.oc_vendor, "stages": report.rows}, indent=2) + "\n",
                    encoding="utf-8")
    os.replace(temp, path)


def run(ctx, only=None, auth=False):
    """Run the stages in order and stop at the first one that is not done. The state file records stage, result, seconds and the recovery hint after
    each stage; it is rewritten whole and never read back as an input. `auth` adds the auth and connect stages; naming one with `only` does too."""
    report = Report()
    for name, probe, act in stages(ctx, auth or bool(only)):
        if only and name != only and name.split(":")[0] != only:
            continue
        started = ctx.clock()
        row = {"result": "skipped", "hint": "", "detail": ""}
        try:
            if probe(ctx) == "todo":
                row["detail"] = act(ctx) or ""                  # an act may return a one-line report of what it did
                row["result"] = "done"
        except (Refusal, Failed, Waiting) as exc:
            row = {"result": {Refusal: "refused", Failed: "failed", Waiting: "waiting"}[type(exc)], "hint": exc.hint, "detail": str(exc)}
            report.code = EXIT[row["result"]]
        row["seconds"] = round(ctx.clock() - started, 2)
        report.rows[name] = row
        _write_state(ctx, report)
        if report.code:
            break
    return report


def _show_progress():
    """-> a progress(done, total) that prints one line per tenth of the download, so a long one is visible."""
    last = [-1]

    def show(done, total):
        tenth = done * 10 // total
        if tenth != last[0]:
            last[0] = tenth
            print(f"preview: downloading the command line, {tenth * 10}%", file=sys.stderr)
    return show


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("action", choices=("run", "status"))
    parser.add_argument("--product-root")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--runtime-cache")
    parser.add_argument("--universal")
    parser.add_argument("--universal-docs", nargs="+", default=())
    parser.add_argument("--providers", nargs="+", default=("claude",))
    parser.add_argument("--git", default="git", help="the absolute git.exe Setup recorded (default: git on the PATH, for a hand run)")
    parser.add_argument("--ref", default="HEAD", help="the commit to install: Setup passes the clone's HEAD sha")
    parser.add_argument("--time-zone")
    parser.add_argument("--stage")
    parser.add_argument("--with-auth", action="store_true", help="also run auth and connect for the provider the chair runs on (default: Setup stops at host)")
    args = parser.parse_args(argv)
    try:
        if args.action == "status":
            base = os.environ.get("LOCALAPPDATA")
            print((pathlib.Path(base) / "TSaR" / "preview" / "state.json").read_text(encoding="utf-8") if base else "{}")
            return 0
        missing = [name for name in ("product_root", "runtime_cache", "universal") if not getattr(args, name)] or (not args.universal_docs and ["universal_docs"])
        if missing:
            raise Refusal(f"run needs --{missing[0].replace('_', '-')}")
        if args.git != "git" and not pathlib.Path(args.git).is_file():
            raise Refusal(f"--git {args.git} is not a file", f"the Setup envelope records the git it found; run Setup.exe again, and if it repeats {ISSUE}")
        ctx = Ctx(args.product_root, args.python, args.runtime_cache, args.universal, tuple(args.universal_docs), tuple(args.providers),
                  ref=args.ref, time_zone=args.time_zone, git=args.git)
    except (Refusal, OSError) as exc:
        print(f"preview: {exc}", file=sys.stderr)
        return 1
    ctx.progress = _show_progress()
    report = run(ctx, args.stage, args.with_auth)
    print(json.dumps({"code": report.code, "stages": report.rows}, sort_keys=True))
    return report.code


if __name__ == "__main__":
    raise SystemExit(main())
