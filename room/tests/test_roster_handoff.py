"""oc#262: the shared roster carries a seated chair's real unread and its handoff phase, and `status` serves both.

    python -m unittest room.tests.test_roster_handoff
"""
import pathlib
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS

from room import db, mcp, roster
from room.occupancy import Occupancy
from room.store import Store

ARC = "T_arc"


def occ(cand=None, prev=None, lease=None):
    """The three things handoff_phase reads: the refs, the lock and the seating record."""
    refs = {"candidate": cand, "prev": prev}
    return NS(_lock=threading.RLock(), ref=lambda chair, role="current": refs.get(role),
              seating=NS(last=lambda chair: {"prev": lease} if lease else {}))


def ref(generation, **kw):
    return NS(generation=generation, booting=kw.get("booting"), promote_ready=kw.get("promote_ready", False),
              booted_at=kw.get("booted_at"), since=5.0)


class Phase(unittest.TestCase):
    def phase(self, **kw):
        return Occupancy.handoff_phase(occ(**kw), "oc")

    def test_no_handoff_is_none(self):
        self.assertIsNone(self.phase())

    def test_a_candidate_with_no_boot_ack_is_booting_reserved_armed_or_unspawned(self):
        for kw in ({}, {"booting": {"ack": "x"}}, {"promote_ready": True}):
            with self.subTest(kw=kw):
                self.assertEqual(self.phase(cand=ref(7, **kw))["phase"], "booting")

    def test_waiting_and_promoting_need_the_boot_ack_witness(self):
        self.assertEqual(self.phase(cand=ref(7, booted_at=3.0, promote_ready=True))["phase"], "waiting")
        got = self.phase(cand=ref(7, booted_at=3.0))
        self.assertEqual((got["phase"], got["candidate_generation"]), ("promoting", 7))

    def test_lease_needs_an_open_lease_for_the_prev_generation(self):
        self.assertEqual(self.phase(prev=ref(6), lease={"lease_open": True, "generation": 6, "at": 9.0})["phase"], "lease")
        for lease in ({"lease_open": False, "generation": 6}, {"lease_open": True, "generation": 5}, None):
            with self.subTest(lease=lease):
                self.assertIsNone(self.phase(prev=ref(6), lease=lease))


class Enrich(unittest.TestCase):
    def rows(self):
        return [{"origin": "room", "chair": "oc", "session_id": "s", "state": "busy", "unread": None},
                {"origin": "room", "chair": "cc1", "session_id": None, "state": "vacant", "unread": None},
                {"origin": "relay", "chair": "cx", "session_id": "r", "unread": 4}]

    def run_(self, phase=None, req=None, unread=lambda c: 3):
        return roster.enrich_room_rows(self.rows(), unread, lambda c: phase, lambda c: req)

    def test_only_seated_room_rows_change_and_observed_state_stays(self):
        oc, vacant, relay = self.run_(phase={"phase": "lease", "candidate_generation": None, "since": 1})
        self.assertEqual((oc["unread"], oc["state"], oc["handoff"]["phase"]), (3, "busy", "lease"))
        self.assertEqual((vacant["unread"], "handoff" in vacant), (None, False))
        self.assertEqual((relay["unread"], "handoff" in relay), (4, False))

    def test_an_open_request_without_a_candidate_is_requested_or_booting(self):
        for state, want in (("pending", "requested"), ("starting", "booting"), ("recovering", "booting")):
            with self.subTest(state=state):
                self.assertEqual(self.run_(req={"state": state, "created_at": 2})[0]["handoff"]["phase"], want)

    def test_a_request_past_the_start_adds_no_phase_and_a_phase_wins(self):
        for state in ("activated", "acked", "ack_timeout"):
            with self.subTest(state=state):
                self.assertIsNone(self.run_(req={"state": state})[0]["handoff"])
        self.assertEqual(self.run_(phase={"phase": "waiting"}, req={"state": "pending"})[0]["handoff"]["phase"], "waiting")

    def test_a_bad_record_costs_the_field_not_the_roster(self):
        def boom(chair):
            raise ValueError("bad record")
        oc = self.run_(unread=boom)[0]
        self.assertEqual((oc["unread"], oc["state"]), (None, "busy"))


class StatusServesIt(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(tmp / "room.db")
        chairs = mcp.Chairs(tmp / "chair_tokens.json")
        chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=chairs, relay_root=tmp / "relay")

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def test_status_carries_activity_generation_unread_and_handoff(self):
        self.store.set_roster([{"origin": "room", "chair": "oc", "arc": ARC, "state": "busy", "activity": "busy",
                                "presence": "room", "generation": 9, "unread": 2, "declared": True,
                                "handoff": {"phase": "booting", "candidate_generation": 10, "since": 1.0}}])
        row = self.room.call("c1", "status", {})["roster"][0]
        self.assertEqual((row["activity"], row["generation"], row["unread"], row["handoff"]["phase"]),
                         ("busy", 9, 2, "booting"))


if __name__ == "__main__":
    unittest.main()
