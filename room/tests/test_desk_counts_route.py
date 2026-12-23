"""GET /api/state.desk_shadow carries the arc's jake_asks and answer_refs counts (oc 200570), read on the room's own log."""
import json
import pathlib
import sqlite3
import tempfile
import threading
import unittest
import urllib.request

from room import db, mcp, scanprobe
from room.server import make_server
from room.store import Store

ARC = "T_arc"


class DeskCountsRoute(unittest.TestCase):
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

    def state(self):
        with urllib.request.urlopen(urllib.request.Request(self.url + "/api/state", headers={"X-Room-Token": "tok"}), timeout=10) as r:
            return json.loads(r.read())

    def test_the_counts_ride_with_the_tally(self):
        self.log.append(frm="eng_cc1", to=["jake"], kind="ask", arc=ARC, body="- D1: a")
        self.log.append(frm="jake", to=["eng_cc1"], kind="answer", arc=ARC, refs=["room:1"], meta={"tag": "D1"})
        shadow = self.state()["desk_shadow"]
        self.assertEqual((shadow["jake_asks"], shadow["answer_refs"], shadow["compared"]), (1, 1, 0))

    def test_the_counts_never_wait_on_the_writer_lock(self):
        """P54-50: desk_counts reads on the cold-read connection, so a writer holding `_lock` does not stall /api/state."""
        self.log.append(frm="eng_cc1", to=["jake"], kind="ask", arc=ARC, body="- D1: a")
        got = []
        t = threading.Thread(target=lambda: got.append(self.log.desk_counts(ARC)))
        with self.log._lock:
            t.start()
            t.join(2)
            finished = not t.is_alive()
        t.join(5)
        self.assertTrue(finished, "desk_counts waited for the writer lock")
        self.assertEqual(got, [{"jake_asks": 1, "answer_refs": 0}])

    def held_run(self, lock, probe=None, hold=0.0, join=2):
        """desk_counts(ARC) on its own thread while this one holds `lock` for `hold` s (or the whole join): -> (finished while held, result)."""
        got, args = [], (ARC,) if probe is None else (ARC, probe)
        t = threading.Thread(target=lambda: got.append(self.log.desk_counts(*args)))
        with lock:
            t.start()
            t.join(join if not hold else hold)
            finished = not t.is_alive()
        t.join(5)
        return finished, got

    def test_the_counts_never_wait_on_the_cold_read_lock(self):
        """P54-50 Fix 7: a cold scan holding `_read_lock` (jake_asks_all, a q= scan, a transcript read) does not stall the counts."""
        self.log.append(frm="eng_cc1", to=["jake"], kind="ask", arc=ARC, body="- D1: a")
        finished, got = self.held_run(self.log._read_lock)
        self.assertTrue(finished, "desk_counts waited for the cold-read lock")
        self.assertEqual(got, [{"jake_asks": 1, "answer_refs": 0}])

    def test_a_probe_is_told_the_wait_for_the_counts_lock_apart_from_the_query(self):
        probe = scanprobe.Probe({})
        finished, got = self.held_run(self.log._count_lock, probe, hold=0.2)
        self.assertFalse(finished, "the counts wait while another holds their own lock")
        self.assertEqual(got, [{"jake_asks": 0, "answer_refs": 0}])
        self.assertGreaterEqual(probe.laps["counts_acquire"], 0.15)
        self.assertLess(probe.laps["counts_query"], probe.laps["counts_acquire"])

    def test_a_raise_under_the_lock_still_tells_the_probe_and_the_next_call_works(self):
        class Boom:
            def execute(self, *a):
                raise RuntimeError("boom")
        probe, real = scanprobe.Probe({}), self.log._count_conn
        self.log._count_conn = Boom()
        try:
            with self.assertRaises(RuntimeError):
                self.log.desk_counts(ARC, probe)
        finally:
            self.log._count_conn = real
        self.assertEqual(sorted(probe.laps), ["counts_acquire", "counts_query"])
        self.assertEqual(self.log.desk_counts(ARC), {"jake_asks": 0, "answer_refs": 0})

    def test_close_closes_the_counts_connection_too(self):
        self.log.close()
        for conn in (self.log._count_conn, self.log._read_conn, self.log._conn):
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_a_failing_count_names_itself_and_never_fails_the_route(self):
        self.log.desk_counts = lambda arc, probe=None: 1 / 0
        state = self.state()
        self.assertNotIn("jake_asks", state["desk_shadow"])
        self.assertIn("ZeroDivisionError", state["errors"]["desk_shadow"]["detail"])
