"""G54 / orch#213: restart the Steward host from outside its own process tree, with a receipt that outlives it.

    python -m room.switchboard_restart launch        write the receipt and start the helper task; for a seat or an operator
    python -m room.switchboard_restart run --receipt-file <file>    the helper's job, started by the TSaRSwitchboardRestart task

`switchboard_task.ps1 -Action stop` ends the Steward task's whole process tree, so anything the host spawned to run `start` after it
died with it (the 10-27 outage, 16:54 to 22:20 ET). The helper is a Scheduler task of its own (tsar_launch.exe restart-switchboard), outside that tree,
the way a room's restart is (Project Canon §0.5). It reuses switchboard_ctl.Controller: stop with the RUNNING host's own script, then
ensure and start from the SELECTED version, so a restart lands the installed version; a stopped Steward takes the start path. A failure after
the stop makes one `start` attempt (the script's start re-enables the task first) and the receipt says whether it worked.

The receipt is %LOCALAPPDATA%\\TSaR\\switchboard\\restart.json: {op_id, state accepted|running|ok|failed, accepted_at, ts, old_boot_id,
boot_id, phase, error, restored, restore_error}. The one gate on a second restart is the Scheduler's: a helper still Running refuses it.
"""
import argparse
import json
import os
import pathlib
import tempfile
import time
import uuid

from . import switchboard_ctl as ctl

FLUSH_S = 3          # the helper waits this long before it stops anything: a margin for the 202 to leave, not a handshake
NAME = "restart.json"


class RestartError(RuntimeError):
    pass


class Busy(RestartError):
    pass


def receipt_path():
    return pathlib.Path(os.environ["LOCALAPPDATA"]) / "TSaR" / "switchboard" / NAME


def read_receipt():
    """The receipt, or None when there is none or it will not read (it outlives any one host)."""
    try:
        data = json.loads(receipt_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write(data):
    path = receipt_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix="restart-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
        for attempt in range(5):                   # a poller may hold the file open for a moment
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _step(op_id, expect=None, **fields):
    """Update the receipt only while it is still this operation's, and in a state of `expect` when given."""
    current = read_receipt()
    if not current or current.get("op_id") != op_id or (expect and current.get("state") not in expect):
        return False
    _write(dict(current, **fields, ts=time.time()))
    return True


def installed_version():
    """-> this process's installed version dir <app>\\<sha>; anything else (a checkout) is no runtime to restart."""
    version = pathlib.Path(__file__).resolve().parents[1]
    if not ctl.SHA.fullmatch(version.name):
        raise RestartError(f"{version} is not an installed version directory; a restart needs the installed runtime")
    return version


def launch(old_boot_id=None, version=None, runner=ctl._run):
    """Write an accepted receipt, then have the Scheduler start the helper; return once it is Running. -> {"op_id": ...}.
    Raises Busy while a helper is already running (nothing is written), RestartError/SwitchboardError otherwise."""
    version = pathlib.Path(version) if version else installed_version()
    script, root = version / "room" / ctl.SCRIPT, version.parent
    if runner(script, "helper_state", root).get("running"):         # before the receipt: a refused restart changes nothing
        raise Busy("the Steward restart helper is already running")
    op_id, now = uuid.uuid4().hex, time.time()
    _write({"op_id": op_id, "state": "accepted", "accepted_at": now, "ts": now, "old_boot_id": old_boot_id})
    try:
        runner(script, "launch_restart", root)
    except Exception as exc:
        _step(op_id, expect=("accepted",), state="failed", phase="not_started", error=str(exc)[-4000:])
        raise
    return {"op_id": op_id}


def _restore(controller, script, root):
    """After a failure past the stop: one `start` (it re-enables the task first). -> the receipt fields saying how it went."""
    try:
        controller.runner(script, "start", root)
    except ctl.SwitchboardError as exc:
        return {"restored": False, "restore_error": str(exc)[-1000:]}
    return {"restored": True}


def run(version=None, controller=None, sleep=time.sleep):
    """The helper's job, with every step on the receipt of the operation that launched it. -> the move's result dict."""
    receipt = read_receipt()
    if not receipt or receipt.get("state") != "accepted":
        raise RestartError("there is no accepted Steward restart to run")
    op_id = receipt["op_id"]
    sleep(FLUSH_S)
    if not _step(op_id, expect=("accepted",), state="running"):
        raise RestartError(f"restart {op_id} was superseded before it started")
    version = pathlib.Path(version) if version else installed_version()
    script, root, sha = version / "room" / ctl.SCRIPT, version.parent, version.name
    controller = controller or ctl.Controller(root)
    phase, extra = "preflight", {}
    try:
        plan = controller.preflight(version, sha, start_host=True, force=True)
        phase = "stop"
        controller.handover(plan)
        phase = "move"
        result = controller.move(plan, version, sha)
    except ctl.SwitchboardError as exc:
        if phase != "preflight":                 # past preflight the host may be stopped
            extra = _restore(controller, script, root)
        _step(op_id, expect=("running",), state="failed", phase=phase, error=str(exc)[-4000:], **extra)
        raise
    _step(op_id, expect=("running",), state="ok", boot_id=result["boot_id"], old_boot_id=plan["boot"] or receipt.get("old_boot_id"),
          code_ref=sha)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("launch", "run"))
    parser.add_argument("--receipt-file", help="run only: the receipt the launching task names")
    args = parser.parse_args(argv)
    if args.receipt_file and args.action != "run":
        parser.error("--receipt-file is for run")
    try:
        if args.action == "run":
            if not args.receipt_file or pathlib.Path(args.receipt_file) != receipt_path():
                parser.error("--receipt-file is not the Steward's restart.json")
            result = run()
        else:
            result = launch()
    except (RestartError, ctl.SwitchboardError) as exc:
        parser.exit(1, f"switchboard restart: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
