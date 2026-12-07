"""frame/host.py --walk (P52-14, R6): a second frame for a staged walk that touches nothing of the normal one. Every case
pairs the walk with the default launch, which stays as it was. Fakes only; no WebView2, no window, no tray icon.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_walk
"""
import contextlib
import hashlib
import io
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from frame import host

STAGED = "http://127.0.0.1:8797/"
ROOMS = {"tsar": {"port": 8787}}


def temp_dir(case):
    d = tempfile.TemporaryDirectory()
    case.addCleanup(d.cleanup)
    return pathlib.Path(d.name)


def frame_for(state, walk, url=STAGED):
    return host.Frame(types.SimpleNamespace(url=url, smoke=False, hotkey="Ctrl+Alt+R", walk=walk), state)


class Window:
    def __init__(self, url):
        self.url = url

    def get_current_url(self):
        return self.url


class Identity(unittest.TestCase):
    def test_the_default_launch_keeps_the_toasts_aumid_and_tray_uid_1(self):
        self.assertEqual(host.shell_identity(pathlib.Path("C:/any"), False), ("tsar.frame", 1))

    def test_a_walk_takes_both_from_its_state_dir(self):
        a, b = pathlib.Path("C:/walk/a"), pathlib.Path("C:/walk/b")
        aumid, uid = host.shell_identity(a, True)
        self.assertEqual(aumid, f"tsar.frame.walk.{host.state_key(a)}")
        self.assertTrue(1 < uid < 2 ** 32)
        self.assertEqual(host.shell_identity(a, True), (aumid, uid))
        other_aumid, other_uid = host.shell_identity(b, True)
        self.assertNotEqual(aumid, other_aumid)
        self.assertNotEqual(uid, other_uid)

    def test_the_mutex_name_is_unchanged(self):
        state = pathlib.Path("C:/Some/State")
        with mock.patch.object(host, "k32") as k32:
            k32.GetLastError.return_value = 0
            host.claim_instance(state)
        digest = hashlib.sha1(str(state).lower().encode()).hexdigest()[:12]
        k32.CreateMutexW.assert_called_once_with(None, False, "Local\\tsar.frame." + digest)

    def test_the_tray_sends_the_frames_own_uid(self):
        state = temp_dir(self)
        for walk in (False, True):
            with self.subTest(walk=walk), mock.patch.object(host.pw, "Shell_NotifyIcon") as notify:
                frame_for(state, walk).tray._message(0, 0)
                self.assertEqual(notify.call_args.args[1].uID, host.shell_identity(state, walk)[1])


class Reach(unittest.TestCase):
    def test_the_default_frame_keeps_the_steward_and_its_room_list(self):
        from room import switchboard_port
        frame = frame_for(temp_dir(self), False)
        self.assertEqual(frame.steward, (f"http://127.0.0.1:{switchboard_port.PORT}/",))
        self.assertEqual(frame.rooms_fn, frame._read_rooms)

    def test_a_walk_allows_and_checks_only_its_own_url_and_asks_nobody(self):
        from room import switchboard_port
        frame = frame_for(temp_dir(self), True, STAGED + "web/index.html")
        frame.window = Window(frame.url)
        with mock.patch.object(host.urllib.request, "urlopen") as urlopen:
            self.assertEqual(frame.steward, ())
            self.assertEqual(frame.live_origins(), [STAGED])
            self.assertEqual(frame.allowed(STAGED + "web/chair.html"), STAGED + "web/chair.html")
            self.assertIsNone(frame.allowed(f"http://127.0.0.1:{switchboard_port.PORT}/"))
            self.assertIsNone(frame.allowed("http://127.0.0.1:8787/"))
            self.assertTrue(frame.titled(STAGED))
        urlopen.assert_not_called()

    def test_only_the_default_frame_reads_the_registry_for_the_last_room(self):
        for walk, reads in ((False, 1), (True, 0)):
            with self.subTest(walk=walk):
                state = temp_dir(self)
                frame = frame_for(state, walk, "http://127.0.0.1:8787/")
                frame.rooms_fn = None
                with mock.patch("room.registry.load", return_value=ROOMS) as load:
                    frame.remember_page(Window(frame.url))
                self.assertEqual(frame.page, frame.url)
                self.assertEqual(load.call_count, reads)
                self.assertEqual((state / "lastroom.json").exists(), not walk)

    def test_only_the_default_frame_registers_the_aumid_and_polls_for_toasts(self):
        for walk in (False, True):
            with self.subTest(walk=walk):
                frame = frame_for(temp_dir(self), walk)
                local = temp_dir(self)
                with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), mock.patch.object(host, "_glyph") as glyph, \
                        mock.patch.object(host.toasts, "register_aumid") as register, \
                        mock.patch.object(host.toasts, "Poller") as poller:
                    frame.start_toasts()
                self.assertEqual((glyph.called, register.called, poller.called), (not walk,) * 3)
                self.assertEqual((local / "tsar").exists(), not walk)


class Launch(unittest.TestCase):
    def run_main(self, argv, trace=""):
        """main() up to the instance claim (stubbed as already held, so no Frame is built) -> (exit code, stderr, shell32)."""
        err = io.StringIO()
        with mock.patch.dict(os.environ, {host.cpu_profile.ENV: trace}), mock.patch.object(host, "shell32") as shell32, \
                mock.patch.object(host, "claim_instance", return_value=None), mock.patch.object(host.logging, "basicConfig"), \
                mock.patch("room.registry.load", side_effect=AssertionError("registry read")), contextlib.redirect_stderr(err):
            try:
                code = host.main(argv)
            except SystemExit as e:
                code = e.code
        return code, err.getvalue(), shell32

    def aumid(self, shell32):
        return shell32.SetCurrentProcessExplicitAppUserModelID.call_args.args[0]

    def test_a_walk_needs_both_an_explicit_url_and_state_dir(self):
        state = str(temp_dir(self))
        for argv in (["--walk"], ["--walk", "--url", STAGED], ["--walk", "--state-dir", state]):
            with self.subTest(argv=argv):
                code, err, shell32 = self.run_main(argv)
                self.assertEqual(code, 2)
                self.assertIn("--walk needs an explicit --url and --state-dir", err)
                shell32.SetCurrentProcessExplicitAppUserModelID.assert_not_called()

    def test_a_walk_refuses_the_traces_that_navigate_to_the_steward(self):
        argv = ["--walk", "--url", STAGED, "--state-dir", str(temp_dir(self))]
        for trace in ("load", "inval", "bisect"):
            with self.subTest(trace=trace):
                code, err, shell32 = self.run_main(argv, trace)
                self.assertEqual(code, 2)
                self.assertIn("--walk refuses TSAR_FRAME_TRACE", err)
                shell32.SetCurrentProcessExplicitAppUserModelID.assert_not_called()
        self.assertEqual(self.run_main(argv, "check")[0], 0)      # the idle trace navigates nowhere

    def test_the_launch_sets_the_walk_aumid_only_under_walk(self):
        state = temp_dir(self)
        argv = ["--url", STAGED, "--state-dir", str(state)]
        code, _, shell32 = self.run_main(argv, "load")            # the default launch still takes every trace mode
        self.assertEqual((code, self.aumid(shell32)), (0, "tsar.frame"))
        code, _, shell32 = self.run_main(["--walk", *argv])
        self.assertEqual((code, self.aumid(shell32)), (0, host.shell_identity(state.resolve(), True)[0]))


if __name__ == "__main__":
    unittest.main()
