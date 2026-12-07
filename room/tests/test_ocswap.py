"""oc#264, the owner replaces or re-models a LIVE OC (REV room:278863, 281106; OC GO room:281166).

The pick is pending (requests.py); the candidate boots on its OWN adapter while the registry and `adapters[chair]` stay the
predecessor's (occupancy.py); both change together only at a durable promotion that a crash or a failed write undoes
(seatreg.py). Fakes only.

    python -m unittest room.tests.test_ocswap
"""
import dataclasses
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

from room import db, mcp, roomconfig, seatreg
from room.adapter import AdapterError
from room.occupancy import Occupancy
from room.seating import Seating
from room.store import Store
from room.tests.test_occupancy import FakeAdapter
from room.tests.test_seatreg import Base

ARC = "T_arc"


class Promotion(unittest.TestCase):
    """A real Occupancy over two fake adapters: the chair's codex one, and the target's claude one."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.ws = self.dir / "work"
        self.ws.mkdir()
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.chairs = mcp.Chairs(self.dir / "chair_tokens.json")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=self.chairs)
        self.seating = Seating(self.dir / "seating.json", chairs=("x1",), arc=ARC)
        self.seating.workspace = lambda chair: str(self.ws)
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        roomconfig.freeze(roomconfig.RoomConfig(chairs={"x1": roomconfig.Chair(vendor="codex", roles=("OC",))}))
        self.old, self.new = FakeAdapter(self.ws), FakeAdapter(self.ws)
        self.old.vendor, self.new.vendor = "codex", "claude"
        self.occ = Occupancy(self.seating, {"x1": self.old}, self.chairs, self.room, stopper=lambda fn: fn())
        self.room.occupancy = self.occ
        self.published, self.dropped, self.built, self.publish_fails, self.published_by = [], [], [], [], []
        self.occ.build_adapter = lambda chair, launch: (self.built.append(launch), self.new)[1]
        self.occ.publish = self.publish
        self.occ.drop_adapter = lambda chair, a: self.dropped.append(a)
        self.occ.spawn("x1", "http://o")                       # generation 1 on the old adapter
        self.launch = roomconfig.chair_row(roomconfig.Chair(vendor="claude", roles=("OC",)))
        self.doc = {"path": str(self.ws / "h.md"), "sha256": "a" * 64, "bytes": 1, "request": "rq-1"}

    def publish(self, chair, launch, check, by=None):
        if self.publish_fails and self.publish_fails.pop(0):
            raise seatreg.SeatError(503, "registry busy")
        self.published.append((launch["vendor"], check))
        self.published_by.append(by)
        cfg = roomconfig.current()
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, chair: roomconfig.parse_chair(chair, launch)}))

    def hand_off(self, by=None):
        return self.occ.handoff("x1", "http://o", self.doc, busy_ok=True, target=self.launch, target_by=by)

    def test_p3719_the_frozen_targets_provenance_reaches_the_promotion_publish_and_not_the_rollback(self):
        self.new.new_state = "starting"
        self.hand_off("steward")
        self.assertEqual(self.published_by, [])
        self.new.states[id(self.new.spawned[0])] = "idle"
        self.occ._advance("x1")
        self.assertEqual(self.published_by, ["steward"], "the promotion carries the candidate's own provenance")

    def test_p3719_a_rollback_publish_carries_no_provenance(self):
        with patch.object(self.seating, "record", side_effect=OSError("disk full")):
            self.hand_off("jake")
        self.assertEqual(self.published_by, ["jake", None])

    def events(self, name):
        with self.store.lock:
            return [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def registry_vendor(self):
        return roomconfig.current().chairs["x1"].vendor

    def test_the_candidate_boots_on_its_own_adapter_and_only_the_promotion_publishes(self):
        self.new.new_state = "starting"
        self.hand_off()
        self.assertEqual((self.built, len(self.new.spawned), len(self.old.spawned)), ([self.launch], 1, 1))
        self.assertEqual((self.registry_vendor(), self.occ.adapters["x1"] is self.old, self.published), ("codex", True, []))
        self.new.states[id(self.new.spawned[0])] = "idle"
        self.occ._advance("x1")
        self.assertEqual((self.registry_vendor(), self.published), ("claude", [("claude", True)]))
        self.assertIs(self.occ.adapters["x1"], self.new)
        self.assertIs(self.occ.ref("x1", "prev").adapter, self.old, "the predecessor keeps the vendor it ran on")
        row = self.seating.last("x1")
        self.assertEqual((row["launch"]["vendor"], row["prev"]["launch"]["vendor"], "promotion" in row),
                         ("claude", "codex", False))

    def test_a_refused_registry_write_keeps_the_old_oc(self):
        self.publish_fails = [True]
        self.hand_off()
        self.assertEqual((self.occ.generation("x1"), self.registry_vendor(), self.occ.adapters["x1"] is self.old),
                         (1, "codex", True))
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.assertIsNone(self.seating.last("x1").get("promotion"))
        self.assertIn("promotion failed", self.events("occupant_candidate_failed")[-1]["meta"]["why"])

    def test_a_target_adapter_follows_the_current_row_only_after_durable_promotion(self):
        self.new.promoted = Mock(side_effect=lambda: self.assertEqual(self.registry_vendor(), "claude"))
        self.new.new_state = "starting"
        self.hand_off()
        self.new.promoted.assert_not_called()
        self.new.states[id(self.new.spawned[0])] = "idle"
        self.occ._advance("x1")
        self.new.promoted.assert_called_once_with()
        self.assertIs(self.occ.adapters["x1"], self.new)

    def test_a_failed_seating_write_after_the_registry_save_puts_the_old_row_back(self):
        with patch.object(self.seating, "record", side_effect=OSError("disk full")):
            self.hand_off()
        self.assertEqual(self.published, [("claude", True), ("codex", False)])
        self.assertEqual((self.registry_vendor(), self.occ.generation("x1"), self.occ.adapters["x1"] is self.old),
                         ("codex", 1, True))
        self.assertIsNone(self.seating.last("x1").get("promotion"))

    def test_a_rollback_that_cannot_finish_keeps_the_recovery_point_and_says_so(self):
        self.publish_fails = [False, True]
        with patch.object(self.seating, "record", side_effect=OSError("disk full")):
            self.hand_off()
        promo = self.seating.last("x1")["promotion"]
        self.assertEqual((promo["generation"], promo["old"]["vendor"], promo["target"]["vendor"]), (2, "codex", "claude"))
        self.assertEqual(len(self.events("promotion_rollback_failed")), 1)

    def test_a_failed_boot_releases_the_adapter_and_keeps_the_old_oc(self):
        self.new.fail = "no such model"
        with self.assertRaises(AdapterError):
            self.hand_off()
        self.assertEqual((self.dropped, self.occ.generation("x1"), self.occ.adapters["x1"] is self.old),
                         ([self.new], 1, True))
        self.assertEqual(self.published, [])

    def test_oc264_a_non_adapter_error_from_the_target_start_clears_the_slot_and_is_re_raised(self):
        """f-r occupancy F3: handoff caught only AdapterError, so any other failure left the reservation, the credential and
        the built adapter stuck. The reason must also render without `.detail`, which only an AdapterError has."""
        self.new.spawn = Mock(side_effect=RuntimeError("boom"))
        with self.assertRaises(RuntimeError) as cm:
            self.hand_off()
        self.assertEqual(str(cm.exception), "boom", "the original exception, not a logging error")
        self.assertIsNone(self.occ.ref("x1", "candidate"))
        self.assertEqual((self.dropped, self.occ.generation("x1"), self.occ.adapters["x1"] is self.old), ([self.new], 1, True))
        self.assertNotIn(2, self.chairs.generations("x1"), "the candidate's credential is revoked")
        failed = self.events("occupant_candidate_failed")[-1]["meta"]
        self.assertEqual(failed["generation"], 2)
        self.assertIn("RuntimeError: boom", failed["why"])

    def test_oc264_a_failed_candidate_is_stopped_without_the_other_vendors_handles(self):
        """f-r occupancy F1: a pane adapter's stop reads every `others` handle as a runtime dict; a Codex sibling's handle
        (the swap's predecessor) crashed it after the pane was dead."""
        seen = []
        real = self.new.stop
        self.new.stop = lambda h, others=(): (seen.append(list(others)), real(h, others))[1]
        self.publish_fails = [True]
        self.hand_off()
        self.assertEqual(seen, [[]], "the Codex predecessor's handle is not handed to the claude adapter's stop")
        self.assertTrue(self.events("occupant_candidate_failed"))

    def test_oc270_s_retry_enter_goes_to_the_candidate_s_own_adapter(self):
        self.new.new_state, self.new.submit, self.old.submit = "starting", Mock(), Mock()
        self.hand_off()
        cand = self.occ.ref("x1", "candidate")
        self.occ._send_enter("x1", cand, {"refused": None})
        self.new.submit.assert_called_once_with(cand.handle)
        self.old.submit.assert_not_called()

    def test_the_closed_lease_stops_the_predecessor_on_its_own_adapter(self):
        self.hand_off()
        old_handle, new_handle = self.old.spawned[0], self.new.spawned[0]
        self.occ.close_lease("x1", "handoff done")
        self.assertEqual((old_handle.alive, new_handle.alive), (False, True))
        self.assertIn(self.old, self.dropped)

    def test_a_new_occupancy_rebuilds_the_predecessor_s_adapter_from_its_recorded_launch_row(self):
        self.hand_off()
        built = []
        again = Occupancy(self.seating, {"x1": self.new}, self.chairs, self.room, stopper=lambda fn: fn())
        again.build_adapter = lambda chair, launch: (built.append(launch["vendor"]), self.old)[1]
        again.drop_adapter = lambda chair, a: self.dropped.append(a)
        again.restore()
        self.assertEqual(built, ["codex"], "the lease closes on the vendor the predecessor ran on, not the registry's")
        self.assertEqual(again.ref("x1").launch["vendor"], "claude")
        self.assertTrue(self.events("handoff_lease_closed"))
        self.assertIn(self.old, self.dropped)


class Registry(Base):
    def test_a_target_is_checked_refused_by_name_and_changes_nothing(self):
        self.assertEqual(self.seats.target_chair("oc", {"vendor": "codex", "models": {}}).vendor, "codex")
        self.assertEqual(roomconfig.current().chairs["oc"].vendor, "claude")
        same = roomconfig.current().model_of("oc")
        for seat, req, status in (("cc1", {"vendor": "codex"}, 400), ("oc", {"vendor": "codex", "x": 1}, 400),
                                  ("oc", {"vendor": "claude"}, 409), ("oc", {"vendor": "claude", "models": {"claude": same}}, 409)):
            with self.subTest(seat=seat, req=req), self.assertRaises(seatreg.SeatError) as cm:
                self.seats.target_chair(seat, req)
            self.assertEqual(cm.exception.status, status, cm.exception.detail)

    def test_a_chair_holding_the_oc_role_is_a_target_whatever_its_name_and_other_chairs_still_are_not(self):
        """P36-22: tsar's OC is `orch`. The legacy `oc` keeps its standing; a chair holding the OC role joins it; a chair that
        holds another role (even one that managed seats) does not."""
        cfg = roomconfig.current()
        chairs = {**cfg.chairs, "orch": dataclasses.replace(cfg.chairs["oc"]), "oc": dataclasses.replace(cfg.chairs["oc"], roles=("ENG",))}
        roomconfig.freeze(dataclasses.replace(cfg, chairs=chairs))
        self.assertEqual(self.seats.target_chair("orch", {"vendor": "codex", "models": {}}).vendor, "codex")
        self.assertEqual(roomconfig.current().chairs["orch"].vendor, "claude")                      # checked, nothing changed
        for seat in ("cc1", "cxc2"):
            with self.subTest(seat=seat), self.assertRaises(seatreg.SeatError) as cm:
                self.seats.target_chair(seat, {"vendor": "codex"})
            self.assertEqual(cm.exception.status, 400)
        with self.assertRaises(seatreg.SeatError) as cm:                                           # a role-less-of-OC `oc` name alone is still the legacy allowance
            self.seats.target_chair("orch", {"vendor": "claude"})
        self.assertEqual(cm.exception.status, 409)                                                 # same vendor and model: the usual no-op refusal

    def test_the_role_default_is_a_target_from_a_custom_model_and_a_no_op_from_the_default(self):
        cfg = roomconfig.current()
        default = cfg.model_of("oc")
        custom = next(m for m in ("claude-opus-5-5", "claude-sonnet-5-5") if m != default)
        row = dict(roomconfig.chair_row(cfg.chairs["oc"]), models={"claude": custom})
        roomconfig.freeze(dataclasses.replace(cfg, chairs={**cfg.chairs, "oc": roomconfig.parse_chair("oc", row)}))
        target = self.seats.target_chair("oc", {"vendor": "claude"})
        self.assertEqual((target.vendor, target.models, roomconfig.current().model_of("oc")), ("claude", {}, custom))
        roomconfig.freeze(cfg)
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.target_chair("oc", {"vendor": "claude"})
        self.assertEqual(cm.exception.status, 409)

    def test_production_binds_the_adapter_builders_before_it_restores_occupancy(self):
        src = (pathlib.Path(__file__).resolve().parents[1] / "runtime.py").read_text(encoding="utf-8")
        bind, restore = src.index("o.build_adapter, o.drop_adapter ="), src.index("o.restore()")
        self.assertLess(bind, restore, "restore() rebuilds a cross-vendor predecessor; it needs the builders")

    def crashed(self, row_generation):
        """A registry already holding the target beside a seating row that carries the promotion's recovery point."""
        old = roomconfig.chair_row(roomconfig.current().chairs["oc"])
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["chairs"]["oc"] = dict(old, vendor="codex", models={}, remote_control=False)
        self.path.write_text(json.dumps(data), encoding="utf-8")
        (self.path.parent / "seating.json").write_text(json.dumps({"oc": {
            "chair": "oc", "generation": row_generation,
            "promotion": {"generation": 5, "old": old, "target": data["chairs"]["oc"], "at": 1}}}), encoding="utf-8")

    def test_a_crash_between_the_registry_save_and_the_seating_record_is_undone_by_boot(self):
        self.crashed(row_generation=4)
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertEqual(cfg.chairs["oc"].vendor, "claude")
        self.assertIn("rolled back for oc (generation 5)", note)
        self.assertNotIn("promotion", json.loads((self.path.parent / "seating.json").read_text(encoding="utf-8"))["oc"])

    def test_a_committed_promotion_is_left_alone(self):
        self.crashed(row_generation=5)
        cfg, note = seatreg.boot(self.toml, self.path)
        self.assertEqual(cfg.chairs["oc"].vendor, "codex")
        self.assertIn("recovery point was cleared", note)
        self.assertNotIn("rolled back", note)


if __name__ == "__main__":
    unittest.main()
