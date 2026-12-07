"""oc#80, the usage brake (p6 §13, canon §2.9; oc g54 room:36440 on cxc2's shape room:36425; USAGE_FRESH_S room:36643).
A per-vendor ceiling on the LONG window refuses only a FRESH spawn; a resume, the boot resume and a handoff's candidate go
through; a stale or missing sample fails open, out loud; config.MAX_CHAIRS caps seatreg add and never a resume. A temp log,
seating and fake adapter: no live state is read.

    python -m unittest room.tests.test_brake
"""
import dataclasses
import pathlib
import tempfile
import unittest
from unittest import mock

from room import brake, config, context, db, mcp, roomconfig
from room.adapter import AdapterError
from room.occupancy import Occupancy
from room.seating import Seating
from room.store import Store
from room.tests.test_occupancy import ARC, FakeAdapter
from room.tests.test_seatreg import Base as SeatBase

NOW = 1_790_000_000.0
KEY = "config.USAGE_CEILINGS['codex']"


def usage(vendor="codex", pct=94.0, age=30.0):
    """The meter's collection (usage.build_usage's shape) with one reporter. Its short window is always 99%: only the
    long one may count."""
    return {"reporters": [{"id": vendor, "label": vendor.title(), "source": f"x1's {vendor} source",
                           "read_at": context.iso(NOW - age), "plan": None,
                           "windows": [{"id": "short", "label": "Session", "minutes": 300, "used_pct": 99.0, "resets_at": None},
                                       {"id": "long", "label": "Weekly", "minutes": 10080, "used_pct": pct, "resets_at": None}]}],
            "absent": {}}


class Rig(unittest.TestCase):
    """One codex chair x1 on a temp log and seating, the room's clock pinned at NOW, its ceiling 0.90."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        (self.ws / "handoff.md").write_text("h", encoding="utf-8")
        self.log = db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(dataclasses.replace(roomconfig.current(), chairs={"x1": roomconfig.Chair(vendor="codex")}))
        self.enterContext(mock.patch.dict(config.USAGE_CEILINGS, {"codex": 0.9}))
        self.a = FakeAdapter(self.ws)
        self.occ = self.new_run()

    def new_run(self):
        """One daemon run on the same disk, its boot recorded (test_occupancy.BootResume's shape)."""
        self.store = Store()
        db.replay(self.log, self.store)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", body="boot", meta={"event": "boot"})
        occ = Occupancy(self.seating, {"x1": self.a}, self.chairs, self.room, clock=lambda: NOW, stopper=lambda fn: fn())
        self.room.occupancy = occ
        occ.restore()
        return occ

    def events(self, name):
        with self.store.lock:
            evs = sorted(self.store.events.values(), key=lambda e: e["source"]["rowid"])
        return [e for e in evs if (e.get("meta") or {}).get("event") == name]

    def desk(self):
        with self.store.lock:
            return [e for e in self.store.events.values() if e.get("kind") == "ask" and "jake" in e.get("to", [])]

    def over(self):
        """x1 seated under no ceiling, then the meter fresh and past it: what every exemption starts from."""
        with mock.patch.dict(config.USAGE_CEILINGS, {"codex": None}):
            self.occ.spawn("x1", "http://o")
        self.store.set_usage(usage(pct=99.0))


class FreshSpawn(Rig):
    def test_a_fresh_spawn_past_the_ceiling_is_refused_by_name_and_nothing_starts(self):
        self.store.set_usage(usage(pct=94.0, age=30))
        with self.assertRaises(AdapterError) as cm:
            self.occ.spawn("x1", "http://o")
        self.assertEqual(cm.exception.status, 409)
        for word in ("x1", "codex", "94", "0.9", "30 s", KEY):
            self.assertIn(word, cm.exception.detail)
        self.assertEqual(self.a.spawned, [], "nothing launched")
        self.assertEqual(self.chairs.generations("x1"), set(), "no credential minted")
        (ev,) = self.events("brake_refused")
        self.assertEqual((ev["meta"]["vendor"], ev["meta"]["used_pct"], ev["meta"]["ceiling"]), ("codex", 94.0, 0.9))

    def test_it_refuses_at_the_ceiling_and_allows_under_it(self):
        self.store.set_usage(usage(pct=90.0))
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://o")
        self.store.set_usage(usage(pct=89.0))
        self.assertEqual(self.occ.spawn("x1", "http://o")["action"], "spawn")
        self.assertEqual(self.events("brake_stale"), [])

    def test_a_refused_respawn_leaves_the_current_occupant_running(self):
        self.over()
        with self.assertRaises(AdapterError):
            self.occ.spawn("x1", "http://o")
        self.assertTrue(self.a.spawned[0].alive, "the brake refuses before the old occupant is stopped")
        self.assertEqual(self.occ.ref("x1").generation, 1)

    def test_off_reads_nothing(self):
        """The default: no ceiling, so the store is never consulted and a meter in any shape is irrelevant."""
        self.store.set_usage("not a collection")
        with mock.patch.dict(config.USAGE_CEILINGS, {"codex": None}):
            self.occ.spawn("x1", "http://o")
        self.assertEqual(self.events("brake_refused") + self.events("brake_stale"), [])

    def test_a_bad_ceiling_refuses_the_spawn_naming_its_key(self):
        with mock.patch.dict(config.USAGE_CEILINGS, {"codex": 1.5}):
            with self.assertRaises(AdapterError) as cm:
                self.occ.spawn("x1", "http://o")
        self.assertIn(KEY, cm.exception.detail)
        self.assertEqual(self.a.spawned, [])


class Stale(Rig):
    def test_a_stale_sample_allows_the_spawn_and_says_so_with_value_and_age(self):
        self.store.set_usage(usage(pct=99.0, age=601))
        self.assertEqual(self.occ.spawn("x1", "http://o")["action"], "spawn")
        (ev,) = self.events("brake_stale")
        for word in ("codex", "99", "601 s"):
            self.assertIn(word, ev["body"])
        self.assertEqual(len(self.desk()), 1)

    def test_a_missing_sample_is_unavailable_and_allowed(self):
        self.store.set_usage({"reporters": [], "absent": {"codex": "no rollout carries rate_limits"}})
        self.occ.spawn("x1", "http://o")
        (ev,) = self.events("brake_stale")
        self.assertIn("unavailable", ev["body"])

    def test_one_desk_line_per_stale_episode(self):
        self.store.set_usage(usage(pct=50.0, age=900))
        self.occ.spawn("x1", "http://o")
        self.occ.spawn("x1", "http://o")
        self.assertEqual((len(self.events("brake_stale")), len(self.desk())), (2, 1), "an event each, one Desk line")
        self.store.set_usage(usage(pct=50.0, age=5))                    # a fresh sample ends the episode
        self.occ.spawn("x1", "http://o")
        self.store.set_usage(usage(pct=50.0, age=900))
        self.occ.spawn("x1", "http://o")
        self.assertEqual(len(self.desk()), 2, "a new episode, a new line")

    def test_a_vendor_with_no_ceiling_never_warns(self):
        self.store.set_usage({"reporters": [], "absent": {}})
        with mock.patch.dict(config.USAGE_CEILINGS, {"codex": None}):
            self.occ.spawn("x1", "http://o")
        self.assertEqual((self.events("brake_stale"), self.desk()), ([], []))


class Exempt(Rig):
    def test_a_resume_goes_through_past_the_ceiling(self):
        self.over()
        self.assertEqual(self.occ.spawn("x1", "http://o", resume=True)["action"], "resume")
        self.assertEqual(self.events("brake_refused"), [])

    def test_the_boot_resume_goes_through_past_the_ceiling(self):
        self.a.resumes_at_boot = True
        self.over()
        occ = self.new_run()
        self.store.set_usage(usage(pct=99.0))
        self.assertEqual(occ.resume_at_boot("http://o")["x1"]["action"], "resume")

    def test_a_handoff_candidate_goes_through_past_the_ceiling(self):
        self.over()
        self.occ.handoff("x1", "http://o", "handoff.md")
        self.assertEqual([h.generation for h in self.a.spawned], [1, 2], "the candidate launched")
        self.assertEqual(self.events("brake_refused"), [])

    def test_max_chairs_never_blocks_a_resume(self):
        self.over()
        with mock.patch.object(config, "MAX_CHAIRS", 1), mock.patch.dict(config.USAGE_CEILINGS, {"codex": None}):
            self.occ.spawn("x1", "http://o", resume=True)


class MaxChairs(SeatBase):
    """test_seatreg's four seeded seats (oc, cc1, occ, cxc2)."""

    def test_an_add_past_max_chairs_is_refused_by_name(self):
        with mock.patch.object(config, "MAX_CHAIRS", 4):
            self.refused("jake", "add", {"name": "eng_cc9", "vendor": "claude", "roles": ["ENG"]}, 409, "config.MAX_CHAIRS")
        self.assertNotIn("eng_cc9", self.on_disk())

    def test_under_the_cap_an_add_goes_through(self):
        with mock.patch.object(config, "MAX_CHAIRS", 5):
            self.seats.apply("jake", "add", {"name": "eng_cc9", "vendor": "claude", "roles": ["ENG"]})
        self.assertIn("eng_cc9", self.on_disk())

    def test_lowering_it_removes_nothing_and_blocks_no_other_op(self):
        with mock.patch.object(config, "MAX_CHAIRS", 1):
            self.seats.apply("jake", "roles", {"name": "cc1", "roles": ["ENG"]})
            self.seats.apply("jake", "remove", {"name": "occ"})
        self.assertEqual(self.on_disk(), {"oc", "cc1", "cxc2"})

    def test_a_bad_max_chairs_refuses_the_add_naming_it(self):
        for bad in (0, 2.5, True, "4"):
            with self.subTest(bad=bad), mock.patch.object(config, "MAX_CHAIRS", bad):
                self.refused("jake", "add", {"name": "eng_cc9", "vendor": "claude", "roles": ["ENG"]}, 500, "config.MAX_CHAIRS")


class Shipped(unittest.TestCase):
    def test_the_brake_ships_off_and_valid(self):
        """Default OFF, in code (oc room:36440): this landing touches no room.toml."""
        self.assertEqual(config.MAX_CHAIRS, None)
        self.assertEqual(set(config.USAGE_CEILINGS), {"claude", "codex"})
        self.assertTrue(all(v is None for v in config.USAGE_CEILINGS.values()))
        self.assertEqual(config.USAGE_FRESH_S, 600)
        brake.check()

    def test_check_names_a_bad_value(self):
        for bad in ({"codex": -0.1}, {"codex": 1.01}, {"codex": "0.9"}, {"codex": True}, {"gemini": 0.5}):
            with self.subTest(bad=bad), self.assertRaises(brake.BrakeConfigError):
                brake.check(bad)
        brake.check({"claude": 0, "codex": 1})


if __name__ == "__main__":
    unittest.main()
