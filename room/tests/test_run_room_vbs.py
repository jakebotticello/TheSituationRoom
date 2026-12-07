"""room/run_room.vbs logs every launch (P23-75): a dated START line, then EXIT <code> for the refusals (2, 3) as well as Python's,
so a launch that never reached Python is readable. Runs a copy of the real launcher under cscript, in a temp install root with
no Python behind it: only the exits that stop before Python are reached."""
import ctypes
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOM = pathlib.Path(__file__).resolve().parents[1]
VBS = ROOM / "run_room.vbs"
SHA = "b" * 40


@unittest.skipUnless(sys.platform == "win32", "cscript")
class RunRoomLog(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.copy(VBS, self.root / "run_room.vbs")
        self.log = self.root / "room.log"

    def launch(self, room_id="tsar"):
        done = subprocess.run(["cscript", "//nologo", str(self.root / "run_room.vbs"), room_id, str(self.log)],
                              capture_output=True, text=True, timeout=60)
        return done.returncode, self.log.read_text(encoding="utf-8", errors="replace").splitlines()

    def stamped(self, who, tail):
        return re.compile(rf"^run_room \d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d {re.escape(who)} {tail}$")

    def test_missing_pointer_logs_start_and_exit_3(self):
        code, lines = self.launch()
        self.assertEqual(code, 3)
        self.assertEqual(len(lines), 2, lines)
        self.assertRegex(lines[0], self.stamped("tsar", "START"))
        self.assertRegex(lines[1], self.stamped("tsar", "EXIT 3"))

    def test_bad_pointer_sha_logs_exit_3(self):
        (self.root / "current.txt").write_text("not-a-sha\n")
        code, lines = self.launch()
        self.assertEqual((code, len(lines)), (3, 2), lines)
        self.assertRegex(lines[1], self.stamped("tsar", "EXIT 3"))

    def test_unreadable_pointer_logs_exit_3(self):
        pointer = self.root / "current.txt"
        pointer.write_text("a" * 40 + "\n")
        kernel = ctypes.windll.kernel32
        kernel.CreateFileW.restype = ctypes.c_void_p
        held = kernel.CreateFileW(str(pointer), 0x80000000, 0, None, 3, 0, None)       # read access, share mode 0: no other open
        self.assertNotEqual(held, ctypes.c_void_p(-1).value, "could not hold the pointer")
        try:
            code, lines = self.launch()
        finally:
            kernel.CloseHandle(ctypes.c_void_p(held))
        self.assertEqual((code, len(lines)), (3, 2), lines)
        self.assertRegex(lines[1], self.stamped("tsar", "EXIT 3"))

    def test_missing_installed_ref_logs_exit_3(self):
        sha = "a" * 40
        (self.root / "current.txt").write_text(sha + "\n")
        (self.root / sha).mkdir()
        code, lines = self.launch()
        self.assertEqual((code, len(lines)), (3, 2), lines)
        self.assertRegex(lines[1], self.stamped("tsar", "EXIT 3"))

    def test_refused_room_id_logs_exit_2_and_never_the_id(self):
        code, lines = self.launch("Bad;id")
        self.assertEqual((code, len(lines)), (2, 2), lines)
        self.assertRegex(lines[0], self.stamped("?", "START"))
        self.assertRegex(lines[1], self.stamped("?", "EXIT 2"))
        self.assertNotIn("Bad", "".join(lines))


@unittest.skipUnless(sys.platform == "win32", "cscript")
class RunRoomAllocator(unittest.TestCase):
    """G98 B: the launcher sets PYTHONMALLOC=malloc for the tsar daemon only. A fake `room` package in a temp install version
    records what the Python the launcher starts sees (the one python.txt names, here this test's own)."""

    def launch(self, room_id):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        shutil.copy(VBS, root / "run_room.vbs")
        sha = "b" * 40
        (root / "current.txt").write_text(sha + "\n")
        (root / "python.txt").write_text(sys.executable + "\n")
        version = root / sha
        (version / "room").mkdir(parents=True)
        (version / "INSTALLED_REF").write_text("x\n")
        (version / "room" / "__init__.py").write_text("")
        (version / "room" / "__main__.py").write_text(
            "import os, sys\nopen('seen.txt', 'w').write(repr((os.environ.get('PYTHONMALLOC'), sys.argv[1:])))\n")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONMALLOC"}
        done = subprocess.run(["cscript", "//nologo", str(root / "run_room.vbs"), room_id, str(root / "room.log")],
                              capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(done.returncode, 0, (done.stdout, done.stderr, (root / "room.log").read_text(errors="replace")))
        return eval((version / "seen.txt").read_text())          # noqa: S307 - the repr of a tuple this test just wrote

    def test_the_tsar_daemon_is_started_with_the_windows_heap(self):
        self.assertEqual(self.launch("tsar"), ("malloc", ["--room", "tsar"]))

    def test_another_room_is_started_with_pymalloc_as_before(self):
        self.assertEqual(self.launch("other"), (None, ["--room", "other"]))


# name -> (arguments after the script, the module the launcher runs relative to the version, the argv that module should see)
INSTALLED = {
    "run_room.vbs": (lambda t: ["other", t["log"]], "room/__main__.py", lambda t: ["--room", "other"]),
    "restart_room.vbs": (lambda t: ["other", t["status"], t["log"]], "room/room_tasks.py", lambda t: ["restart", "other", "--status-file", t["status"]]),
    "run_switchboard.vbs": (lambda t: [t["log"]], "room/host.py", lambda t: []),
    "restart_switchboard.vbs": (lambda t: [t["receipt"], t["log"]], "room/switchboard_restart.py", lambda t: ["run", "--receipt-file", t["receipt"]]),
}
SEEN = "import sys\nopen('seen.txt', 'w').write(repr(sys.argv[1:]))\n"


@unittest.skipUnless(sys.platform == "win32", "cscript")
class PythonTxt(unittest.TestCase):
    """P49-18: every launcher takes its interpreter from python.txt, with no fallback. Each case runs the REAL script under cscript, so a
    launcher that reads python.txt wrongly (an undeclared variable under Option Explicit included) fails here, not on a stranger's box."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.paths = {"log": str(self.root / "room.log"), "status": str(self.root / "restart.json"), "receipt": str(self.root / "receipt.json")}

    def install_root(self, name, python_text=None):
        """A temp install root: the launcher, a valid pointer and version, and python.txt when python_text is not None."""
        shutil.copy(ROOM / name, self.root / name)
        (self.root / "current.txt").write_text(SHA + "\n")
        version = self.root / SHA
        (version / "room").mkdir(parents=True, exist_ok=True)
        (version / "INSTALLED_REF").write_text("x\n")
        (version / "room" / "__init__.py").write_text("")
        if python_text is not None:
            (self.root / "python.txt").write_text(python_text, encoding="ascii")
        return version

    def run_script(self, name, args):
        return subprocess.run(["cscript", "//nologo", str(self.root / name), *args], capture_output=True, text=True, timeout=60)

    def bad_texts(self):
        return {"empty": "", "relative": "python.exe\n", "quoted": f'"{sys.executable}"\n', "not a file": str(self.root / "nope.exe") + "\n",
                "unc": "\\\\server\\share\\python.exe\n"}

    def test_a_missing_or_invalid_python_txt_is_exit_4_in_each_installed_launcher(self):
        for name, (args, _, _) in INSTALLED.items():
            for why, text in {"missing": None, **self.bad_texts()}.items():
                with self.subTest(launcher=name, python_txt=why):
                    self.install_root(name, text)
                    if text is None:
                        (self.root / "python.txt").unlink(missing_ok=True)
                    done = self.run_script(name, args(self.paths))
                    self.assertEqual(done.returncode, 4, (done.stdout, done.stderr))

    def test_run_room_logs_exit_4_and_never_the_path(self):
        self.install_root("run_room.vbs", f"{self.root}\\nope.exe\n")
        self.assertEqual(self.run_script("run_room.vbs", INSTALLED["run_room.vbs"][0](self.paths)).returncode, 4)
        lines = pathlib.Path(self.paths["log"]).read_text(encoding="utf-8", errors="replace").splitlines()
        self.assertEqual([line.split(" ", 4)[-1] for line in lines], ["START", "EXIT 4"], lines)
        self.assertNotIn("nope", "".join(lines))

    def test_a_pointer_that_is_missing_stays_exit_3_before_python_txt_is_read(self):
        self.install_root("run_room.vbs", None)
        (self.root / "current.txt").unlink()
        self.assertEqual(self.run_script("run_room.vbs", INSTALLED["run_room.vbs"][0](self.paths)).returncode, 3)

    def test_each_installed_launcher_runs_the_interpreter_python_txt_names(self):
        for name, (args, module, argv) in INSTALLED.items():
            with self.subTest(launcher=name):
                version = self.install_root(name, sys.executable + "\n")
                (version / module).write_text(SEEN)
                (version / "seen.txt").unlink(missing_ok=True)
                done = self.run_script(name, args(self.paths))
                self.assertEqual(done.returncode, 0, (done.stdout, done.stderr, pathlib.Path(self.paths["log"]).read_text(errors="replace")))
                self.assertEqual(eval((version / "seen.txt").read_text()), argv(self.paths))     # noqa: S307 - a repr this test just wrote

    def checkout_launcher(self, python_text, tag):
        """switchboard_hidden.vbs in a temp checkout (<tag>\\repo\\room\\), with LOCALAPPDATA at a temp folder holding python.txt."""
        base = self.root / tag
        repo = base / "repo"
        (repo / "room").mkdir(parents=True)
        shutil.copy(ROOM / "switchboard_hidden.vbs", repo / "room" / "switchboard_hidden.vbs")
        (repo / "room" / "__init__.py").write_text("")
        (repo / "room" / "switchboard.py").write_text(SEEN)
        app = base / "local" / "TSaR" / "app"
        app.mkdir(parents=True)
        if python_text is not None:
            (app / "python.txt").write_text(python_text, encoding="ascii")
        env = dict(os.environ, LOCALAPPDATA=str(base / "local"))
        return repo, subprocess.run(["cscript", "//nologo", str(repo / "room" / "switchboard_hidden.vbs"), self.paths["log"]],
                                    capture_output=True, text=True, timeout=60, env=env)

    def test_the_checkout_switchboard_launcher_is_exit_4_without_a_valid_python_txt_and_runs_the_recorded_one_with_it(self):
        for number, (why, text) in enumerate({"missing": None, **self.bad_texts()}.items()):
            with self.subTest(python_txt=why):
                self.assertEqual(self.checkout_launcher(text, f"bad{number}")[1].returncode, 4)
        repo, done = self.checkout_launcher(sys.executable + "\n", "good")
        self.assertEqual(done.returncode, 0, (done.stdout, done.stderr))
        self.assertEqual(eval((repo / "seen.txt").read_text()), [])                                # noqa: S307

    def test_the_restart_script_refuses_a_missing_or_invalid_python_txt_by_name_before_it_runs_anything(self):
        script = ROOM / "restart_room.ps1"

        def run(tag, text):
            local = self.root / tag
            (local / "TSaR" / "app").mkdir(parents=True)
            if text is not None:
                (local / "TSaR" / "app" / "python.txt").write_text(text, encoding="ascii")
            return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), "tsar"],
                                  capture_output=True, text=True, timeout=60, env=dict(os.environ, LOCALAPPDATA=str(local)))
        cases = {"missing": None, "empty": "", "relative": "python.exe\n", "not a file": str(self.root / "nope.exe") + "\n"}
        for number, (why, text) in enumerate(cases.items()):
            with self.subTest(python_txt=why):
                done = run(f"ps{number}", text)
                self.assertNotEqual(done.returncode, 0)
                for word in ("restart_room:", "python.txt", "room.install"):
                    self.assertIn(word, done.stderr)


class NoLiteralInterpreter(unittest.TestCase):
    """The six launchers name no Python of their own: python.txt is the one source (P49-18)."""

    def test_no_launcher_carries_a_python_install_path(self):
        for name in ("run_room.vbs", "restart_room.vbs", "run_switchboard.vbs", "restart_switchboard.vbs", "switchboard_hidden.vbs", "restart_room.ps1"):
            with self.subTest(launcher=name):
                text = (ROOM / name).read_text(encoding="utf-8")
                self.assertNotIn("Program Files\\Python", text)
                self.assertNotRegex(text, r"(?i)python3\d+\\python\.exe")
                self.assertIn("python.txt", text)


if __name__ == "__main__":
    unittest.main()
