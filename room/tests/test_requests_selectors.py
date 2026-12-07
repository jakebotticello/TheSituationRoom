"""Requests.get and open_for select from the cached table and copy only what they return (#154: the roster and bridge
passes deep-copied every request ever filed). Same answers as the old _all()-based selectors, detached results, and a
later write is visible.

    python -m unittest room.tests.test_requests_selectors
"""
import copy
import pathlib
import tempfile
import unittest

from room import jsonstore
from room.requests import TERMINAL, Requests


def row(rid, chair, state, created):
    return {"id": rid, "chair": chair, "state": state, "created_at": created,
            "marks": [{"state": state, "at": created}], "doc": {"path": "p", "sha256": "ab", "size": 1}}


ROWS = [row("a", "x1", "pending", 5.0), row("b", "x1", "wrapped", 1.0), row("c", "x2", "starting", 2.0),
        row("d", "x1", "activated", 5.0), row("e", "x1", "failed", 3.0), row("f", "x1", "recovering", 4.0)]


class Selectors(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "requests.json"
        self.reqs = Requests(None, None, "http://o", path=self.path)
        self.put(ROWS)

    def put(self, rows):
        jsonstore.write_atomic(self.path, {"requests": {r["id"]: copy.deepcopy(r) for r in rows}, "holds": {}})

    def old_open_for(self, chair):
        return sorted((r for r in self.reqs._all().values() if r["chair"] == chair and r["state"] not in TERMINAL),
                      key=lambda r: r["created_at"])

    def test_open_for_matches_the_old_selector_including_ties(self):
        for chair in ("x1", "x2", "nobody"):
            self.assertEqual(self.reqs.open_for(chair), self.old_open_for(chair))
        self.assertEqual([r["id"] for r in self.reqs.open_for("x1")], ["f", "a", "d"])     # a and d tie at 5.0, file order

    def test_get_matches_and_a_missing_id_is_none(self):
        for r in ROWS:
            self.assertEqual(self.reqs.get(r["id"]), r)
        self.assertIsNone(self.reqs.get("zz"))

    def test_a_missing_file_reads_empty(self):
        reqs = Requests(None, None, "http://o", path=self.path.with_name("none.json"))
        self.assertEqual(reqs.open_for("x1"), [])
        self.assertIsNone(reqs.get("a"))

    def test_mutating_a_result_leaves_the_cache_and_later_reads_alone(self):
        got = self.reqs.open_for("x1")
        got[0]["marks"].append({"state": "junk"})
        got[0]["doc"]["size"] = 99
        got[0]["state"] = "wrapped"
        got.pop()
        one = self.reqs.get("a")
        one["marks"].clear()
        one["doc"]["path"] = "changed"
        self.assertEqual(self.reqs.open_for("x1"), self.old_open_for("x1"))
        self.assertEqual(self.reqs.get("a"), ROWS[0])
        self.assertEqual(self.reqs.get("f"), ROWS[5])

    def test_a_write_then_reload_is_visible(self):
        self.reqs.open_for("x1")                                    # warm the cache
        reqs = self.reqs._all()
        reqs["a"]["state"] = "cancelled"
        reqs["g"] = row("g", "x1", "pending", 9.0)
        self.reqs._save(reqs)
        self.assertEqual([r["id"] for r in self.reqs.open_for("x1")], ["f", "d", "g"])
        self.assertEqual(self.reqs.get("a")["state"], "cancelled")
        self.assertEqual(self.reqs.get("g")["created_at"], 9.0)


if __name__ == "__main__":
    unittest.main()
