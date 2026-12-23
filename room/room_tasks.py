"""Manage one registered room's Windows Scheduled Task and listener."""
import contextlib
import json
import os
import pathlib
import subprocess
import argparse
import re
import tempfile
import threading
import time
import uuid

from . import coderef, parked, registry


SCRIPT = pathlib.Path(__file__).resolve().with_name("room_tasks.ps1")
FLUSH_S = 3          # the helper waits this long before it kills anything: a margin for the 202 to leave, not a handshake
INNER_WAIT_S = 300         # the ps1's StartSelected bind wait ($startWaitS); tsar binds 108-262 s after launch
# Outer bounds sit past the inner wait: start = setup ~40 + 300 + a poll begun at the deadline 20 + readback 30, then 30 slack;
# restart adds StopSelected ~60. The inner always ends first, so python never kills a healthy start.
START_TIMEOUT_S = 420
RESTART_TIMEOUT_S = 480
STATUS_TIMEOUT_S = 90
# an accepted or running receipt this young is in flight whatever the helper's task reads: it covers the helper's
# worst span (flush, restart, then the failure probe), plus a margin
FRESH_S = FLUSH_S + RESTART_TIMEOUT_S + STATUS_TIMEOUT_S + 30
IN_FLIGHT = ("accepted", "running")


class RoomTaskError(RuntimeError):
    pass


def _tail(output):
    if isinstance(output, bytes):
        output = output.decode(errors="replace")
    return "\n".join((output or "").strip().splitlines()[-25:])


def _restart_progress(output):
    if isinstance(output, bytes):
        output = output.decode(errors="replace")
    stages, polls = [], []
    for line in (output or "").strip().splitlines():
        (polls if re.search(r": poll \d+ ", line) else stages).append(line)
    return "\n".join(stages + polls[-25:])


def _invoke(action, parameters=(), stdin=None, label=None):
    label = label or action
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(SCRIPT), "-Action", action, *parameters]
    timeout = {"restart": RESTART_TIMEOUT_S, "start": START_TIMEOUT_S}.get(action, STATUS_TIMEOUT_S)
    progress_for = _restart_progress if action == "restart" else _tail
    try:
        proc = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        progress = progress_for(exc.stderr)
        raise RoomTaskError(f"{label}: timed out after {timeout}s"
                            + (f"; progress: {progress}" if progress else "")) from exc
    if proc.returncode:
        raise RoomTaskError(progress_for(proc.stderr or proc.stdout) or f"{label} failed")
    try:
        return json.loads(proc.stdout)
    except ValueError as exc:
        raise RoomTaskError(f"{label}: invalid task result: {proc.stdout[:300]!r}") from exc


def _run(action, room_id, extra=()):
    entry = registry.get(room_id)
    parameters = ["-Id", entry["id"], "-Port", str(entry["port"]), "-RoomHome", entry["room_home"],
                  "-ProjectDir", entry["project_dir"], *extra]
    result = _invoke(action, parameters, label=f"{action} {room_id}")
    if not isinstance(result, dict) or result.get("id") != entry["id"]:
        raise RoomTaskError(f"{action} {room_id}: task result named a different room")
    return result


def status(room_id):
    return _run("status", room_id)


def task_exists(name):
    """Whether a Scheduled Task named `name` exists, by a read-only `schtasks /Query`, needing no registry row. -> True,
    False, or None when the query fails any other way: a caller that needs "absent" treats None as "can't tell"."""
    try:
        proc = subprocess.run(["schtasks.exe", "/Query", "/TN", name], capture_output=True, text=True,
                              timeout=STATUS_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 0:
        return True
    return False if "cannot find the file specified" in (proc.stderr or "") else None


def status_many(entries):
    """Read peer statuses with one PowerShell startup."""
    if not entries:
        return {}
    rows = [{"id": entry["id"], "port": entry["port"], "room_home": entry["room_home"]}
            for entry in entries]
    result = _invoke("status_batch", stdin=json.dumps(rows))
    if not isinstance(result, list) or {row.get("id") for row in result if isinstance(row, dict)} != {row["id"] for row in rows}:
        raise RoomTaskError("status_batch: task results named different rooms")
    return {row["id"]: row for row in result}


def action_forms(entries):
    """P49-24: each entry's run task and restart helper by the form of its one action, one PowerShell startup, read-only:
    {room id: {"run": form, "helper": form}}, each 'exe' | 'wscript' | 'other' | 'missing'. install's rollback gate reads it."""
    if not entries:
        return {}
    rows = [{"id": entry["id"], "port": entry["port"], "room_home": entry["room_home"]} for entry in entries]
    result = _invoke("action_forms", stdin=json.dumps(rows), label="action_forms")
    if not isinstance(result, dict) or set(result) != {row["id"] for row in rows} \
            or not all(isinstance(row, dict) and {"run", "helper"} <= set(row) for row in result.values()):
        raise RoomTaskError("action_forms: task results named different rooms or lack a form")
    return result


def proof_many(entries):
    """The stopped-room proof's one read for every entry: a complete process and listener read, each with a positive control, and
    per room its task state, helper, listener, daemon count, lifecycle processes and chairs-folder census (room_stop). Raises
    RoomTaskError on any failure: a failed read is never an empty one."""
    rows = [{"id": entry["id"], "port": entry["port"], "room_home": entry["room_home"]} for entry in entries]
    result = _invoke("proof_batch", stdin=json.dumps(rows), label="proof_batch")
    if not isinstance(result, dict) or not isinstance(result.get("rooms"), dict) or not isinstance(result.get("controls"), dict) \
            or set(result["rooms"]) != {row["id"] for row in rows}:
        raise RoomTaskError("proof_batch: task results named different rooms")
    return result


def created_snapshot():
    """One process-table read: {"control": own pid seen, "rows": {pid: creation FILETIME or null}}. Raises RoomTaskError on failure."""
    result = _invoke("created_snapshot", label="created_snapshot")
    if not isinstance(result, dict) or not isinstance(result.get("rows"), dict):
        raise RoomTaskError("created_snapshot: the task result has no rows")
    return result


def ensure_task(room_id):
    return _run("ensure", room_id)


def start(room_id):
    return _run("start", room_id)


LAUNCH_WORDS = ("launch requested", "already running", "in progress")


def launch(room_id):
    """Ask the Scheduler to start the room's task and return at once (start waits up to 300 s for the bind). -> {"id", "launch": word};
    the word says what the Scheduler was asked or found, never that the daemon is up: a caller's own readback proves that."""
    result = _run("launch", room_id)
    if result.get("launch") not in LAUNCH_WORDS:
        raise RoomTaskError(f"launch {room_id}: the result has no known launch word: {result}")
    return result


def stop(room_id):
    return _run("stop", room_id)


def migrate_tasks(room_id, from_home):
    """P36-17: re-point the room's run task and restart helper from `from_home` to the room's registered home (the row must already
    say it). Each task must be in its exact expected form for one home or the other, else nothing is written."""
    result = _run("migrate_tasks", room_id, extra=("-FromHome", from_home))
    if not isinstance(result, dict) or result.get("id") != room_id or result.get("run") not in ("migrated", "already new"):
        raise RoomTaskError(f"migrate_tasks {room_id}: the result does not show the run task in the new form: {result}")
    return result


def remove_tasks(row):
    """P36-35: remove an unregistered room's own run task and restart helper. `row` is the REMOVED registry row (the registry no
    longer has it). -> {"id", "run", "helper"}, each "removed" | "absent" | "kept: ..." | "NOT removed: ..."; raises RoomTaskError
    when either task is Running (nothing removed) or the answer is malformed."""
    parameters = ["-Id", row["id"], "-Port", str(row["port"]), "-RoomHome", row["room_home"], "-ProjectDir", row["project_dir"]]
    result = _invoke("remove_tasks", parameters, label=f"remove_tasks {row['id']}")
    if not isinstance(result, dict) or result.get("id") != row["id"] or not {"run", "helper"} <= set(result):
        raise RoomTaskError(f"remove_tasks {row['id']}: the result does not name the run task and the helper: {result}")
    return result


def receipt_path(room_id):
    return pathlib.Path(registry.get(room_id)["room_home"]) / "restart.json"


def read_receipt(room_id):
    """The room's restart receipt, or None when there is none or it will not read (it outlives any one daemon)."""
    try:
        data = json.loads(receipt_path(room_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_receipt(room_id, data):
    path = receipt_path(room_id)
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


def _step(room_id, op_id, expect=None, **fields):
    """Update the receipt only while it is still this operation's, and in a state of `expect` when given.

    False means a newer operation owns it, or a verdict was already written before this read (the slow-Scheduler
    case). It is a read then a replace, not a compare-and-update: a launcher and helper write landing inside one
    step is a known residual."""
    current = read_receipt(room_id)
    if not current or current.get("op_id") != op_id or (expect and current.get("state") not in expect):
        return False
    _write_receipt(room_id, dict(current, **fields, ts=time.time()))
    return True


def assert_idle(room_id):
    receipt = read_receipt(room_id)
    if (receipt and receipt.get("state") in IN_FLIGHT
            and time.time() - float(receipt.get("ts") or 0) < FRESH_S):
        raise RoomTaskError(f"room {room_id} is restarting (op {receipt.get('op_id')}); wait for it to finish")


_LOCKS, _LOCKS_GUARD = {}, threading.Lock()


@contextlib.contextmanager
def exclusive(room_id):
    """One lifecycle operation per room at a time in this daemon; refused by name, never queued."""
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(room_id, threading.Lock())
    if not lock.acquire(blocking=False):
        raise RoomTaskError(f"room {room_id} has a lifecycle operation in flight")
    try:
        assert_idle(room_id)
        yield
    finally:
        lock.release()


def refuse_if_parked(room_id, verb):
    """P55-9: the lifecycle guard, called as the first line inside a verb's own `exclusive` scope, before any side effect. A restart (or a
    move) of a parked room would Enable and Start its Disabled task and wake it with the marker left behind, so each refuses by name and
    names Wake. Only Start is Wake and is not guarded. A room that answers its port is up whatever its marker says, so a stale marker never
    refuses; a marker that is there but will not read refuses (a guard that cannot tell does not pass); a status read that fails raises."""
    entry = registry.get(room_id)
    marker, why = parked.read(entry)
    if marker is None and why is None:
        return
    if status(room_id).get("up") is True:
        return
    raise RoomTaskError(parked.refusal(entry, False, verb))


def activation_preflight(room_id):
    """Read-only: require an idle registered room with its installed task action before selecting software."""
    with exclusive(room_id):
        result = _run("activation_preflight", room_id)
        if result.get("runtime") != "installed":
            raise RoomTaskError(f"activation {room_id}: task is not the installed action")
        return result


def launch_restart(room_id, expected_sha=None):
    """Hand the restart to the Scheduler helper, which outlives this daemon; return once the Scheduler started it."""
    if expected_sha is not None and (not isinstance(expected_sha, str) or not coderef.SHA.fullmatch(expected_sha)):
        raise RoomTaskError("activation expected SHA must be one full commit SHA")
    with exclusive(room_id):
        refuse_if_parked(room_id, "restart it")
        if _run("helper_state", room_id).get("running"):         # before the receipt: a refused restart changes nothing
            raise RoomTaskError(f"restart helper for room {room_id} is already running")
        op_id, now = uuid.uuid4().hex, time.time()
        _write_receipt(room_id, {"op_id": op_id, "room_id": room_id, "state": "accepted", "accepted_at": now, "ts": now,
                                **({"expected_sha": expected_sha} if expected_sha is not None else {})})
        try:
            _run("launch_restart", room_id)
        except Exception as exc:
            _step(room_id, op_id, expect=("accepted",), state="failed", phase="not_started", error=str(exc))
            if expected_sha is not None:
                raise RoomTaskError(f"activation op {op_id}, selected {expected_sha}: {exc}") from exc
            raise
    return {"op_id": op_id, "room_id": room_id}


def _failure_phase(room_id, message):
    """up: it answers. stopped: the stop was confirmed and nothing answers. unknown: neither is proved."""
    try:
        up = bool(status(room_id).get("up"))
    except Exception:                # whatever the probe dies of, the original restart error is the one reported
        return "unknown"
    return "up" if up else "stopped" if "zero room daemons confirmed" in message else "unknown"


def run_restart(room_id, sleep=time.sleep):
    """The helper's job: the restart, with every step on the receipt for the operation that launched it."""
    receipt = read_receipt(room_id)
    if not receipt or receipt.get("state") != "accepted":
        raise RoomTaskError(f"room {room_id} has no accepted restart to run")
    if receipt.get("room_id") != room_id:
        raise RoomTaskError(f"restart receipt names room {receipt.get('room_id')!r}, expected {room_id}")
    op_id = receipt["op_id"]
    sleep(FLUSH_S)
    if time.time() - float(receipt.get("ts") or 0) > FRESH_S:        # checked at the attempt, after the flush
        raise RoomTaskError(f"restart {op_id} is stale (its receipt is older than {FRESH_S}s); not run")
    if not _step(room_id, op_id, expect=("accepted",), state="running"):
        raise RoomTaskError(f"restart {op_id} was superseded before it started")
    try:
        result = _run("restart", room_id)
        boot, old = result.get("boot_id"), result.get("old_boot_id")
        if result.get("id") != room_id or not result.get("up") or not boot or (old and boot == old):
            raise RoomTaskError(f"restart {room_id}: the result does not show a new boot: {result}")
        expected_sha = receipt.get("expected_sha")
        if expected_sha is not None and result.get("code_ref") != expected_sha:
            raise RoomTaskError(f"activation {room_id} selected {expected_sha}, but running code_ref is {result.get('code_ref')!r}")
    except Exception as exc:
        message = str(exc)
        _step(room_id, op_id, expect=("running",), state="failed", phase=_failure_phase(room_id, message),
              error=message[-4000:])
        raise
    _step(room_id, op_id, expect=("running",), state="ok", boot_id=boot, old_boot_id=old, pid=result.get("pid"),
          **({"code_ref": result["code_ref"]} if expected_sha is not None else {}))
    return result


def clear_r3_marker(room_id):
    """P36-14: remove the room's `room.token.r3` marker so its next boot rotates the browser token (runtime.load_or_make_token).
    The running daemon holds its token in memory, so this changes nothing until a boot. -> True if a marker was removed. Never reads
    or prints the marker or the token."""
    marker = pathlib.Path(registry.get(room_id)["room_home"]) / "state" / "room.token.r3"
    try:
        marker.unlink()
    except FileNotFoundError:
        return False
    return True


def cli_restart(room_id, rotate_token=False):
    """A restart typed at the command line (restart_room.ps1) runs under the same receipt a page restart writes, so a room with no
    chairs is never read as stopped while it passes through Disabled. In this process, no helper task: the existing run_restart
    steps the receipt through running and ok or failed. The lock is this process's only; across processes it is the helper-running
    refusal, the superseded refusal and the lifecycle census that protect, and a stale receipt alone proves nothing.
    `rotate_token` clears the R3 marker after the refusals and before the receipt, so a refused restart changes nothing."""
    with exclusive(room_id):
        refuse_if_parked(room_id, "restart it")
        if _run("helper_state", room_id).get("running"):
            raise RoomTaskError(f"restart helper for room {room_id} is already running")
        cleared = clear_r3_marker(room_id) if rotate_token else None
        now = time.time()
        _write_receipt(room_id, {"op_id": uuid.uuid4().hex, "room_id": room_id, "state": "accepted", "accepted_at": now, "ts": now,
                                 "source": "cli"})
        result = run_restart(room_id, sleep=lambda _: None)      # no 202 leaves this process, so there is nothing to flush
        return result if cleared is None else {**result, "marker_cleared": cleared}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "ensure", "start", "stop", "restart", "rotate-token"))
    parser.add_argument("room_id")
    parser.add_argument("--status-file", help="restart only: run as the helper for the launched operation")
    args = parser.parse_args(argv)
    if args.status_file and args.action != "restart":
        parser.error("--status-file is for restart")
    try:
        if args.status_file:
            if pathlib.Path(args.status_file) != receipt_path(args.room_id):
                parser.error("--status-file is not this room's restart.json")
            result = run_restart(args.room_id)
        elif args.action == "restart":
            result = cli_restart(args.room_id)
        elif args.action == "rotate-token":
            result = cli_restart(args.room_id, rotate_token=True)
        else:
            result = _run(args.action, args.room_id)
    except (RoomTaskError, registry.RegistryError) as exc:
        parser.exit(1, f"room task: {exc}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
