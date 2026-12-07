"""P23-206 stage 2, S2.2 step 1: inspect the hooks a pane seat's Codex would run, BEFORE any hook can. The contract is
_scratch/engi13/p23206_s22_step1.md (a62027d3), PLAN YES revw3 1169978, routes YES orch 1167198/1167616/1167869/1168324.

One app-server (codex_pane.inspect_argv), one `hooks/list` request for exactly the scratch workspace, no thread and no model call. What it
may keep (orch 1168324): the response stays in memory; the receipt holds only metadata, a sha256 of each command, booleans, and for each
stdout and stderr line its byte length and sha256 (a stdout line also its kind and, for a notification or request, the method NAME). No
path in this module formats a command, a payload or a stderr line into a message, a file or an exception, errors and timeouts included.

PASS needs every one of: the pass rule of codex_pane.check_hooks_list; no stdout line after initialize but the two responses (a
notification, a server request, a non-JSON line or a third response each stops it); no child process of the app-server at the sample,
and a child query that did not fail; the exe at the manifest's sha256, checked before any process starts; the tripwire files absent (a
hook that ran leaves one: the approval hook's ROOM_HOOK_LOG line, the receipt
hook's codex_session.json); and the six primary stat targets unchanged. UNPROVED, and stated so in the receipt: that hooks/list runs no
hook (the tripwires and the child sample are evidence, not proof) and that it writes no trust (the stat check excludes the sqlite/WAL
contents and directory descendants). This module launches nothing by itself: run() is called from main() under the step's own VAL
grant and orch's GO.
"""
import hashlib
import json
import os
import subprocess
import sys
import time

from . import codex, codex_pane

PRIMARY = ("config.toml", "hooks.json", "hooks", "rules", "version.json")        # under CODEX_HOME, stat only
REPORT_ONLY = ("state_5.sqlite", "state_5.sqlite-wal")
LIST_TIMEOUT_S = 30
UNPROVED = ("hooks/list runs no hook: tripwires and the child sample are evidence only",
            "hooks/list writes no trust: the stat check excludes sqlite/WAL contents and directory descendants")


def _stat(path):
    try:
        st = os.stat(path)
    except OSError:
        return {"exists": False}
    return {"exists": True, "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def stat_snapshot(home, workspace):
    """os.stat only (existence, size, mtime) of the named paths. Nothing is opened, listed or walked."""
    snap = {name: _stat(os.path.join(home, name)) for name in PRIMARY + REPORT_ONLY}
    snap["W/.codex"] = _stat(os.path.join(workspace, ".codex"))
    return snap


def stat_changes(before, after):
    """-> (primary, report_only): the names whose stat moved. A primary change is a STOP; a report-only one is reported."""
    moved = [k for k in before if before[k] != after.get(k)]
    return [k for k in moved if k not in REPORT_ONLY], [k for k in moved if k in REPORT_ONLY]


def tripwires(evidence):
    """-> the tripwire files that exist: the approval hook's log line, and anything in the receipt hook's directory."""
    hits = [n for n in ("hooklog.jsonl",) if os.path.exists(os.path.join(evidence, n))]
    chair = os.path.join(evidence, "chairdir")
    return hits + [f"chairdir/{n}" for n in sorted(os.listdir(chair))] if os.path.isdir(chair) else hits


def child_names(pid):
    """Names of the app-server's child processes (CIM ParentProcessId; evidence only, a sample). A query that fails raises
    (CalledProcessError), so the step stops instead of reading an empty answer as "no children"."""
    cmd = f"Get-CimInstance Win32_Process -Filter 'ParentProcessId={int(pid)}' | ForEach-Object {{ $_.Name }}"
    done = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=30, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return [n for n in done.stdout.split() if n]


def line_meta(line):
    """One stdout line as the receipt may keep it: its byte length, its sha256, and its kind (a response's outcome, a method NAME cut
    to 100, or nonjson/other). Never the line, a param or a result."""
    meta = {"bytes": len(line), "sha256": hashlib.sha256(line).hexdigest()}
    try:
        msg = json.loads(line)
    except ValueError:
        return dict(meta, kind="nonjson")
    if not isinstance(msg, dict):
        return dict(meta, kind="other")
    if "method" in msg:
        return dict(meta, kind="request" if "id" in msg else "notification", method=str(msg["method"])[:100])
    if "id" in msg:
        return dict(meta, kind="response", outcome="error" if "error" in msg else "result")
    return dict(meta, kind="other")


class InspectRpc(codex.Rpc):
    """The inspection's own Rpc: every stdout line and every stderr line is measured (line_meta; length and sha256) as it is read, with
    nothing kept raw. The shared Rpc is unchanged. The lists are set before the reader threads start."""

    def __init__(self, *args, **kw):
        self.out_lines, self.err_lines = [], []
        super().__init__(*args, **kw)

    def _lines(self):
        for line in super()._lines():
            self.out_lines.append(line_meta(line))
            yield line

    def _drain(self):
        for line in iter(self.proc.stderr.readline, b""):
            self.err_lines.append({"bytes": len(line), "sha256": hashlib.sha256(line).hexdigest()})


def _decline(method, params):
    raise codex.CodexError(f"{method}: the inspection answers no server request")


def run(manifest, workspace, evidence, home, model, python, script, session_script, present=None, guests=(),
        rpc_factory=InspectRpc, children_of=child_names, snapshot=stat_snapshot, clock=time.time):
    """The step. -> the receipt dict (also written to <evidence>/step1_receipt.json): `pass` is True only when nothing above stops it."""
    expected = codex_pane.registered(python, script, session_script)
    argv = codex_pane.inspect_argv(manifest, model, python, script, session_script, present, guests)
    chair_dir = os.path.join(evidence, "chairdir")
    os.makedirs(chair_dir, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
    env.update(ROOM_HOOK_LOG=os.path.join(evidence, "hooklog.jsonl"), ROOM_CHAIR_DIR=chair_dir)
    receipt = {"started": clock(), "argv_sha256": hashlib.sha256(json.dumps(argv).encode("utf-8")).hexdigest(), "unproved": list(UNPROVED),
               "exe_sha256_ok": codex.sha256_file(manifest["exe"]).upper() == manifest["exe_sha256"].upper(), "records": [], "problems": [],
               "notifications": [], "children": [], "evidence_before": tripwires(evidence)}
    before = snapshot(home, workspace)
    notified, rpc = [], None
    try:
        if not receipt["exe_sha256_ok"]:
            raise codex.CodexError("the codex exe does not match the manifest sha256")      # refused before any process starts
        rpc = rpc_factory(argv, env, workspace, lambda method, params: notified.append(str(method)[:100]), _decline)
        rpc.request("initialize", {"clientInfo": {"name": "tsar-room", "title": "TSaR Room", "version": "phase3"},
                                   "capabilities": {"experimentalApi": True, "requestAttestation": False,
                                                    "mcpServerOpenaiFormElicitation": False, "optOutNotificationMethods": None,
                                                    "extensions": {}}}, timeout=codex.INIT_TIMEOUT_S)
        response = rpc.request("hooks/list", {"cwds": [workspace]}, timeout=LIST_TIMEOUT_S)
        receipt["records"], receipt["problems"] = codex_pane.check_hooks_list(response, workspace, expected)
        receipt["children"] = children_of(rpc.proc.pid)
    except (codex.CodexError, OSError, subprocess.SubprocessError) as e:      # the TYPE only: a message can carry stderr text
        receipt["problems"].append(f"the inspection could not finish: {type(e).__name__}")
    finally:
        if rpc is not None:
            receipt["exit_code"] = rpc.proc.poll()
            rpc.close()                      # the readers are joined here, so the line lists below are as complete as they get
            receipt["stdout"] = list(rpc.out_lines)
            receipt["stderr"] = {"lines": len(rpc.err_lines), "bytes": sum(e["bytes"] for e in rpc.err_lines),
                                 "sha256": [e["sha256"] for e in rpc.err_lines]}
    receipt["notifications"] = notified
    answers = [m for m in receipt.get("stdout", []) if m["kind"] == "response"]
    receipt["problems"] += [f"stdout line {m['kind']}" for m in receipt.get("stdout", []) if m["kind"] not in ("response", "notification")]
    receipt["problems"] += [f"{len(answers)} stdout responses, expected 2 (initialize and hooks/list)"] if len(answers) > 2 else []
    receipt["tripwires"] = tripwires(evidence)
    receipt["stat_primary_changed"], receipt["stat_report_only_changed"] = stat_changes(before, snapshot(home, workspace))
    receipt["problems"] += [f"notification {m}" for m in notified] + [f"child process {n}" for n in receipt["children"]]
    receipt["problems"] += [f"tripwire {t}" for t in receipt["tripwires"]] + [f"stat changed {k}" for k in receipt["stat_primary_changed"]]
    receipt["problems"] += [] if receipt["exe_sha256_ok"] else ["the codex exe does not match the manifest sha256"]
    receipt["pass"], receipt["ended"] = not receipt["problems"], clock()
    with open(os.path.join(evidence, "step1_receipt.json"), "w", encoding="utf-8") as fh:
        json.dump(receipt, fh, indent=1)
    return receipt


def main(argv=None):
    """python -m room.codex_inspect <workspace> <evidence dir> <model> <python> <script> <session script> -> 0 PASS, 1 STOP."""
    a = (sys.argv if argv is None else argv)[1:]
    if len(a) != 6:
        print("usage: codex_inspect <workspace> <evidence dir> <model> <python> <script> <session script>", file=sys.stderr)
        return 2
    workspace, evidence, model, python, script, session_script = a
    home = os.environ.get("CODEX_HOME") or os.path.join(os.environ.get("USERPROFILE") or os.path.expanduser("~"), ".codex")
    receipt = run(codex.MANIFEST, workspace, evidence, home, model, python, script, session_script)
    print("PASS" if receipt["pass"] else "STOP: " + "; ".join(receipt["problems"]))
    return 0 if receipt["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
