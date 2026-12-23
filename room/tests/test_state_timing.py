"""GET /api/state carries a Server-Timing header naming each handler step (P54-50), so a slow read says whether it waited for the
Store lock, built the snapshot, ran the counts, delivery or mail reads or encoded the body."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.request

from room import db, mcp, scanprobe
from room.server import make_server
from room.store import Store

ARC = "T_arc"
NESTED = scanprobe.LAPS                       # the two scans and their parts INSIDE the delivery lap: never added to the other laps
STEPS = ("counts", *scanprobe.COUNT_LAPS, "lock", "build", "delivery", "mail", *NESTED, "rest", "encode")   # COUNT_LAPS: INSIDE counts


class StateTiming(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.srv = make_server(self.store, "tok", port=0, room=mcp.Room(self.store, self.log, ARC))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def get(self):
        with urllib.request.urlopen(urllib.request.Request(self.url + "/api/state", headers={"X-Room-Token": "tok"}), timeout=10) as r:
            return r.headers, json.loads(r.read())

    def test_every_step_is_named_with_a_duration(self):
        headers, state = self.get()
        steps = dict(part.split(";dur=") for part in headers["Server-Timing"].split(", "))
        self.assertEqual(tuple(steps), STEPS)
        self.assertTrue(all(float(v) >= 0 for v in steps.values()))
        self.assertLessEqual(float(steps["unresolved"]) + float(steps["unconfirmed"]), float(steps["delivery"]) + 0.05)   # nested in delivery
        self.assertLessEqual(float(steps["counts_acquire"]) + float(steps["counts_query"]), float(steps["counts"]) + 0.05)   # nested in counts
        self.assertIn("boot_id", state)                          # the body is still the state, not a timing wrapper

    def test_counts_and_samples_ride_in_desc_never_dur_and_name_no_batch_or_mail_id(self):
        import types
        room = self.srv.room
        room.occupancy = types.SimpleNamespace(adapters={"c1": 1, "c2": 1})
        headers, _ = self.get()
        parts = headers["Server-Timing"].split(", ")
        desc = dict(p.split(';desc="') for p in parts if ';desc="' in p)
        self.assertEqual(desc["open_claims"], 'c1=0 c2=0 hit=0 miss=0 cold=0"')
        self.assertEqual([p.split(";")[0] for p in parts if ";dur=" in p], list(STEPS))      # every dur entry is a lap, no count in one
        self.assertNotIn("room:", headers["Server-Timing"])

    def test_the_store_reports_its_lock_wait_apart_from_the_build(self):
        timing = {}
        self.store.state(timing)
        self.assertEqual(sorted(timing), ["build", "lock"])
        held = {}
        with self.store.lock:
            t = threading.Thread(target=lambda: self.store.state(held))
            t.start()
            t.join(0.2)
            self.assertTrue(t.is_alive(), "the read waits while another holds the lock")
        t.join(5)
        self.assertGreaterEqual(held["lock"], 0.15)
        self.assertLess(held["build"], held["lock"])


if __name__ == "__main__":
    unittest.main()
