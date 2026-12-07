"""snapshot.snapshot_doc (oc#45 slice 1; occ room:11984 + cxc2 room:11996, the one reader): a document is read ONCE,
as a regular file with no link or reparse point anywhere on its path, its size in (0, cap], and its identity the same
before and after the read. Every refusal names why. Temp files only.

    python -m unittest room.tests.test_snapshot
"""
import hashlib
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import snapshot
from room.snapshot import SnapshotError, snapshot_doc


class SnapshotDoc(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name).resolve()
        self.doc = self.dir / "handoff.md"
        self.doc.write_bytes(b"# handoff\nwhat is done\n")

    def tearDown(self):
        self._tmp.cleanup()

    def refused(self, path, cap=1024, why=None):
        with self.assertRaises(SnapshotError) as cm:
            snapshot_doc(str(path), cap)
        if why:
            self.assertIn(why, str(cm.exception))
        return cm.exception

    def test_a_regular_file_is_read_once_with_its_identity(self):
        snap = snapshot_doc(str(self.doc), 1024)
        data = self.doc.read_bytes()
        self.assertEqual(snap["bytes"], data)
        self.assertEqual(snap["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(snap["size"], len(data))
        self.assertEqual(os.path.normcase(snap["path"]), os.path.normcase(str(self.doc)))
        st = os.stat(self.doc)
        self.assertEqual(snap["id"], [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns])

    def test_missing_directory_empty_and_oversize_are_refused(self):
        self.refused(self.dir / "nope.md", why="missing")
        self.refused(self.dir, why="not a regular file")
        empty = self.dir / "empty.md"
        empty.write_bytes(b"")
        self.refused(empty, why="empty")
        self.refused(self.doc, cap=4, why="over the")
        self.assertEqual(snapshot_doc(str(self.doc), self.doc.stat().st_size)["size"], self.doc.stat().st_size)  # cap is inclusive

    def test_a_file_link_is_refused(self):
        link = self.dir / "link.md"
        try:
            os.symlink(self.doc, link)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"no symlink privilege here: {e}")
        self.refused(link, why="link")

    def test_a_directory_link_on_the_path_is_refused(self):
        real = self.dir / "real"
        real.mkdir()
        (real / "doc.md").write_bytes(b"x")
        via = self.dir / "via"
        try:
            os.symlink(real, via, target_is_directory=True)
        except (OSError, NotImplementedError):
            if os.name != "nt":
                self.skipTest("no directory link here")
            import subprocess
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(via), str(real)], capture_output=True)
            if r.returncode:
                self.skipTest(f"no junction here: {r.stderr!r}")
        self.refused(via / "doc.md", why="link")

    def test_a_reparse_point_attribute_is_refused(self):
        # A reparse point that is not a symlink (an app-exec link, a dedup stub) still reads as one by its attribute.
        real = os.lstat

        def lstat(p, *a, **k):
            st = real(p, *a, **k)
            if os.path.normcase(str(p)) != os.path.normcase(str(self.doc)):
                return st
            fake = mock.Mock(wraps=st)
            for f in ("st_mode", "st_dev", "st_ino", "st_size", "st_mtime_ns"):
                setattr(fake, f, getattr(st, f))
            fake.st_file_attributes = snapshot.REPARSE_POINT
            return fake
        with mock.patch.object(snapshot, "_lstat", lstat):
            self.refused(self.doc, why="reparse point")

    def test_a_file_that_changes_during_the_read_is_refused(self):
        real = snapshot._read

        def read(fd, n):
            data = real(fd, n)
            with open(self.doc, "ab") as fh:
                fh.write(b"appended mid-read\n")
            return data
        with mock.patch.object(snapshot, "_read", read):
            self.refused(self.doc, why="changed while it was read")

    def test_a_file_swapped_between_the_check_and_the_open_is_refused(self):
        other = self.dir / "other.md"
        other.write_bytes(b"# other\n")
        real = snapshot._open

        def swap(p):
            os.replace(other, self.doc)                 # a different file (another inode) now sits at the path
            return real(p)
        with mock.patch.object(snapshot, "_open", swap):
            self.refused(self.doc, why="changed while it was read")


if __name__ == "__main__":
    unittest.main()
