"""The native-mail watch (P18-13 piece B, S2): a stuck native chair is FENCED and OC is told once, and nothing more.
batches.unresolved and bridge.unconfirmed are S1's; they are patched to stage a chair's standing attempts.

    python -m unittest room.tests.test_native_watch
"""
import pathlib
import tempfile
import time
import types
import unittest
from datetime import datetime, timezone
from unittest import mock

from room import batches, db, mcp, native_watch
from room.store import Store

ARC = "T_arc"
G = 1


class FakeOcc:
    def __init__(self):
        self.adapters = {"c1": object()}
        self.refs = {"c1": types.SimpleNamespace(generation=G)}
        self.states = {"c1": "busy"}

    def ref(self, chair):
        return self.refs.get(chair)

    def state(self, chair):
        return self.states.get(chair)


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC, chairs=mcp.Chairs(pathlib.Path(self._tmp.name) / "t.json"))
        self.room.occupancy, self.room.since_of = FakeOcc(), lambda chair: 1.0
        self.standing, self.unknown = [], {}
        for target, value in ((batches, "unresolved"), (native_watch.bridge, "unconfirmed")):
            p = mock.patch.object(target, value,
                                  side_effect=(lambda s, c: list(self.standing)) if value == "unresolved"
                                  else (lambda s, c: dict(self.unknown)))
            p.start()
            self.addCleanup(p.stop)
        self.oc = ["oc"]
        cfg = types.SimpleNamespace(holders=lambda role, arc=None: tuple(self.oc) if role == "OC" else (), chairs={},
                                    arc_of=lambda chair: None)
        cfg.incident_to = lambda arc=None, exclude=None: native_watch.roomconfig.RoomConfig.incident_to(cfg, arc, exclude)
        p = mock.patch.object(native_watch.roomconfig, "current", return_value=cfg)
        p.start()
        self.addCleanup(p.stop)

    def native(self, chair="c1"):
        epoch = batches.fence(self.store, self.log, chair, ARC, "native")
        self.assertTrue(batches.enable(self.store, self.log, chair, ARC, "native", epoch))
        return epoch

    def order(self, body="switch now", kind="order", to="c1"):
        return db.record(self.log, self.store, frm="oc", to=[to], kind=kind, arc=ARC, body=body)

    def epochs(self):
        return [e["meta"] for e in self.store.bucket(("event", "transport_epoch"))]

    def later(self, s):
        return time.time() + s

    def pass_after(self, s):
        """A pass now (the first one that sees the chair busy starts an order's wait), then one `s` seconds later."""
        t0 = time.time()
        native_watch.watch_pass(self.room, t0)
        self.room.native_seen = {"c1": t0 + s - 1}                  # the mod is talking: only the order can fence
        return native_watch.watch_pass(self.room, t0 + s)

    def attempt(self, order, bind):
        """A native attempt carrying `order`, as batches.unresolved reports it (patched in this Rig): claimed, and bound to a
        running turn when `bind`."""
        n = len(self.standing) + 1
        self.standing.append({"batch_id": f"room:b{n}", "claim_id": f"room:c{n}", "stage": "claimed", "age_s": 5,
                              "bound": bind, "ids": [order["id"]]})


class OrderWatch(Rig):
    def test_an_old_order_on_a_busy_native_chair_fences_it_and_tells_oc_once(self):
        self.native()
        o = self.order()
        [note] = self.pass_after(ORDER_AGE + 5)
        self.assertEqual((note["to"], note["kind"], note["meta"]["order_id"], note["meta"]["event"]), (["oc"], "say", o["id"], "native_fence"))
        self.assertIn(o["id"], note["body"])
        self.assertEqual(note["refs"], [o["id"]])
        self.assertEqual((self.epochs()[-1]["state"], batches._active(self.store, "c1")[2]), ("fenced", False))
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE + 50)), [], "the chair is fenced now")

    def test_it_never_enables_a_transport(self):
        self.native()
        self.order()
        before = len(self.epochs())
        self.pass_after(ORDER_AGE + 5)
        states = [m["state"] for m in self.epochs()[before:]]
        self.assertEqual(states, ["fenced"])

    def test_nothing_fires_for_a_young_order_an_idle_chair_a_hook_chair_or_a_say(self):
        self.native()
        self.order()
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE - 20)), [], "young")
        self.room.occupancy.states["c1"] = "idle"
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE + 5)), [], "idle: the mod will pull it")

    def test_a_say_is_not_an_order(self):
        self.native()
        self.order(kind="say")
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE + 5)), [])

    def test_a_hook_chair_is_left_alone(self):
        self.order()
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE + 5)), [])
        self.assertEqual(self.epochs(), [])

    def test_a_vacant_chair_is_skipped(self):
        self.native()
        self.order()
        self.room.occupancy.refs.clear()
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE + 5)), [])

    def test_a_standing_attempt_still_fences_only_and_the_note_names_it(self):
        self.native()
        self.order()
        self.standing = [{"batch_id": "room:7", "claim_id": "room:9", "stage": "claimed", "age_s": 5, "bound": False, "ids": []}]
        [note] = self.pass_after(ORDER_AGE + 5)
        self.assertEqual(note["meta"]["standing"], ["room:9"])
        self.assertIn("room:9", note["body"])
        self.assertIn("none is released", note["body"])
        self.assertEqual(self.epochs()[-1]["state"], "fenced")

    def test_one_note_per_order_even_when_the_chair_is_enabled_again_and_across_a_restart(self):
        self.native()
        first = self.order("one")
        [note] = self.pass_after(ORDER_AGE + 5)
        self.native()                                        # a person re-enabled it; the same order still waits
        self.assertEqual(native_watch.watch_pass(self.room, self.later(ORDER_AGE + 9)), [], "same order id: no second note")
        self.assertEqual(self.epochs()[-1]["state"], "enabled", "and no second fence")
        self.assertEqual(note["meta"]["order_id"], first["id"])
        second = self.order("two")                           # an old noted order never hides a newer one
        [again] = native_watch.watch_pass(self.room, self.later(ORDER_AGE + 20))
        self.assertEqual(again["meta"]["order_id"], second["id"])

    def test_with_no_oc_holder_the_note_is_a_say_to_the_room_not_an_ask_to_the_owner(self):
        self.oc = []
        self.native()
        self.order()
        [note] = self.pass_after(ORDER_AGE + 5)
        self.assertEqual((note["to"], note["kind"]), (["room"], "say"))
        self.assertFalse(note["body"].startswith("- A1: "))


class SilentMod(Rig):
    def test_a_mod_silent_over_the_limit_fences_its_chair(self):
        self.native()
        now = time.time()
        self.assertEqual(native_watch.watch_pass(self.room, now - SILENT - 5), [], "first look")
        self.room.native_seen = {"c1": now - SILENT - 2}                 # its last call, after that first look
        [note] = native_watch.watch_pass(self.room, now)
        self.assertNotIn("order_id", note["meta"])
        self.assertIn("silent", note["body"])
        self.assertEqual(self.epochs()[-1]["state"], "fenced")

    def test_a_mod_heard_lately_is_left_alone(self):
        self.native()
        now = time.time()
        self.room.native_seen = {"c1": now - 5}
        self.assertEqual(native_watch.watch_pass(self.room, now), [])

    def test_a_chair_never_heard_from_since_boot_counts_from_the_first_look(self):
        self.native()
        now = time.time()
        self.assertEqual(native_watch.watch_pass(self.room, now), [], "first look: the clock starts here")
        self.assertEqual(native_watch.watch_pass(self.room, now + SILENT - 1), [])
        [note] = native_watch.watch_pass(self.room, now + SILENT + 1)
        self.assertIn("silent", note["body"])


class Successor(Rig):
    def test_a_successor_is_not_fenced_for_its_predecessors_silence(self):
        self.native()
        now = time.time()
        self.assertEqual(native_watch.watch_pass(self.room, now - 1000), [], "generation 1's first look")
        self.room.native_seen = {"c1": now - 500}                        # generation 1's last status, long ago
        self.room.occupancy.refs["c1"] = types.SimpleNamespace(generation=G + 1)
        self.assertEqual(native_watch.watch_pass(self.room, now), [], "generation 2's clock starts at its own first look")
        self.assertEqual(native_watch.watch_pass(self.room, now + SILENT - 1), [])
        [note] = native_watch.watch_pass(self.room, now + SILENT + 1)
        self.assertIn("silent", note["body"])

    def test_the_silence_limit_clears_the_mods_worst_backoff(self):
        self.assertGreater(native_watch.SILENT_S, 60 + 10 + 2, "register.ts: 60 s backoff cap + 10 s call + 2 s tick")


class RunningTurn(Rig):
    def test_an_order_inside_a_bound_running_turn_is_not_waiting_but_a_claimed_unbound_one_is(self):
        self.native()
        o = self.order()
        self.attempt(o, bind=True)
        self.assertEqual(self.pass_after(ORDER_AGE + 5), [], "the chair is working it")
        self.assertEqual(self.epochs()[-1]["state"], "enabled")
        p = self.order("two")
        self.attempt(p, bind=False)
        [note] = native_watch.watch_pass(self.room, self.later(ORDER_AGE + 10))
        self.assertEqual(note["meta"]["order_id"], p["id"], "claimed and never bound still fences")

    def test_the_wait_counts_from_when_the_chair_went_busy_not_from_the_send(self):
        self.native()
        self.order()
        base = time.time()
        self.room.occupancy.states["c1"] = "idle"
        self.room.native_seen = {"c1": base + 300}
        self.assertEqual(native_watch.watch_pass(self.room, base + 200), [], "idle: the mod will pull it")
        self.room.occupancy.states["c1"] = "busy"
        self.assertEqual(native_watch.watch_pass(self.room, base + 210), [], "the busy clock starts here, not at the send")
        self.assertEqual(native_watch.watch_pass(self.room, base + 210 + ORDER_AGE - 1), [])
        [note] = native_watch.watch_pass(self.room, base + 210 + ORDER_AGE + 1)
        self.assertIn("behind a busy chair", note["body"])

    def test_an_order_to_room_is_not_one_a_native_batch_carries_so_it_never_fences(self):
        self.native()
        self.order(to="room")
        self.assertEqual(self.pass_after(ORDER_AGE + 5), [])


class Rows(Rig):
    def stamp(self, ago):
        return datetime.fromtimestamp(time.time() - ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_a_quiet_chair_has_no_row(self):
        self.assertEqual(native_watch.delivery_rows(self.room), {})

    def test_needs_resolve_and_delivery_unknown_are_counted_with_their_oldest_age(self):
        self.standing = [{"claim_id": "a", "stage": "needs_resolve", "age_s": 90},
                         {"claim_id": "b", "stage": "needs_resolve", "age_s": 400},
                         {"claim_id": "c", "stage": "claimed", "age_s": 9}]
        self.unknown = {"room:1": self.stamp(300), "room:2": self.stamp(30)}
        row = native_watch.delivery_rows(self.room)["c1"]
        self.assertEqual(row["needs_resolve"], {"count": 2, "oldest_age_s": 400})
        self.assertEqual(row["delivery_unknown"]["count"], 2)
        self.assertAlmostEqual(row["delivery_unknown"]["oldest_age_s"], 300, delta=3)
        self.assertFalse(row["fenced"])

    def test_a_fenced_native_chair_shows_fenced_and_an_unreadable_age_is_none(self):
        epoch = batches.fence(self.store, self.log, "c1", ARC, "native")
        self.unknown = {"room:1": "not a time"}
        row = native_watch.delivery_rows(self.room)["c1"]
        self.assertEqual((row["fenced"], row["delivery_unknown"], row["needs_resolve"]),
                         (True, {"count": 1, "oldest_age_s": None}, {"count": 0, "oldest_age_s": None}))
        batches.enable(self.store, self.log, "c1", ARC, "native", epoch)
        self.assertEqual(native_watch.delivery_rows(self.room)["c1"]["fenced"], False)


ORDER_AGE, SILENT = native_watch.ORDER_AGE_S, native_watch.SILENT_S

if __name__ == "__main__":
    unittest.main()
