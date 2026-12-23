"""codex_spawn.py v1.1: launch ONE Codex pane seat under the room's shim. One function, `spawn_pane(spec) -> echo`.

    echo = spawn_pane({"chair": "engi99", "generation": 1, "workspace": ..., "model": ..., "sandbox": "read-only", "approval": "on-request",
                       "origin": "http://127.0.0.1:<port>", "room_id": ..., "token": ..., "python": "python", "script": ..., "session_script": ...})

The sibling of spawn.spawn_chair for a Codex TUI, built from landed pieces: codex_pane (the TUI's argv, the child's environment, the
interpreter and user-hook checks), spawn.shim_command (the shim's own launch command) and the shim's report handshake. What it adds is
the order and the refusals. 🔴 NO SEAT CALLS THIS AGAINST A REAL CODEX: a launch is a room-granted step (VAL/OC, one named command).

· HEADLESS ONLY. The shim runs with no window; `terminal: true` refuses by name. A Windows Terminal tab takes the existing Terminal's
  environment, not this launch's, and nothing here has measured that.
· The child's whole environment rides `Popen(env=)` into the shim, which hands it on to Codex (shim.py: pty.spawn with no env is the
  parent's). The chair's ROOM_* values, the token included, are in that process environment and nowhere else: not argv, not the shim's
  report, not the feed, not this echo, not a file. Every ROOM_* the daemon itself carries is stripped first, so a pane never inherits
  the daemon's identity.
· Before anything is started, in this order: the spec, the Codex exe's sha256 pin, the user hooks (read as files; returned by event and
  digest for the echo, never refused for existing: D1, OC 1250237), the child's `python` against the room's interpreter (D2), the
  environment. Any refusal is a SpawnError with nothing launched.
· Freshness for the adapter's binding (v2 section 8.1): `t_launch` is taken FIRST, any old shim.json and codex_session.json are deleted
  from the generation dir, and the echo carries `t_launch`. The shim writes its report's started_at AFTER the child exists, so it is
  no cutoff.
Binding (the SessionStart receipt), readiness and typing are the adapter's (S2.2b), not here.
"""
import os
import pathlib
import secrets
import sys
import time

from . import api_keys, auth_mode, codex, codex_pane, hook_codex_session, spawn
from .spawn import SpawnError
from .writes import stamp

SPEC_KEYS = ("chair", "generation", "workspace", "model", "sandbox", "approval", "origin", "room_id", "token", "python", "script",
             "session_script", "terminal")


def validate(spec):
    """The spec, checked; every refusal names the key and what was wrong with it. The token is never in a message."""
    if not isinstance(spec, dict):
        raise SpawnError("a Codex pane spawn spec must be a JSON object")
    unknown = sorted(set(spec) - set(SPEC_KEYS))
    if unknown:
        raise SpawnError(f"a Codex pane spawn does not handle {unknown}; it accepts {list(SPEC_KEYS)}")
    if spec.get("terminal"):
        raise SpawnError("a Codex pane has no Windows Terminal route yet: the tab's environment is the existing Terminal's, not this "
                         "launch's, so the chair's ROOM_* values would not reach it (headless only)")
    chair = spec.get("chair")
    if not isinstance(chair, str) or not spawn.TOKEN_RE.fullmatch(chair):
        raise SpawnError(f"chair must be a token like engi1, got {chair!r}")
    g = spec.get("generation")
    if type(g) is not int or g < 1:
        raise SpawnError(f"generation must be an integer >= 1 (a pane's files live in its generation's own dir), got {g!r}")
    ws = spec.get("workspace")
    if not isinstance(ws, str) or not os.path.isabs(ws):
        raise SpawnError(f"workspace must be an absolute path, got {ws!r}")
    model = spec.get("model")
    if not isinstance(model, str) or not spawn.MODEL_RE.fullmatch(model):
        raise SpawnError(f"model must be the chair's model id (the room names it; a launch never inherits one), got {model!r}")
    for key, allowed in (("sandbox", codex_pane.SANDBOXES), ("approval", codex_pane.APPROVALS)):
        if spec.get(key) not in allowed:
            raise SpawnError(f"{key} must be one of {list(allowed)}, got {spec.get(key)!r}")
    if not isinstance(spec.get("origin"), str) or not spawn._loopback(spec["origin"]):
        raise SpawnError(f"origin must be http://127.0.0.1:<port>, got {spec.get('origin')!r}")
    for key in ("room_id", "token", "python", "script", "session_script"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise SpawnError(f"{key} must be a non-empty string" + (" (its value is never shown)" if key == "token" else f", got {spec.get(key)!r}"))
    return spec


def spawn_pane(spec, *, launch=None, chairs=None, base_env=None, intended_python=None, manifest=codex.MANIFEST,
               check_binary=codex.check_binary, report_timeout=spawn.REPORT_TIMEOUT, reap_grace=spawn.REAP_GRACE_S,
               reap_stop=None, clock=time.time):
    """Launch one Codex pane seat. -> the echo; raises SpawnError, never returns a partial success. Keyword arguments exist for tests:
    `launch(argv, env)` replaces the real process launch (it must come with its own `chairs=` root, as in spawn_chair: on the real one it
    would rotate a live chair's inject.key), `base_env` is the environment the child's is built from, `intended_python` the room's
    interpreter the child's `python` must resolve to."""
    t_launch = clock()
    validate(spec)
    try:
        billing, _ = auth_mode.ModeStore().for_launch("codex", {}, unsupported="Codex TUI")
    except (auth_mode.ModeError, api_keys.KeyStoreError) as e:
        raise SpawnError(str(e)) from None
    if launch is not None:
        root = pathlib.Path(chairs).resolve() if chairs else None
        if root is None or root == spawn.CHAIRS.resolve():
            raise SpawnError("a stubbed launch must pass its own chairs= root: on the real one it would rotate a live chair's inject.key")
        if root not in pathlib.Path(spec["workspace"]).resolve().parents:
            raise SpawnError(f"a stubbed launch keeps its workspace under its own root {root}, not {spec['workspace']}")
    chair, generation, workspace = spec["chair"], spec["generation"], pathlib.Path(spec["workspace"])
    rkey = spawn.key(chair, generation)
    cdir = pathlib.Path(chairs or spawn.CHAIRS) / chair / f"g{generation}"
    try:
        check_binary(manifest)
        base = {k: v for k, v in (os.environ if base_env is None else base_env).items() if not k.startswith("ROOM_")}
        user_hooks = codex_pane.check_user_hooks(base, str(workspace))
        codex_pane.check_child_interpreter(spec["python"], base, intended_python or sys.executable)
        env = codex_pane.child_env(base, spec["origin"], spec["room_id"], chair, spec["token"], cdir)
        vendor = codex_pane.launch_argv_tui(manifest, str(workspace), spec["model"], spec["sandbox"], spec["approval"], spec["python"],
                                            spec["script"], spec["session_script"])
    except codex.CodexError as e:                       # PaneError is one; the message names keys and paths, never a value
        raise SpawnError(str(e)) from e
    workspace.mkdir(parents=True, exist_ok=True)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "inject.key").write_text(secrets.token_hex(32), encoding="ascii")        # fresh per spawn: an earlier pane can never be driven by this one
    report_path, err_path = cdir / "shim.json", cdir / "shim.err"
    for stale in (report_path, cdir / hook_codex_session.RECEIPT):
        stale.unlink(missing_ok=True)
    nonce = secrets.token_hex(8)
    argv = spawn.shim_command(chair, cdir, workspace, vendor, nonce, sys.executable, rkey, headless=True, room=spec["room_id"])
    echo = {"chair": chair, "vendor": "codex", "lane": "T", "action": "spawn", "model": spec["model"], "argv": argv, "headless": True,
            "workspace": str(workspace), "generation": generation, "sandbox": spec["sandbox"], "approval": spec["approval"],
            "t_launch": t_launch, "at": stamp(), "pid": None, "child_pid": None, "auth_mode": billing,
            "user_hooks": [{"file": path, "event": event, "digest16": digest[:16]} for path, event, digest in user_hooks]}
    try:
        (launch or (lambda a, e: spawn._launch_headless(a, err_path, e)))(argv, env)
    except OSError as e:
        raise SpawnError(f"could not start the shim: {e}", echo) from e
    report = spawn.wait_report(report_path, nonce, report_timeout)
    if report is None:
        spawn.reap_late(report_path, nonce, rkey, generation, cdir, reap_grace, reap_stop)
        raise SpawnError(f"the shim was launched but never reported in within {report_timeout:g}s; see {err_path}", echo)
    if report.get("error"):
        raise SpawnError(f"the shim failed before its vendor ran: {report['error']}", echo)
    if report.get("exit_code") is not None:
        raise SpawnError(f"the vendor exited at once with code {report['exit_code']}", echo)
    echo.update(pid=report["shim_pid"], child_pid=report["child_pid"], runtime=spawn._runtime(report, rkey, generation, cdir))
    return echo
