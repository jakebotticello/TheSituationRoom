"""`python -u -m room.host`: the Steward product host (P23-2, plan r3 §1). One process serves the switchboard and the
builtin Steward room on 8781, with no Create step and no registry row. Nothing launches it until F3.

    main()                                      this version's descriptor, bind, compose: the process's whole life
    run(desc, version_dir, switchboard, runtime) the composition; tests pass a descriptor built in a temp root

The Steward's identity is bound into the environment BEFORE any module that imports room.config. room.switchboard and
room.runtime both do, and config freezes PROJECT, ROOM_HOME and the arc at first import, so this module imports only the
standard library, registry, room_tasks and service at the top, and the two components inside main().

The switchboard's /api/health gains `components` only when a Host is composed into it (server.host). A standalone
`python -m room.switchboard` never reports them, so their presence means this composition, not a field to trust alone.
"""
import datetime
import json
import os
import pathlib
import socket
import sys
import threading
import time
import traceback

from . import coderef, machine_config, preflight, registry, room_tasks, service

JOIN_S = 30                 # the Steward worker, at host stop
SHUTDOWN_S = 10             # the switchboard's serve loop, at host stop
OWNER = "host_owner.json"   # in the Steward home's state\: this home is the host's, so the host may initialise it
PROBE_S = 5                 # Windows refuses a closed loopback port only after about 2 s (2.05 s measured, 10-21-26)


class BindError(RuntimeError):
    """The process already names a different room, or imported config first: nothing is bound."""


def environment(desc):
    """What bind() sets: the room identity config reads at import, plus the switchboard as the one Telegram owner."""
    return {"ROOM_ID": desc.id, "ROOM_PROJECT_DIR": desc.workspace, "ROOM_ARC": desc.arc, "ROOM_PORT": str(desc.port),
            "ROOM_HOME": desc.home, "ROOM_CANON_FOUNDATION": desc.foundation, "ROOM_TAG": desc.tag,
            "ROOM_TELEGRAM_VIA_SWITCHBOARD": "1"}


def bind(desc, environ=None, modules=None):
    """Bind the Steward's identity. Refuses by name, binding nothing, when room.config is already imported or any of
    these is already set to a different value: a stray ROOM_HOME or ROOM_ID never redirects the production host."""
    environ = os.environ if environ is None else environ
    if "room.config" in (sys.modules if modules is None else modules):
        raise BindError("room.host: not binding: room.config was imported before the Steward's identity was bound")
    want = environment(desc)
    clash = sorted(f"{k}={environ[k]!r}, not {v!r}" for k, v in want.items() if k in environ and environ[k] != v)
    if clash:
        raise BindError("room.host: not binding, already set: " + "; ".join(clash))
    environ.update(want)


def strip_inherited(desc, environ=None):
    """Remove every inherited ROOM_* that bind() doesn't set, before bind and before any room.config import: the task's
    environment never redirects the production host's registry, state, rules or flags (config.py's ROOM_* overrides,
    ROOM_REGISTRY, ROOM_LETTERS_*, ROOM_PROJECTS_ROOT, ROOM_BRIDGE, a seat's ROOM_CHAIR_*). -> the names removed. Names
    only: a value may be a credential. A bound name is left for bind() to refuse when it differs. registry read ROOM_REGISTRY
    when this module imported it, so its PATH is re-read here: the gate judges the machine's registry, never a redirect."""
    environ = os.environ if environ is None else environ
    keep = environment(desc)
    gone = sorted(k for k in environ if k.upper().startswith("ROOM_") and k.upper() not in keep)
    for k in gone:
        del environ[k]
    registry.PATH = pathlib.Path(registry.machine_path())
    return gone


def missing_assets(desc, version_dir):
    """Why the Steward's boot assets won't do, or None. Its foundation must sit inside the installed version this host
    was launched from (the dir holding INSTALLED_REF) and hold every REQUIRED file."""
    root, foundation = pathlib.Path(version_dir).resolve(), pathlib.Path(desc.foundation).resolve()
    if not (root / coderef.MARKER.name).is_file():
        return f"boot assets: {root} is not an installed version (no {coderef.MARKER.name})"
    if not foundation.is_relative_to(root):
        return f"boot assets: {foundation} is outside {root}"
    missing = [name for name in service.REQUIRED if not (foundation / name).is_file()]
    return f"boot assets: {foundation} lacks {', '.join(missing)}" if missing else None


def answers(port):
    """Whether something accepts on 127.0.0.1:port: True, False when refused, None when the probe can't tell."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=PROBE_S):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return None


def conflicts(desc, task_exists=room_tasks.task_exists, probe=answers):
    """Every reason the host must not touch the Steward's home, or []. Read-only. A legacy Steward is never presumed:
    a colliding row or retired home, a task of the Steward's name, anything on its port or a home it didn't make blocks
    it, and so does any check that can't tell."""
    found = []
    if registry.PATH.exists():
        try:
            rows, retired = registry.load(), registry.retired_homes()
        except registry.RegistryError as e:
            return [f"the registry won't read, so a collision can't be ruled out: {e}"]
    else:
        rows, retired = {}, []                          # a fresh machine: nothing registered yet
    for row in rows.values():
        if desc.id in (row["id"], row["arc"]) or registry.tag_of(row) == desc.tag or row["port"] == desc.port:
            found.append(f"registry row {row['id']!r} claims the Steward's id, arc, tag or port")
    home = registry._key(desc.home)
    for other in [row["room_home"] for row in rows.values()] + retired:
        key = registry._key(other)
        if key == home or registry._nested(home, key) or registry._nested(key, home):
            found.append(f"room home {other} collides with the Steward's {desc.home}")
    exists = task_exists(service.TASK)
    if exists is not False:
        found.append(f"task {service.TASK} " + ("exists" if exists else "can't be ruled out: the query failed"))
    held = probe(desc.port)
    if held is not False:
        found.append(f"port {desc.port} " + ("is taken; the host never stops its holder" if held else "can't be probed"))
    root = pathlib.Path(desc.home)
    if root.is_dir() and any(root.iterdir()) and not (root / "state" / OWNER).is_file():
        found.append(f"{root} holds files the host didn't make (no state\\{OWNER})")
    return found


def _stop(rt):
    """rt.stop(), printed rather than raised. -> False when it raised (Runtime.stop's "room stop incomplete" among them),
    so the failure still reaches run()'s exit status. Runtime.stop acts once, so a stop already under way returns at once."""
    try:
        rt.stop()
        return True
    except Exception:                                   # noqa: BLE001 — printed; the caller still exits or meets its deadline
        traceback.print_exc()
        return False


def claim(desc):
    """After a clean gate only: mark the home as the host's (never over an existing mark) and make the workspace."""
    state = pathlib.Path(desc.home) / "state"
    state.mkdir(parents=True, exist_ok=True)
    pathlib.Path(desc.workspace).mkdir(parents=True, exist_ok=True)
    mark = state / OWNER
    if not mark.exists():
        mark.write_text(json.dumps({"owner": "room.host",
                                    "created": datetime.datetime.now(datetime.timezone.utc).isoformat()}), encoding="utf-8")


class Host:
    """The Steward room inside the host. One worker thread owns it from gate to serve; stop() may come from any thread.

    Phases: not launched -> blocked (nothing acquired) | starting -> up -> failed or stopping. The stop flag and the
    runtime handle change under one lock, so either the worker sees the stop before it publishes the runtime and
    releases it itself, or stop() sees the runtime and Runtime.stop ends its committed loop. Nothing serves after stop."""

    def __init__(self, desc, version_dir, runtime, gate=None):
        self.desc, self.version_dir, self._runtime = desc, version_dir, runtime
        self._gate = gate or (lambda: conflicts(desc))
        self.stop_flag, self._lock = threading.Event(), threading.Lock()
        self.phase, self.reason, self.since = "not launched", None, time.time()
        self.runtime = self.worker = None
        self.exited = self.release_failed = False

    def _set(self, phase, reason=None):                 # the caller holds the lock
        self.phase, self.reason, self.since = phase, reason, time.time()

    def _release(self, rt):
        """_stop(rt) from the worker or the stopper, whichever runs RELEASE; a failure is kept for stop() to report."""
        if not _stop(rt):
            with self._lock:
                self.release_failed = True

    def launch(self):
        self.worker = threading.Thread(target=self._run, name="host-steward", daemon=True)
        self.worker.start()

    def _run(self):
        rt = None
        try:
            blocked = missing_assets(self.desc, self.version_dir) or "; ".join(self._gate())
            with self._lock:
                if blocked:
                    self._set("blocked", blocked)
                    return
                if self.stop_flag.is_set():
                    self._set("failed", "stopped before start")
                    return
                self._set("starting")
            claim(self.desc)
            rt = self._runtime.start(self.desc.port, self.stop_flag)
            with self._lock:
                if self.stop_flag.is_set():
                    self._set("failed", "stopped during start")
                    return                              # finally releases what start acquired; nothing served
                self.runtime = rt
                self._set("up")
            rt.serve()
            with self._lock:
                if not self.stop_flag.is_set():
                    self._set("failed", "its serve loop ended on its own")
        except self._runtime.Stopped:
            with self._lock:
                self._set("failed", "stopped during start")
        # SystemExit too: runtime's own "room: not booting" refusals (a bad room.toml or seat registry) must name the phase
        except (Exception, SystemExit) as e:            # noqa: BLE001 — the phase names it; the switchboard serves on
            with self._lock:
                self._set("failed", f"{type(e).__name__}: {e}")
            traceback.print_exc()
        finally:
            if rt is not None:
                self._release(rt)
            with self._lock:
                self.exited = True

    def stop(self, join_s=JOIN_S):
        """Stop the Steward room and wait, under one deadline, for its worker and for the runtime stop begun here, which
        runs on its own thread: a holder stuck in RELEASE still lets the host reach the deadline and exit. -> False when
        either is still running at the deadline, or a runtime stop failed: then cleanup is NOT confirmed, the line names
        why, and nothing here may read the stop as quiescence or reuse the runtime in this process."""
        with self._lock:
            self.stop_flag.set()
            rt = self.runtime
            if self.phase in ("starting", "up"):
                self._set("stopping")
        waits = []
        if rt is not None:
            stopper = threading.Thread(target=self._release, args=(rt,), name="host-steward-stop", daemon=True)
            stopper.start()
            waits.append(("its runtime stop (serve loop end, then RELEASE)", stopper))
        if self.worker is not None:
            waits.append(("its worker", self.worker))
        deadline = time.monotonic() + join_s
        for _, thread in waits:
            thread.join(max(0.0, deadline - time.monotonic()))
        pending = [name for name, thread in waits if thread.is_alive()]
        if pending:
            print(f"steward runtime still in {self.phase} at stop: {' and '.join(pending)} still running after "
                  f"{join_s}s; cleanup NOT confirmed", flush=True)
            return False
        with self._lock:
            failed = self.release_failed
        if failed:
            print("steward runtime stop failed (printed above); cleanup NOT confirmed", flush=True)
        return not failed

    def absent(self):
        """True only when no Steward runtime can be executing: never launched, blocked before any acquisition, or failed
        with its worker exited. A launched worker still at its gate is not absent. The fleet pass pairs this with a
        refused identity probe on the port (plan §1.4, switchboard.steward_row)."""
        with self._lock:
            return self.worker is None or self.phase == "blocked" or (self.phase == "failed" and self.exited)

    def own_boot(self):
        """This host's own Steward runtime's boot id while it is up, else None. Only an identity answer on the port carrying this
        boot earns the builtin credentials (orch 577936): a port answering for any other process never does."""
        with self._lock:
            return self.runtime.srv.store.boot_id if self.phase == "up" else None

    def push_client(self):
        """This host's own Steward runtime's push client while that runtime is up, else None (orch 998283, revw 998794). The Create form's
        account read goes through it, so nothing but this process's running Steward is ever asked."""
        with self._lock:
            return self.runtime.srv.room.push_client if self.phase == "up" else None

    def steward_room(self):
        """This host's own Steward runtime's (room, store) while that runtime is up, else None. The Steward page's seat card reads and
        recovers the Steward's OC seat through it, so nothing but this process's running Steward is ever asked."""
        with self._lock:
            return (self.runtime.srv.room, self.runtime.srv.store) if self.phase == "up" else None

    def delete_broker(self):
        """This host's own Steward runtime's delete broker (deletes.Deletes) while that runtime is up, else None. A Create's Discard files its one
        folder delete request through it (P46-18), so nothing but this process's running Steward is ever asked."""
        with self._lock:
            return self.runtime.srv.room.deletes if self.phase == "up" else None

    def component(self):
        """The Steward's line in the switchboard's health: phase, port, why, since when, and its runtime's boot id while up
        (an install reads it back)."""
        with self._lock:
            boot = self.runtime.srv.store.boot_id if self.phase == "up" else None
            return {"state": self.phase, "port": self.desc.port, "reason": self.reason, "since": self.since,
                    "boot_id": boot}


def _end_loop(server, loop, timeout=SHUTDOWN_S):
    """End a serve_forever running on `loop`, bounded: shutdown() would wait forever on a loop that never runs. -> False
    when the shutdown was not confirmed in time."""
    if loop.is_alive():
        ender = threading.Thread(target=server.shutdown, name="host-switchboard-shutdown", daemon=True)
        ender.start()
        ender.join(timeout)
        if ender.is_alive():
            print(f"host: the switchboard's serve loop did not confirm shutdown in {timeout}s", flush=True)
            return False
    return True


def _wait(loop):
    while loop.is_alive():
        time.sleep(0.5)
    print("host: the switchboard's serve loop ended; stopping the host", flush=True)


def run(desc, version_dir, switchboard, runtime, wait=_wait, gate=None, join_s=JOIN_S):
    """Compose the host: the switchboard first and serving, then the Steward room on its own worker, then one more fleet
    pass. switchboard.start's own pass ran before the Steward existed; this one sees it starting, so it blocks and arms
    the boot watcher, which issues the Steward's pair once it is up and fenced. Stop order: the Steward (bounded), then
    the switchboard. A hard kill skips all of it; one process is one crash domain. -> 0 only for an interrupt whose
    cleanup was confirmed; 1 when the switchboard's loop ended on its own or cleanup is NOT confirmed, so the task
    scheduler sees a failure."""
    halt = threading.Event()
    server = switchboard.start(halt)
    host = server.host = Host(desc, version_dir, runtime, gate)
    loop = threading.Thread(target=server.serve_forever, name="host-switchboard", daemon=True)
    loop.start()
    host.launch()
    code = 1
    try:
        switchboard.issue_credentials(server.credentials, probe=server.fleet_rows)     # never raises
        wait(loop)
    except KeyboardInterrupt:
        code = 0
    finally:
        if not host.stop(join_s):
            code = 1
        if not _end_loop(server, loop):
            code = 1
        switchboard.stop(server, halt)
    return code


def main():
    try:
        desc = service.steward(coderef.ROOT)
        gone = strip_inherited(desc)
        if gone:
            print(f"room.host: ignoring inherited {', '.join(gone)}", flush=True)
        machine_config.require()                        # after the strip: the file checked is the one room.config will read
        preflight.require()                             # before the runtime import below: config binds its zone at import (P49-4)
        bind(desc)
    except (BindError, registry.RegistryError, machine_config.MachineConfigError, preflight.PreflightError) as e:
        raise SystemExit(f"room.host: not starting: {e}") from e
    from room import runtime, switchboard   # the named modules, as switchboard's own -m entry: one Machine class
    return run(desc, coderef.ROOT, switchboard, runtime)


if __name__ == "__main__":
    sys.exit(main())
