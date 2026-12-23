"""P21-63 / orch#60: room.install moves a RUNNING Steward (the switchboard) onto the version it just selected.

    Controller(root).preflight(version, sha, start_host)  -> a plan, read-only: nothing is published, flipped, stopped or started
    Controller(root).handover(plan)                      -> before publish and flip: a running HOST stops with its own script
    Controller(root).move(plan, version, sha)            -> stop (unless handed over), ensure, start from the target's script, verify

A stopped Steward stays stopped unless `start_host` (install --start-host, an explicit operator act) asks the target to ensure and
start its task. A Steward already on `sha` with the stable (exe) task action is left alone, a task still in the exact wscript form
is migrated to the exe by the target's `ensure`, and a target that predates the exe launcher (no room/launcher_src/TsarLaunch.cs)
is refused by name before anything changes. An occupied or unhealthy 8780 listener is a
named failure, never the stopped no-op. A running room.host (P23-2: health's `components` AND the listener's command line, never
one alone) is stopped by its OWN version's script before anything is published (plan r3 §2.2), so no version's script is asked to
stop a process it doesn't know, upgrade and rollback alike; both ports must then refuse and the task be idle. Failures after the
flip name the phase and the live state and do not undo the selection (room.install owns the pointer). The task scripts run the
way room_tasks runs its script; `runner`, `health` and `probe` are injectable so no test touches the real Steward.
"""
import functools
import json
import pathlib
import re
import subprocess
import time
import urllib.error
import urllib.request

from . import local_http, registry, room_tasks, switchboard_port

SERVICE = "tsar-switchboard"
LAUNCHER = "run_switchboard.vbs"
HELPER = "restart_switchboard.vbs"
SCRIPT = "switchboard_task.ps1"
EXE_SOURCE = "launcher_src/TsarLaunch.cs"      # install.EXE_SOURCE: a version with it has scripts that accept the exe task action (P49-24)
TIMEOUT_S = 180    # one whole script run: its start waits up to 120 s (switchboard_task.ps1 $startWaitSeconds) after up to 10 s for the task to idle
SHA = re.compile(r"[0-9a-f]{40}")
# After a hand-over's stop, the Steward's port must REFUSE within FREE_S, the ps1's own wait for 8780. Windows refuses a closed
# loopback port only after ~2 s (2.042 s measured, room:585490), so each probe gets PROBE_S, capped to the time left.
FREE_S, PROBE_S, PACE_S = 10.0, 5.0, 0.25


class SwitchboardError(RuntimeError):
    pass


class HealthTimeout(SwitchboardError):
    """The health call ran out of time: the port may hold this very switchboard, still binding before it serves (switchboard_task.ps1). A caller
    that must tell the product from a stranger (room.install's port step) reads this type, never the message."""


def _health(port=None):
    """-> the Steward's /api/health dict, or None when nothing listens. Anything else answering is a SwitchboardError (a timeout, the subclass
    HealthTimeout). No port means this process's switchboard port."""
    port = port or switchboard_port.PORT
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
            data = json.loads(response.read())
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            return None
        kind = HealthTimeout if isinstance(exc.reason, TimeoutError) else SwitchboardError
        raise kind(f"port {port} did not answer /api/health cleanly ({type(exc.reason).__name__}); not touching it") from None
    except (OSError, ValueError) as exc:
        kind = HealthTimeout if isinstance(exc, TimeoutError) else SwitchboardError
        raise kind(f"port {port} did not answer /api/health cleanly ({type(exc).__name__}); not touching it") from None
    if not isinstance(data, dict) or data.get("service") != SERVICE:
        raise SwitchboardError(f"port {port} is held by something that is not the switchboard")
    return data


def _run(script, action, root, port=None):
    """Run the task script's `action`; `-Port` names the switchboard's port (this process's, unless a caller that has just resolved the machine's
    ports names its own), because the script's own default is 8780."""
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
            "-Action", action, "-AppRoot", str(root), "-Port", str(port or switchboard_port.PORT)]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        raise SwitchboardError(f"{action}: the task script was killed after {TIMEOUT_S} s"
                               + ("; the host may still be starting" if action == "start" else "")) from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise SwitchboardError(f"{action}: {type(exc).__name__}") from None
    if done.returncode:
        raise SwitchboardError(f"{action}: {(done.stderr or done.stdout).strip()[-300:] or 'failed'}")
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise SwitchboardError(f"{action}: unreadable result {done.stdout[:200]!r}") from None


def _target(version, sha):
    version = pathlib.Path(version)
    if not (version / "room" / EXE_SOURCE).is_file() or not (version / "room" / SCRIPT).is_file():
        raise SwitchboardError(f"target {sha} predates the exe launcher (room/{EXE_SOURCE}); move it by hand")
    return version / "room" / SCRIPT


def _healthy(state):
    """The script's status for a running switchboard: refused by name unless it would let the stop through, before any flip."""
    if state.get("error") or not state.get("up"):        # the script already knows it would refuse the stop: say so before the flip
        raise SwitchboardError(f"the task script does not see a healthy switchboard on its port ({state.get('error') or 'not up'}); not touching it")
    shape = state.get("action_shape")
    if shape not in ("stable", "legacy", "old", "missing"):     # legacy: the exact wscript form, migrated to the exe by the target's ensure
        raise SwitchboardError(f"the TSaRSwitchboard task has an unrecognized action ({shape}); not replacing it")
    if shape == "missing":
        raise SwitchboardError("a switchboard answers on its port but the TSaRSwitchboard task does not exist; not touching it")
    return shape


def _components(up):
    """-> the read-back of a host's components for install's report: each one's state and boot id. A Steward with no runtime
    reports boot None, which is no claim that it booted."""
    return {name: {"state": c.get("state"), "boot_id": c.get("boot_id"), "reason": c.get("reason")}
            for name, c in (up.get("components") or {}).items() if isinstance(c, dict)}


class Controller:
    def __init__(self, root, runner=None, health=None, probe=local_http.identity, clock=time.monotonic, sleep=time.sleep, port=None):
        """`port` is the switchboard's: this process's unless the caller (room.install, which has just resolved the machine's ports) names it.
        The default runner and health read it from here, so one install uses one port from preflight to report."""
        self.port = port or switchboard_port.PORT
        self.root, self.probe = pathlib.Path(root), probe
        self.runner = runner or functools.partial(_run, port=self.port)
        self.health = health or functools.partial(_health, self.port)
        self.clock, self.sleep = clock, sleep

    def forms(self):
        """-> {label: form} for the Steward's task and restart helper and every registered room's task and restart helper, each form
        'exe' | 'wscript' | 'other' | 'missing', read-only, by THIS checkout's scripts (install's rollback gate runs before any
        version's script may be used). A missing registry is no rooms; any other unreadable answer is a SwitchboardError."""
        state = self.runner(pathlib.Path(__file__).with_name(SCRIPT), "status", self.root)
        out = {"Steward task": state.get("task_form"), "Steward restart helper": state.get("helper_form")}
        try:
            try:
                rows = list(registry.load().values())
            except registry.RegistryError:
                if pathlib.Path(registry.PATH).exists():
                    raise
                rows = []
            for room_id, row in room_tasks.action_forms(rows).items():
                out[f"{room_id} task"], out[f"{room_id} restart helper"] = row["run"], row["helper"]
        except (registry.RegistryError, room_tasks.RoomTaskError, OSError) as exc:
            raise SwitchboardError(f"the room tasks' action forms: {exc}") from None
        return out

    def preflight(self, version, sha, start_host=False, force=False):
        """-> {"mode": "untouched" | "start" | "current" | "move" | "handover", "from": version-or-None, "boot": id-or-None}, and
        for a handover the running host's own `script` and its Steward's `steward_port`. `force` (a restart) never answers "current".
        Raises SwitchboardError."""
        up = self.health()
        if up is None:                                   # a stopped Steward stays stopped unless the operator asked for a start
            if not start_host:
                return {"mode": "untouched", "from": None, "boot": None}
            _target(version, sha)
            return {"mode": "start", "from": None, "boot": None}
        script = _target(version, sha)
        host = up.get("components") is not None
        if host:                                         # only the running host's own version knows how to stop it
            current = str(up.get("version"))
            if not SHA.fullmatch(current) or not (self.root / current / "room" / SCRIPT).is_file():
                raise SwitchboardError(f"a Steward host runs {current!r}, whose task script is not installed here; not touching it")
            script = self.root / current / "room" / SCRIPT
        state = self.runner(script, "status", self.root)
        shape = _healthy(state)
        if host != (state.get("entry") == "host"):
            raise SwitchboardError(f"health {'reports' if host else 'reports no'} Steward components but the listener runs "
                                   f"room.{state.get('entry')}; not touching it")
        if up.get("version") == sha and shape == "stable" and not force:
            return {"mode": "current", "from": sha, "boot": up.get("boot_id")}
        if host:
            steward = up["components"].get("steward") or {}
            if not isinstance(steward.get("port"), int):
                raise SwitchboardError("the running host's health names no Steward port; not touching it")
            return {"mode": "handover", "from": up.get("version"), "boot": up.get("boot_id"), "script": str(script),
                    "steward_port": steward["port"]}
        return {"mode": "move", "from": up.get("version"), "boot": up.get("boot_id")}

    def handover(self, plan):
        """Before anything is published or selected: stop a running host with its OWN version's script, then require the
        switchboard's port and, within FREE_S, the Steward's to refuse (the script's stop already waited for the task to go
        idle, and for 8780 alone to clear). A failure
        selects nothing; the host may already be stopped, so the error says what is live and how to bring it back."""
        if plan["mode"] != "handover":
            return
        script, port = pathlib.Path(plan["script"]), plan["steward_port"]
        try:
            self.runner(script, "stop", self.root)
            if self.health() is not None:
                raise SwitchboardError(f"port {self.port} still answers after the stop")
            self._refuses(port)
        except SwitchboardError as exc:
            try:
                live = self.health()
                seen = f"running {live.get('version')}" if live else "stopped"
            except SwitchboardError as other:
                seen = f"unreadable ({other})"
            raise SwitchboardError(f"hand-over from {plan['from']} failed: {exc}; observed {seen}; nothing selected. "
                                   f"To bring it back: {script} -Action start -AppRoot {self.root}") from None

    def _refuses(self, port):
        """Return once `port` refuses a connection, the only proof nothing listens; raise if it hasn't within FREE_S. An answer,
        a timeout, a reset or a malformed reply is never free: it is retried every PACE_S, and at the deadline the last one
        is named by type (urllib's reason included), never its text."""
        deadline = self.clock() + FREE_S
        while True:
            try:
                if self.probe(port, min(PROBE_S, max(deadline - self.clock(), PACE_S))) is None:
                    return
                last = "still answers"
            except (OSError, ValueError) as exc:
                reason = getattr(exc, "reason", None)
                why = type(exc).__name__ + (f"/{type(reason).__name__}" if isinstance(reason, BaseException) else "")
                last = f"still held ({why})"
            if self.clock() >= deadline:
                raise SwitchboardError(f"port {port} {last} after the stop, {FREE_S:g} s on")
            self.sleep(PACE_S)

    def move(self, plan, version, sha):
        """-> the result dict for install's report. Verifies the sha, a new boot and the stable task action after the start, and
        reads a host's components back as they are (a Steward still starting is reported, never waited for)."""
        if plan["mode"] not in ("move", "handover", "start"):
            return {"action": "already current" if plan["mode"] == "current" else "not running", "to": sha, "from": plan["from"]}
        script, phase = pathlib.Path(version) / "room" / SCRIPT, "stop"
        phases = ("stop", "ensure", "start") if plan["mode"] == "move" else ("ensure", "start")    # a handover stopped already
        try:
            for phase in phases:
                self.runner(script, phase, self.root)
            phase, up, state = "verify", self.health(), self.runner(script, "status", self.root)
            if not up or up.get("version") != sha or up.get("boot_id") == plan["boot"] or state.get("action_shape") != "stable":
                raise SwitchboardError(f"after start: version {up and up.get('version')}, boot {up and up.get('boot_id')}, "
                                       f"task action {state.get('action_shape')}")
        except SwitchboardError as exc:
            try:
                live = self.health()
                seen = f"running {live.get('version')}" if live else "stopped"
            except SwitchboardError as other:
                seen = f"unreadable ({other})"
            stopped = "; the host was stopped by the hand-over" if plan["mode"] == "handover" else ""
            raise SwitchboardError(f"Steward move to {sha} failed at {phase}: {exc}{stopped}; observed {seen}") from None
        out = {"action": "started" if plan["mode"] == "start" else "moved", "to": sha, "from": plan["from"], "boot_id": up["boot_id"]}
        if up.get("components") is not None:
            out["components"] = _components(up)
        return out
