"""A fresh main-tree landing receipt becomes a Test Board update."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from room.store import Store
from room.testboard import TestBoard
from room.testpublish import publish


class Publish(unittest.TestCase):
    def test_green_main_run_replaces_the_row_and_emits_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "board"
            receipt_path = root / "receipt.json"
            now = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
            receipt = {"checkout": str(root), "ran_at": (now - timedelta(minutes=1)).isoformat(),
                       "passed": 2, "total": 2, "ok": True, "revision": "a" * 40, "dirty": False}
            receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
            store = Store()
            sub = store.subscribe()
            board = TestBoard(store, root=out)
            try:
                row = publish(receipt_path, "a" * 40, out, repo=root, now=now)
                self.assertEqual((row["suite"], row["passed"], row["total"], row["revision"]),
                                 ("room.landing", 2, 2, "a" * 40))
                self.assertTrue(board.pass_())
                self.assertEqual(sub.get_nowait()[0], "tests")
                self.assertEqual(store.state()["tests"][0]["ok"], True)
                self.assertEqual(sub.get_nowait(), ("tests_by_arc", {board.arc: store.state()["tests"]}))

                receipt["passed"] = receipt["total"] = 3
                receipt["revision"] = "b" * 40
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                publish(receipt_path, "b" * 40, out, repo=root, now=now)
                self.assertTrue(board.pass_())
                event, rows = sub.get_nowait()
                self.assertEqual(event, "tests")
                self.assertEqual((rows[0]["passed"], rows[0]["revision"]), (3, "b" * 40))
                self.assertEqual(sub.get_nowait(), ("tests_by_arc", {board.arc: rows}))
                self.assertEqual(len(store.state()["tests"]), 1)
            finally:
                store.unsubscribe(sub)

    def test_refuses_stale_red_and_worktree_receipts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipt_path = root / "receipt.json"
            out = root / "board"
            now = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
            receipt = {"checkout": str(root), "ran_at": (now - timedelta(hours=3)).isoformat(),
                       "passed": 1, "total": 1, "ok": True, "revision": "a" * 40, "dirty": False}
            def attempt():
                receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                with self.assertRaises(ValueError):
                    publish(receipt_path, "a" * 40, out, repo=root, now=now)
                self.assertFalse(out.exists())
            attempt()
            receipt["ran_at"] = now.isoformat()
            receipt["ok"] = False
            attempt()
            receipt["ok"] = True
            receipt["checkout"] = str(root / "worktree")
            attempt()

    def test_refuses_another_revisions_or_a_dirty_or_unstamped_receipt(self):
        """P37-6 R30: a recent green receipt is never relabelled as another sha's, nor a dirty tree's, nor an unstamped one's."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipt_path = root / "receipt.json"
            out = root / "board"
            now = datetime(2026, 9, 28, 12, tzinfo=timezone.utc)
            good = {"checkout": str(root), "ran_at": now.isoformat(), "passed": 1, "total": 1, "ok": True,
                    "revision": "a" * 40, "dirty": False}
            for change in ({"revision": "b" * 40}, {"dirty": True}, {"revision": None}, {"dirty": None}):
                receipt_path.write_text(json.dumps(dict(good, **change)), encoding="utf-8")
                with self.assertRaises(ValueError, msg=change):
                    publish(receipt_path, "a" * 40, out, repo=root, now=now)
                self.assertFalse(out.exists())
            unstamped = {k: v for k, v in good.items() if k not in ("revision", "dirty")}
            receipt_path.write_text(json.dumps(unstamped), encoding="utf-8")
            with self.assertRaises(ValueError):
                publish(receipt_path, "a" * 40, out, repo=root, now=now)
            receipt_path.write_text(json.dumps(good), encoding="utf-8")
            self.assertEqual(publish(receipt_path, "a" * 40, out, repo=root, now=now)["revision"], "a" * 40)


if __name__ == "__main__":
    unittest.main()
