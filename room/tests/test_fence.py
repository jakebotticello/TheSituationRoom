"""room/fence.py: the shared own-folder fences (plain path, marker read and write, read-only retry).

    python -m unittest room.tests.test_fence
"""
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

from room import fence


class Fence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = pathlib.Path(tmp.name).resolve()

    def test_plain_takes_a_directory_or_file_as_asked_and_names_the_rest(self):
        folder, file = self.top / "d", self.top / "f.txt"
        folder.mkdir()
        file.write_text("x", encoding="utf-8")
        fence.plain(folder)
        fence.plain(file, False)
        for path, directory in ((file, True), (folder, False), (self.top / "missing", True)):
            with self.subTest(path=path.name, directory=directory), self.assertRaises(fence.FenceError):
                fence.plain(path, directory)

    @unittest.skipUnless(os.name == "nt", "directory junctions")
    def test_plain_refuses_a_junction(self):
        target, link = self.top / "t", self.top / "link"
        target.mkdir()
        self.assertEqual(subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode, 0)
        with self.assertRaisesRegex(fence.FenceError, "link or junction"):
            fence.plain(link)

    def test_marker_reads_an_object_and_refuses_the_rest(self):
        path = self.top / "m.json"
        fence.write(path, {"a": 1})
        self.assertEqual(fence.marker(path, 100), {"a": 1})
        self.assertEqual(list(self.top.iterdir()), [path])            # the swap leaves no .tmp behind
        for text, why in (("x" * 101, "over 100"), ("{", "unreadable"), (json.dumps([1]), "not an object")):
            with self.subTest(why=why):
                path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(fence.FenceError, why):
                    fence.marker(path, 100)

    def test_clear_readonly_retries_once_and_raises_anything_else(self):
        path = self.top / "ro.txt"
        path.write_text("x", encoding="utf-8")
        os.chmod(path, stat.S_IREAD)
        fence.clear_readonly(os.remove, str(path), PermissionError(5, "denied"))
        self.assertFalse(path.exists())
        with self.assertRaises(FileNotFoundError):
            fence.clear_readonly(os.remove, str(path), FileNotFoundError())


if __name__ == "__main__":
    unittest.main()
