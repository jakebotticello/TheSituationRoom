"""One real boot: `python -m room --room <scratch>` (through a launcher that stubs one external effect, below) must get
through `runtime._boot` to a serving listener.

Why it exists (incident room:1472277): da52eb74 built DeskGate(store, log) before `log` was bound, an UnboundLocalError on
the first line of a real boot. test_runtime replaces `_boot` or inspects its source, so REV, QCA and VAL all passed bytes that
could not start. Nothing in room/ is mocked or replaced (the one stub is the push broker's pipe connect, in LAUNCH): the daemon
is a subprocess on a scratch registry row (own home, own arc, a free port), the relay bridge off, and every ROOM_*, LOCALAPPDATA,
USERPROFILE, HOME and APPDATA path pointed into a temp dir. No seat is registered, so nothing resumes or spawns. Ready is the
daemon's own `serve_forever committed` marker plus a GET /api/identity on its port that answers room_id "bootproof".
"""
import json
import os
import pathlib
import site
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

from room import config
from room.tests.registry_fixture import HISTORIC_TSAR

READY = "serve_forever committed"
# `python -m room --room bootproof` with ONE external-effect stub installed first: the push broker pipe is machine-global
# (ipc.CLIENT_PIPE), no env var redirects it, and the push poller (runtime.py :878, first call at once) would register this
# scratch room with the real broker service. ipc.connect refuses instead, so the poller fails by name in the daemon's own
# errors, as with the service down. The stub is at pushbroker.ipc, not on room.push_client, because importing any room
# module before room/__main__ binds ROOM_HOME would read config against the wrong home. runpy runs room/__main__.py as
# __main__, what -m does; _boot, every gate and every other poller are real.
LAUNCH = ("import runpy, sys; sys.argv = ['room', '--room', 'bootproof']; from pushbroker import ipc\n"
          "def refuse(*a, **k):\n"
          "    print('boot-proof: push broker connect refused by the test stub', flush=True)\n"
          "    raise ConnectionRefusedError('boot proof: the push broker pipe is not reachable from a scratch room')\n"
          "ipc.connect = refuse\n"
          "runpy.run_module('room', run_name='__main__', alter_sys=True)")
BOOT_SECONDS = 150          # a scratch home boots in seconds; the live room's 2.5 minutes is its large log, not this


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RealBoot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)     # a child still closing a file never fails the proof
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.port = free_port()
        project, home = self.root / "project", self.root / "home"
        project.mkdir()
        row = dict(HISTORIC_TSAR, id="bootproof", display_name="Boot proof", arc="BOOTPROOF_ARC", port=self.port,
                   project_dir=str(project), room_home=str(home), canon_foundation=None)
        self.registry = self.root / "rooms.json"
        self.registry.write_text(json.dumps({"version": 1, "rooms": {"bootproof": row}}), encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        profile = self.root / "profile"             # every `~` path (resolve.py's Telegram pairing dir, registry, config) follows these:
        profile.mkdir()
        for name in ("HOMEDRIVE", "HOMEPATH"):      # left at the owner's profile, the scratch daemon would read his real bot token
            self.env.pop(name, None)
        self.env.update(USERPROFILE=str(profile), HOME=str(profile), APPDATA=str(profile / "AppData" / "Roaming"),
                        PYTHONUSERBASE=site.getuserbase())     # APPDATA moved: keep the user site-packages (tzdata lives there)
        self.env.update(ROOM_REGISTRY=str(self.registry), ROOM_BRIDGE="off", LOCALAPPDATA=str(self.root / "local"),
                        ROOM_RELAY_ROOT=str(self.root / "relay"), ROOM_BOARDS_DIR=str(self.root / "boards"),
                        ROOM_REVIEWS_DIR=str(self.root / "reviews"), ROOM_PROJECTS_DIR=str(self.root / "claude-projects"),
                        ROOM_DECLS=str(self.root / "decls.json"))
        self.lines, self.ready = [], threading.Event()

    def pump(self, proc):
        for line in proc.stdout:
            self.lines.append(line.rstrip())
            if READY in line:
                self.ready.set()
        self.ready.set()                                    # the stream ended: the wait below reads the exit

    def test_the_daemon_boots_to_a_serving_listener_on_this_trees_bytes(self):
        proc = subprocess.Popen([sys.executable, "-B", "-u", "-c", LAUNCH], cwd=config.REPO,
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace")
        self.addCleanup(self.stop, proc)
        threading.Thread(target=self.pump, args=(proc,), daemon=True).start()
        self.ready.wait(BOOT_SECONDS)
        out = "\n".join(self.lines[-40:])
        self.assertIsNone(proc.poll(), f"the daemon exited {proc.returncode} before it served:\n{out}")
        self.assertTrue(any(READY in line for line in self.lines), f"no `{READY}` marker in {BOOT_SECONDS}s:\n{out}")
        deadline = time.monotonic() + 15
        while True:                    # the marker is committed, not proof the loop answers: ask the room who it is
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/identity", timeout=5) as reply:
                    identity = json.load(reply)
                break
            except (OSError, ValueError) as exc:
                self.assertLess(time.monotonic(), deadline, f"/api/identity on port {self.port} never answered: {exc}\n{out}")
                time.sleep(0.25)
        self.assertEqual(identity.get("room_id"), "bootproof", identity)

    @staticmethod
    def stop(proc):
        if proc.poll() is None:                 # the whole tree, by pid: a child the boot started (a claude probe wrote into the
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=30)   # temp profile)
        try:                                    # must not outlive the temp dir; no command-line match is made
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)


if __name__ == "__main__":
    unittest.main()
