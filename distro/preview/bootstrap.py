"""distro.preview.bootstrap: the friends-preview setup as a library of probe-then-act stages, with a thin CLI.

    python -m distro.preview.bootstrap run --product-root <clone> --python <exe> --runtime-cache <dir> --universal <dir>
        --universal-docs A.md B.md --providers claude [codex] [--ref main] [--time-zone <IANA>] [--oc-vendor claude] [--with-auth] [--stage NAME]
    python -m distro.preview.bootstrap status

Every stage first PROBES the machine's actual state (the installed ref, the seeded files, a listener, the vendor CLI's own status) and skips when
the state is already what it wants, acts when it is absent, and refuses by name, changing nothing, when something else is there. No stage keys on a
stored pid, an old environment variable or its own earlier record: the state file is a report for the person and the Desk, never an input.

The default stages, in order: check (conflicts first), deps (the envelope's job; probes only), seed (room.init --preview), install (room.install with
the explicit offline cache), host (the switchboard answers and the bundled room is seeded, paused). Setup stops there, exits 0 and opens the frame:
the vendor's install, sign-in, pin and the automatic start of the one chair (seeded auto_start) belong to the app. auth and connect for the provider
the chair runs on (the vendor CLI's own signed-in status with a bounded wait for the person, then room.vendor_mcp) run only on `--with-auth` or an
explicit `--stage`, for a hand run or the Desk's diagnosis; they are preceded by cli, the provider's pinned CLI install (room.preview_setup.install_step,
whose recorded exe is the only one probe and sign-in run). `providers` is the set the person selected; `oc_vendor` is the one the single chair runs on.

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
HOST_PORT, STEWARD_PORT = 8780, 8781
EXIT = {"done": 0, "refused": 1, "failed": 2, "waiting": 3}
from room.preview_setup import Failed, Refusal, Waiting, install_step, probe, read_seed, run_command, start_login, vendor_exe      # the functions the Switchboard shares, in the payload  # noqa: F401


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
    oc_vendor: str = None
    ref: str = "main"
    time_zone: str = None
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

    def __post_init__(self):
        if self.local is None:
            base = os.environ.get("LOCALAPPDATA")
            if not base:
                raise Refusal("LOCALAPPDATA is not set", "run this from the person's own Windows account")
            self.local = pathlib.Path(base) / "TSaR"
        if not self.providers or any(p not in ("claude", "codex") for p in self.providers) or len(set(self.providers)) != len(self.providers):
            raise Refusal(f"providers {list(self.providers)} must be one or both of claude, codex", "choose Claude, Codex or both")
        self.oc_vendor = self.oc_vendor or self.providers[0]
        if self.oc_vendor not in self.providers:
            raise Refusal(f"the sample chair's vendor {self.oc_vendor} is not among the selected providers {list(self.providers)}", "name one selected provider")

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
            raise Refusal(f"{path} will not read ({type(exc).__name__})", "do not delete it; show the Desk") from None


def installed_ref(ctx):
    """-> the ref room.install has selected (None when none), by asking room.install itself."""
    code, text = ctx.runner([ctx.python, "-m", "room.install", "--status"], cwd=ctx.product_root)
    try:
        current = json.loads(text.splitlines()[-1])["current"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise Failed(f"room.install --status gave no readable answer (exit {code})", "run again; if it repeats show the Desk") from None
    if current.get("error"):
        raise Refusal(f"the installed version is unusable: {current['error']}", "do not change it; show the Desk")
    return current.get("ref")


def wanted_ref(ctx):
    code, text = ctx.runner(["git", "-C", ctx.product_root, "rev-parse", ctx.ref])
    sha = text.strip()
    if code or len(sha) != 40:
        raise Refusal(f"{ctx.ref} does not resolve to a commit in {ctx.product_root}", "the package is incomplete; reinstall from the download")
    return sha


# --- stages: each is (probe, act). probe -> "done" (nothing to do) | "todo"; it raises Refusal for a conflict. ---

def check_probe(ctx):
    ref = installed_ref(ctx)
    if ref is None and any(ctx.listening(port) for port in (HOST_PORT, STEWARD_PORT)):
        raise Refusal(f"port {HOST_PORT} or {STEWARD_PORT} is held and TSaR is not installed here", "close the program holding it, then run setup again")
    if ref is not None and ref != wanted_ref(ctx):
        raise Refusal(f"another TSaR version ({ref[:8]}) is already installed", "setup does not replace it")
    return "done"


def deps_probe(ctx):
    for name in (ctx.python, "git"):
        if not (pathlib.Path(name).is_file() or ctx.runner(["where.exe", name])[0] == 0):
            raise Refusal(f"{name} is not available", "the Setup envelope supplies it; this library only checks")
    return "done"


def seed_probe(ctx):
    config, trigger = ctx.json_file(ctx.machine("config.json")), ctx.json_file(ctx.machine("bundled_room.json"))
    if config is None and trigger is None:
        return "todo"
    if config is None or trigger is None:
        raise Refusal("the machine is partly seeded", "do not delete anything; show the Desk")
    if os.path.normcase(config.get("product_root", "")) != os.path.normcase(ctx.product_root) \
            or (trigger.get("roster"), trigger.get("preference"), trigger.get("first")) != ([], ctx.preference, ctx.oc_vendor):
        raise Refusal("this machine was seeded for something else", "setup never overwrites it; a different provider choice is a reseed")
    return "done"


def seed_act(ctx):
    argv = [ctx.python, "-m", "room.init", "--universal", ctx.universal, "--universal-docs", *ctx.universal_docs, "--product-root", ctx.product_root,
            "--preview", "--provider", ctx.preference, "--first", ctx.oc_vendor]
    code, text = ctx.runner(argv + (["--time-zone", ctx.time_zone] if ctx.time_zone else []), cwd=ctx.product_root)
    if code:
        raise Refusal(f"room.init refused: {text[-300:]}", "setup stopped before changing anything else")


def install_probe(ctx):
    return "done" if installed_ref(ctx) == wanted_ref(ctx) else "todo"


def install_act(ctx):
    code, text = ctx.runner([ctx.python, "-m", "room.install", ctx.ref, "--runtime-cache", ctx.runtime_cache, "--start-host"], cwd=ctx.product_root)
    if code:
        raise Failed(f"room.install did not select a version (exit {code}): {text[-300:]}", "the previous version is untouched; run setup again")


def host_probe(ctx):
    deadline = ctx.clock() + ctx.host_wait_s
    while True:
        trigger = ctx.json_file(ctx.machine("bundled_room.json")) or {}
        if trigger.get("state") == "failed":
            raise Refusal(f"the sample room was not registered: {trigger.get('reason')}", "show the Desk; never edit that file")
        if ctx.listening(HOST_PORT) and trigger.get("state") == "seeded":
            return "done"
        if ctx.clock() >= deadline:
            raise Failed(f"the switchboard did not come up with the sample room within {ctx.host_wait_s:.0f}s", "run setup again")
        ctx.sleep(ctx.poll_s)


def _noop(ctx):
    return None


def cli_probe(ctx, provider):
    return "done" if vendor_exe(provider, ctx.local) else "todo"


def cli_act(ctx, provider):
    """The provider's CLI at its pinned version, for a hand run or the Desk's diagnosis; the app calls the same install_step itself."""
    ctx.install(provider, ctx)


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
    code, text = ctx.runner([ctx.python, "-m", "room.vendor_mcp", f"--{provider}", "--signed-in"], cwd=ctx.product_root)
    try:
        outcome = json.loads(text.splitlines()[-1])[provider]
    except (ValueError, KeyError, IndexError):
        raise Failed(f"room.vendor_mcp gave no readable answer (exit {code})", "run setup again") from None
    if code or outcome.startswith("refused"):
        raise Refusal(f"{provider}: {outcome}", "nothing was overwritten; show the Desk")


def stages(ctx, auth=False):
    """-> [(name, probe, act)] for this run: check, deps, seed, install, host, and with `auth` the auth and connect of the one provider the sample
    chair runs on (a second selected provider is the app's to guide after first value, never forced here)."""
    out = [("check", check_probe, _noop), ("deps", deps_probe, _noop), ("seed", seed_probe, seed_act), ("install", install_probe, install_act),
           ("host", host_probe, _noop)]
    if auth:
        provider = ctx.oc_vendor
        out += [(f"cli:{provider}", lambda c: cli_probe(c, provider), lambda c: cli_act(c, provider)),
                (f"auth:{provider}", lambda c: auth_probe(c, provider), lambda c: auth_act(c, provider)),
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
                act(ctx)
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
    parser.add_argument("--oc-vendor")
    parser.add_argument("--ref", default="main")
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
        ctx = Ctx(args.product_root, args.python, args.runtime_cache, args.universal, tuple(args.universal_docs), tuple(args.providers),
                  args.oc_vendor, args.ref, args.time_zone)
    except (Refusal, OSError) as exc:
        print(f"preview: {exc}", file=sys.stderr)
        return 1
    ctx.progress = _show_progress()
    report = run(ctx, args.stage, args.with_auth)
    print(json.dumps({"code": report.code, "stages": report.rows}, sort_keys=True))
    return report.code


if __name__ == "__main__":
    raise SystemExit(main())
