"""orch#53 S6: the canon forwarder's stable launcher follows app\\current.txt at each launch and refuses by name, never importing."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

from room import canon_stdio_launch

SHA_A, SHA_B = "a" * 40, "b" * 40
FAKE = ("import pathlib\n"
        "pathlib.Path(__file__).with_name('imported.txt').write_text('yes')\n"
        "def main():\n"
        "    print('forwarder ' + pathlib.Path(__file__).resolve().parents[1].name)\n"
        "    return 0\n")


class Launcher(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = pathlib.Path(tmp.name)
        shutil.copyfile(canon_stdio_launch.__file__, self.app / "canon_stdio.py")

    def version(self, sha, marker=True, forwarder=True):
        room = self.app / sha / "room"
        room.mkdir(parents=True)
        (room / "__init__.py").write_text("")
        if forwarder:
            (room / "canon_stdio.py").write_text(FAKE)
        if marker:
            (self.app / sha / "INSTALLED_REF").write_text(sha + "\n")
        return room

    def point(self, text):
        (self.app / "current.txt").write_text(text, encoding="ascii")

    def run_it(self):
        return subprocess.run([sys.executable, "-I", str(self.app / "canon_stdio.py")], capture_output=True, text=True, timeout=60)

    def refused(self, why):
        done = self.run_it()
        self.assertEqual((done.returncode, done.stdout), (3, ""))
        self.assertRegex(done.stderr, "^canon_stdio: .*" + why)
        self.assertEqual(list(self.app.glob("*/room/imported.txt")), [])             # nothing was imported

    def test_runs_the_selected_versions_forwarder_and_follows_a_changed_pointer(self):
        self.version(SHA_A)
        self.version(SHA_B)
        self.point(SHA_A + "\n")
        first = self.run_it()
        self.assertEqual((first.returncode, first.stdout, first.stderr), (0, f"forwarder {SHA_A}\n", ""))
        self.point(SHA_B + "\n")
        self.assertEqual(self.run_it().stdout, f"forwarder {SHA_B}\n")

    def test_a_missing_pointer_is_refused(self):
        self.version(SHA_A)
        self.refused("current.txt unreadable")

    def test_a_malformed_pointer_is_refused(self):
        self.version(SHA_A)
        for text in ("", "abc123\n", SHA_A.upper() + "\n", "g" * 40 + "\n", "..\\x\n", SHA_A + "\n" + SHA_B + "\n", "\xe9" * 40):
            with self.subTest(text=text):
                (self.app / "current.txt").write_bytes(text.encode("latin-1"))
                self.refused("current.txt is not one full sha|current.txt unreadable")

    def test_a_version_without_the_installed_ref_marker_is_refused(self):
        self.version(SHA_A, marker=False)
        self.point(SHA_A + "\n")
        self.refused("no INSTALLED_REF")

    def test_a_version_without_the_forwarder_is_refused(self):
        self.version(SHA_A, forwarder=False)
        self.point(SHA_A + "\n")
        self.refused("no room/canon_stdio.py")

    def test_a_named_version_that_is_not_there_is_refused(self):
        self.point(SHA_A + "\n")
        self.refused("no INSTALLED_REF")


if __name__ == "__main__":
    unittest.main()
