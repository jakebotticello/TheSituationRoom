"""P23-206 stage 2, S2.1 (lane T): what a Codex pane seat is launched with. Pure functions: nothing here starts a process, reads
a credential or writes a file. The adapter that uses them is S2.2; the plan is _scratch/engi13/p23206_stage2_plan_v2.md (section 8).

    launch_argv_tui   the TUI's argv: the room's own isolation (codex.room_overrides, shared with the app-server launch) plus the
                      room's hook on both approval events, with NO trust bypass and NO user-config or CODEX_HOME change (OC D1)
    child_env         the environment the child and its hooks run in: the chair's ROOM_* values ride here, never in argv
    check_child_interpreter
                      D2: the `python` a hook command names must resolve, in the child's own PATH, to the intended interpreter
    check_user_hooks  D1/M7 static half: every hook the user's or the workspace's config files would register, read as files BEFORE
                      any launch and returned by event and digest (never its command text). The owner's user hooks stay (OC 1250237, revw3
                      1250284): the room's three registrations sit in front and decide approvals; only a file the room cannot read
                      refuses the launch

🔴 Every refusal here is a launch refusal. A Codex hook that cannot run (a bad command, an untrusted registration) FAILS OPEN, so
the only safe place to find out is before the seat exists. What no pure function can show, and S2.2's measured launch must: that
the registered hooks actually run in the real child without the trust bypass (M7's launch half)."""
import hashlib
import json
import os
import shutil
import tomllib

from . import codex, hook_codex, hook_codex_session

SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
APPROVALS = ("untrusted", "on-failure", "on-request", "never")
# The app-server launch's features off, except `hooks`: the pane's whole approval gate is its hooks.
FEATURES_OFF = tuple(f for f in codex.FEATURES_OFF if f != "hooks")
HOOK_EVENTS = hook_codex.EVENTS                          # the approval events; SessionStart (the binding receipt) is registered beside them
SESSION_EVENT = hook_codex_session.EVENT
ENV_KEYS = (*codex.CHAIR_MCP_VARS, "ROOM_CHAIR_DIR")
USER_HOOK_FILES = ("hooks.json", "config.toml")          # under CODEX_HOME (default ~/.codex) and under <workspace>/.codex


class PaneError(codex.CodexError):
    """A pane launch the room refuses, by name."""


def _tables(python, script, session_script):
    """-> [(event, hook_table)] for the three registered events: the two approval events run `script`, SessionStart runs
    `session_script`. One place, so the pane's launch, the inspection's launch and the expected-hook check cannot drift."""
    pairs = [(e, script) for e in HOOK_EVENTS] + [(SESSION_EVENT, session_script)]
    try:
        return [(event, hook_codex.hook_table(python, path, event)) for event, path in pairs]
    except ValueError as e:
        raise PaneError(str(e)) from e


def _shared(model, python, script, session_script, present, guests):
    """The argv both launches share, after the executable and its own flags: `hooks` explicitly ON, the features off, the model, the
    user's notify program off, the three hooks, and the room's overrides."""
    if not isinstance(model, str) or not model.strip() or any(c < " " for c in model):
        raise PaneError("a pane seat launches with the model the room names, never one it inherits from a config file")
    argv = ["--enable", "hooks"]
    for f in FEATURES_OFF:
        argv += ["--disable", f]
    hooks = [x for event, table in _tables(python, script, session_script) for x in ("-c", f"hooks.{event}={table}")]
    return argv + ["-c", f"model={codex.toml_str(model)}", "-c", "notify=[]", *hooks, *codex.room_overrides(present, guests)]


def launch_argv_tui(manifest, workspace, model, sandbox, approval, python, script, session_script, present=None, guests=()):
    """The exact argv of one pane seat's `codex` TUI. `workspace` is an absolute path; `python` and each script form the hook command
    `python <script> <Event>` (hook_codex.hook_table refuses a part a shell would read differently, so a space refuses here). The
    flags are the shape stage 1 proved on codex 0.164.0 (--cd, --sandbox, --ask-for-approval, --disable, -c) minus
    --dangerously-bypass-hook-trust, with `--enable hooks` stated rather than left to a default."""
    if not os.path.isabs(workspace):
        raise PaneError(f"the pane's workspace must be an absolute path, got {workspace!r}")
    if sandbox not in SANDBOXES:
        raise PaneError(f"sandbox {sandbox!r} is not one of {SANDBOXES}")
    if approval not in APPROVALS:
        raise PaneError(f"approval {approval!r} is not one of {APPROVALS}")
    return [manifest["exe"], "--cd", workspace, "--sandbox", sandbox, "--ask-for-approval", approval,
            *_shared(model, python, script, session_script, present, guests)]


def inspect_argv(manifest, model, python, script, session_script, present=None, guests=()):
    """The step-1 app-server's argv (P23-206 S2.2 step-1 contract A): the pane's own features, model, hooks and overrides, so the
    inspection sees what the pane would, with `app-server --stdio` in place of the TUI's own flags."""
    return [manifest["exe"], "app-server", "--stdio", *_shared(model, python, script, session_script, present, guests)]


def registered(python, script, session_script):
    """-> {event: (matcher, command, timeoutSec)} read back out of the registered tables themselves, the one source of what the
    inspection must find."""
    out = {}
    for event, table in _tables(python, script, session_script):
        (spec,) = tomllib.loads("x=" + table)["x"]
        (hook,) = spec["hooks"]
        out[event] = (spec["matcher"], hook["command"], hook["timeout"])
    return out


# hooks/list names an event the way the app-server schema's HookEventName enum spells it, not the way the room registers it
# (`-c hooks.<Event>`, PascalCase). An explicit map, not a derivation: a registered event with no entry here raises KeyError.
LISTED = {"PreToolUse": "preToolUse", "PermissionRequest": "permissionRequest", "SessionStart": "sessionStart"}


def _listed(expected):
    """registered()'s {Event: ...} -> the same values keyed by the eventName hooks/list reports."""
    return {LISTED[event]: want for event, want in expected.items()}


def _safe(value):
    """A value fit to persist: a short string, a bool, an int or None; anything else is named by type only (a hook list from every
    layer is not trusted to hold only what the schema says)."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, str):
        return value[:300]
    return f"<{type(value).__name__}>"


def hook_record(hook, expected):
    """One hooks/list item -> the record that may be persisted: the schema's metadata, a sha256 of the command, and booleans for
    whether command, matcher and timeout equal the registered ones (`expected` is keyed by hooks/list's eventName: see _listed). The
    command STRING, and any field not named here, never leave this function (orch 1168324)."""
    hook = hook if isinstance(hook, dict) else {}
    command = hook.get("command")
    want = expected.get(hook.get("eventName"))
    digest = hook.get("currentHash")
    return {"event": _safe(hook.get("eventName")), "source": _safe(hook.get("source")), "sourcePath": _safe(hook.get("sourcePath")),
            "trust": _safe(hook.get("trustStatus")), "enabled": _safe(hook.get("enabled")), "managed": _safe(hook.get("isManaged")),
            "handler": _safe(hook.get("handlerType")), "pluginId": _safe(hook.get("pluginId")),
            "command_sha256": hashlib.sha256(command.encode("utf-8")).hexdigest() if isinstance(command, str) else None,
            "command_matches": bool(want) and command == want[1],
            "matcher_matches": bool(want) and hook.get("matcher") == want[0],
            "timeout_matches": bool(want) and hook.get("timeoutSec") == want[2],
            "currentHash16": digest[:16] if isinstance(digest, str) else None}


def _same_dir(a, b):
    return isinstance(a, str) and os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def check_hooks_list(response, workspace, expected):
    """The step-1 verdict on one hooks/list response (contract B). -> (records, problems): the persistable records of EVERY hook
    listed (so a STOP is still evidenced) and the reasons to stop, each built from record fields only. Empty problems = exactly one
    entry for `workspace`, no errors or warnings, exactly the three registered hooks from sessionFlags (each once), enabled, unmanaged,
    a plain command hook equal to what the room registered, and trusted (orch 1167616: untrusted, modified, managed and anything else
    stop). D1 (OC 1250237, revw3 1250284): a hook whose source is the user's own config is allowed beside them, listed in the records and
    never judged for trust or command; managed, plugin and every other source still stop. Nothing from the response is raised in a
    message, so no failure path carries a command. `expected` is registered()'s."""
    expected = _listed(expected)
    data = response.get("data") if isinstance(response, dict) else None
    entries = [e for e in data if isinstance(e, dict) and _same_dir(e.get("cwd"), workspace)] if isinstance(data, list) else []
    if len(entries) != 1:
        return [], [f"{len(entries)} entries answer for the workspace, not exactly 1"]
    entry = entries[0]
    problems = [f"{k}: {len(entry.get(k) or [])} reported" if isinstance(entry.get(k), list) else f"{k}: missing"
                for k in ("errors", "warnings") if entry.get(k) != []]
    hooks = entry.get("hooks")
    if not isinstance(hooks, list):
        return [], problems + ["the entry has no hooks list"]
    records = [hook_record(h, expected) for h in hooks]
    seen = sorted(str(r["event"]) for r in records if r["source"] == "sessionFlags")
    if seen != sorted(expected):
        problems.append(f"hooks listed for events {seen}, expected exactly {sorted(expected)}")
    for r in records:
        who = f"{r['event']} source={r['source']} trust={r['trust']}"
        if r["source"] == "sessionFlags":
            checks = ((r["enabled"] is not True, "not enabled"), (r["managed"] is not False, "managed"),
                      (r["handler"] != "command", "not a command hook"), (r["pluginId"] is not None, "from a plugin"),
                      (not r["command_matches"], "command is not the registered one"), (not r["matcher_matches"], "matcher differs"),
                      (not r["timeout_matches"], "timeout differs"), (r["trust"] != "trusted", "not trusted"))
        elif r["source"] == "user":
            checks = ((r["managed"] is not False, "managed"), (r["pluginId"] is not None, "from a plugin"))
        else:
            checks = ((True, "not from sessionFlags or the user's own config"),)
        problems += [f"{who}: {why}" for bad, why in checks if bad]
    return records, problems


def child_env(base, origin, room_id, chair, token, chair_dir):
    """`base` with the chair's ROOM_* set: what the room's MCP shim forwards by name and what every hook reads. An empty value
    refuses (a hook with no token would be denied at its first call). CODEX_HOME is neither set nor cleared."""
    values = dict(zip(ENV_KEYS, (origin, room_id, chair, token, None if chair_dir is None else str(chair_dir))))
    empty = [k for k, v in values.items() if not isinstance(v, str) or not v.strip()]
    if empty:
        raise PaneError(f"the pane's environment has no value for {', '.join(empty)}")
    return {**base, **values}


def check_child_interpreter(python, env, intended):
    """D2. The hook command names `python` bare, and the child's shell resolves it from the child's own PATH. It must be `intended`
    (the room's interpreter): resolve it the way that PATH would (shutil.which, PATHEXT included) and require the same file. A name
    that is not found, or is another interpreter (a Store alias stub, another install), refuses the launch. -> the resolved path."""
    found = shutil.which(python, path=env.get("PATH") or "")
    if not found:
        raise PaneError(f"{python!r} is not on the pane child's PATH, so its hook command would fail (and a failed hook fails open)")
    try:
        same = os.path.samefile(found, intended)
    except OSError as e:
        raise PaneError(f"cannot compare {python!r} ({found}) with the room's interpreter {intended}: {type(e).__name__}") from e
    if not same:
        raise PaneError(f"{python!r} resolves to {found} on the pane child's PATH, not the room's interpreter {intended}")
    return found


def entry_digest(entry):
    """sha256 of one hook entry's canonical JSON: the identity an allowed user hook is named by, so a changed entry is a new one."""
    return hashlib.sha256(json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def _hook_entries(source, hooks):
    """-> [(event, entry)] from a `hooks` table shaped {event: [{matcher?, hooks: [entry, ...]}, ...]}; any other shape raises."""
    out = []
    if hooks in (None, {}, []):
        return out
    if not isinstance(hooks, dict):
        raise PaneError(f"{source}: its hooks section is not a table, so the room cannot tell what it would run")
    for event, groups in hooks.items():
        if event == "state":      # Codex's own trust table (enabled, trusted_hash: HookStateToml in its config schema), never a hook
            continue
        if not isinstance(groups, list) or not all(isinstance(g, dict) and isinstance(g.get("hooks"), list) for g in groups):
            raise PaneError(f"{source}: hooks.{event} is not a list of matcher groups, so the room cannot tell what it would run")
        out += [(event, e) for g in groups for e in g["hooks"]]
    return out


def check_user_hooks(env, workspace):
    """D1, M7's static half: read, never change, the hooks the user's CODEX_HOME and the workspace's .codex would register
    (hooks.json and config.toml in each). -> [(file, event, digest)], one per user entry: evidence for the launch's echo, never the
    command text. A user hook no longer refuses the launch (OC 1250237, revw3 1250284, superseding OC 1150305): Codex panes keep
    the owner's own hooks, and the room's three registrations, checked trusted by the hooks/list preflight (check_hooks_list), govern
    approval. A file that is absent has none; one that cannot be read or parsed, or whose hooks section has a shape the room cannot
    read, still refuses (the room will not start a seat on a config it cannot read).
    Not covered, so M7 must establish them before the first hook runs: plugin, managed and requirements hooks, and any other layer."""
    home = env.get("CODEX_HOME") or os.path.join(env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~"), ".codex")
    found = []
    for base in (home, os.path.join(workspace, ".codex")):
        for name in USER_HOOK_FILES:
            path = os.path.join(base, name)
            try:
                with open(path, "rb") as fh:
                    data = json.load(fh) if name.endswith(".json") else tomllib.load(fh)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as e:                       # tomllib.TOMLDecodeError is a ValueError
                raise PaneError(f"{path} cannot be checked ({type(e).__name__}): the room will not start a Codex seat on a config "
                                "it cannot read") from e
            found += [(path, event, entry_digest(entry))
                      for event, entry in _hook_entries(path, data.get("hooks") if isinstance(data, dict) else None)]
    return found
