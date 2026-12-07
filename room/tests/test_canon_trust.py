"""G81 Track D S2: the canon trust key file (room/canon_trust.py): one atomic mint that never replaces, a fresh read, and failures that name a
class and never the key. A synthetic folder only; the real secret folder is never read.

    python -m unittest room.tests.test_canon_trust
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from room import attest, canon_trust


class Trust(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name) / "secret"
        patch = mock.patch.object(canon_trust, "directory", lambda: self.dir)
        patch.start()
        self.addCleanup(patch.stop)
        self.file = self.dir / canon_trust.FILE

    def test_the_first_ensure_mints_64_lowercase_hex_and_leaves_no_temp(self):
        canon_trust.ensure()
        self.assertRegex(self.file.read_text(), r"[0-9a-f]{64}")
        self.assertEqual([p.name for p in self.dir.iterdir()], [canon_trust.FILE])

    def test_a_later_ensure_keeps_the_key_and_read_returns_its_proof_key(self):
        canon_trust.ensure()
        first = self.file.read_text()
        canon_trust.ensure()
        self.assertEqual(self.file.read_text(), first)
        self.assertEqual(canon_trust.read(), attest.derive(first))
        self.assertIsInstance(canon_trust.read(), attest.ProofKey)

    def test_two_racing_ensures_end_with_one_key_and_no_temp(self):
        errors = []

        def run():
            try:
                canon_trust.ensure()
            except Exception as exc:        # noqa: BLE001: the test reports any
                errors.append(exc)

        threads = [threading.Thread(target=run) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual([p.name for p in self.dir.iterdir()], [canon_trust.FILE])
        self.assertEqual(canon_trust.read(), attest.derive(self.file.read_text()))

    def test_a_present_but_bad_file_is_never_replaced(self):
        self.dir.mkdir(parents=True)
        for text, kind in (("garbage", "malformed"), ("A" * 64, "malformed"), ("a" * 63, "malformed"), ("", "malformed")):
            self.file.write_text(text)
            with self.subTest(text=text), self.assertRaises(canon_trust.TrustError) as caught:
                canon_trust.ensure()
            self.assertEqual((caught.exception.kind, self.file.read_text()), (kind, text))

    def test_a_directory_where_the_file_belongs_is_unreadable_and_nothing_is_replaced(self):
        self.file.mkdir(parents=True)
        for call in (canon_trust.ensure, canon_trust.read):
            with self.subTest(call=call.__name__), self.assertRaises(canon_trust.TrustError) as caught:
                call()
            self.assertEqual(caught.exception.kind, "unreadable")
        self.assertTrue(self.file.is_dir())

    def test_read_names_missing_and_malformed_and_never_the_key(self):
        with self.assertRaises(canon_trust.TrustError) as caught:
            canon_trust.read()
        self.assertEqual((caught.exception.kind, str(caught.exception)), ("missing", "canon trust key unavailable: missing"))
        self.dir.mkdir(parents=True)
        secret = "q" * 64
        self.file.write_text(secret)
        with self.assertRaises(canon_trust.TrustError) as caught:
            canon_trust.read()
        self.assertNotIn(secret, str(caught.exception))

    def test_a_link_failure_fails_closed_and_removes_only_our_own_temp(self):
        self.dir.mkdir(parents=True)
        foreign = self.dir / f"{canon_trust.FILE}.999.deadbeef.tmp"
        foreign.write_text("someone else's")
        with mock.patch.object(canon_trust.os, "link", side_effect=PermissionError("no")), self.assertRaises(canon_trust.TrustError) as caught:
            canon_trust.ensure()
        self.assertEqual(caught.exception.kind, "unwritable")
        self.assertFalse(self.file.exists())
        self.assertEqual([p.name for p in self.dir.iterdir()], [foreign.name])
        self.assertEqual(foreign.read_text(), "someone else's")

    def test_losing_the_race_uses_the_winners_bytes_and_does_not_overwrite(self):
        self.dir.mkdir(parents=True)
        real_link = os.link

        def winner_first(src, dst):
            pathlib.Path(dst).write_text("c" * 64)       # another switchboard links its key just before ours
            return real_link(src, dst)                   # ours then fails with FileExistsError

        with mock.patch.object(canon_trust.os, "link", winner_first):
            canon_trust.ensure()
        self.assertEqual(self.file.read_text(), "c" * 64)
        self.assertEqual([p.name for p in self.dir.iterdir()], [canon_trust.FILE])


class Forwarder(unittest.TestCase):
    """P49-26: the canon forwarder runs on a box with no room, so canon_trust must not reach resolve/config (config needs a room)."""

    def test_directory_equals_the_resolve_spelling_it_replaced(self):
        from room import resolve
        self.assertEqual(os.path.normcase(canon_trust.directory()), os.path.normcase(resolve.switchboard_secret_dir()))
        self.assertEqual(canon_trust.directory().name, "switchboard_secret")

    def test_a_bare_profile_imports_the_forwarder_without_resolve_or_config(self):
        bare = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(bare.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        env.update(LOCALAPPDATA=bare.name, USERPROFILE=bare.name, HOME=bare.name)          # no machine\rooms.json anywhere
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import room.canon_stdio; "
                "bad = [m for m in ('room.resolve', 'room.config') if m in sys.modules]; "
                "sys.exit('imported ' + ','.join(bad) if bad else 0)")
        done = subprocess.run([sys.executable, "-c", code, str(pathlib.Path(__file__).resolve().parents[2])],
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-400:] or done.stdout[-400:])


if __name__ == "__main__":
    unittest.main()
