"""P55-3 rank 5: `steward_read` is a capped kind (eviction.CAPPED). A Steward read's record leaves the Store's memory past
the cap, and every reader of the stream still gets it, read back from SQLite.

    python -m unittest room.tests.test_steward_read_cap
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, eviction, mcp
from room.store import Store, StoreError

ARC = "HARNESS_tsar"
KEY = ("event", "steward_read")


class StewardReadCap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)                     # registered first, so it runs after the log closes
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store, self.whole = Store(), Store()        # whole: the uncapped control, fed the same events in the same order
        with mock.patch.multiple(eviction, CAP=2, HYSTERESIS=0), \
                mock.patch("room.steward.is_steward_room", return_value=False):
            eviction.register(self.store, self.log)
        eviction.settle(self.store)
        self.ids = []
        for i in range(6):
            ev = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body=f"steward brief row{i}",
                           meta={"event": "steward_read", "receipt_id": f"{i:032x}", "kind": "brief", "ms": i, "sections": {}})
            self.whole.upsert_event(ev)
            self.ids.append(ev["id"])

    def test_only_the_newest_stay_hot_and_the_bucket_refuses(self):
        self.assertNotIn(KEY, self.store._eager_keys)
        self.assertEqual(list(self.store.events), self.ids[-2:])
        with self.assertRaises(StoreError):
            self.store.bucket(KEY)

    def test_an_old_row_reads_as_it_did_uncapped(self):
        self.assertEqual(self.store.get(self.ids[0]), self.whole.get(self.ids[0]))
        for args in ({}, {"since": 0}, {"q": "row0"}):
            with self.subTest(args=args):
                got, want = (mcp.log_page(store, args, ARC) for store in (self.store, self.whole))
                self.assertIn(self.ids[0], [e["id"] for e in want["events"]])
                self.assertEqual((got["events"], got["cursor"]), (want["events"], want["cursor"]))


if __name__ == "__main__":
    unittest.main()
