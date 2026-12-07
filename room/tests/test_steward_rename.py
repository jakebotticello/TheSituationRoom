"""The Steward room's chair rename (`oc` -> `stew`): the log keeps `oc`, and every fold and lookup that is keyed by a chair files
`oc` and `stew` as one chair in the Steward room and nowhere else. The history is written under `oc` (the chair argument the
batch and bridge functions took before the rename); the reads ask for `stew`.

    python -m unittest room.tests.test_steward_rename
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import batches, bridge, db, ledger, projections, roomconfig
from room.store import Store

ARC = "T_arc"
SEATED = 1.0
G, S = 1, "S1"
NATIVE = "native"


def config_of(*names):
    return roomconfig.RoomConfig(chairs={n: roomconfig.parse_chair(n, {"vendor": "codex", "roles": ["OC"]}) for n in names})


class Room(unittest.TestCase):
    """A steward room whose registry already holds `stew`, over a log written when the chair was `oc`."""
    STEWARD = True
    CHAIRS = ("stew",)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        for patch in (mock.patch.object(roomconfig, "current", return_value=config_of(*self.CHAIRS)),
                      mock.patch("room.steward.is_steward_room", return_value=self.STEWARD)):
            patch.start()
            self.addCleanup(patch.stop)

    def mail(self, to="oc", body="switch now"):
        return db.record(self.log, self.store, frm="x1", to=[to], kind="order", arc=ARC, body=body)["id"]

    def events(self, name):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == name]


class Canonical(Room):
    def test_oc_is_stew_in_the_steward_room_once_stew_is_registered(self):
        self.assertEqual([roomconfig.canonical_chair(c) for c in ("oc", "stew", "eng", None)], ["stew", "stew", "eng", None])

    def test_oc_stays_oc_when_stew_is_not_a_chair_yet(self):
        with mock.patch.object(roomconfig, "current", return_value=config_of("oc")):
            self.assertEqual(roomconfig.canonical_chair("oc"), "oc")

    def test_every_other_room_keeps_its_names(self):
        with mock.patch("room.steward.is_steward_room", return_value=False):
            self.assertEqual([roomconfig.canonical_chair(c) for c in ("oc", "stew")], ["oc", "stew"])

    def test_stew_is_labelled_and_the_old_spellings_resolve_to_it(self):
        self.assertEqual(roomconfig.id_label("stew"), "Stew")
        for address in ("Stew", "stew@" + roomconfig.config.ROOM_TAG, "oc@" + roomconfig.config.ROOM_TAG, "oc", "OC_cc", "OC_cx"):
            self.assertEqual(roomconfig.resolve_address(address), "stew", address)
            self.assertIn(address, roomconfig.address_names("stew"), address)


class OrchFold(Room):
    """G113 (P45-18): another project's room whose OC moved `oc` -> `orch` files its old `oc` events under `orch`, by _renamed_oc's test."""
    STEWARD, CHAIRS = False, ("orch",)

    def canon(self, project="dune", chairs=None):
        patches = [mock.patch.object(roomconfig.config, "PROJECT", project)]
        if chairs:
            patches.append(mock.patch.object(roomconfig, "current", return_value=config_of(*chairs)))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return [roomconfig.canonical_chair(c) for c in ("oc", "orch", "eng", None)]

    def test_oc_is_orch_in_another_project_room_once_orch_holds_the_oc_and_oc_is_gone(self):
        self.assertEqual(self.canon(), ["orch", "orch", "eng", None])

    def test_tsars_room_and_a_room_that_still_holds_oc_keep_their_names(self):
        self.assertEqual(self.canon("tsar"), ["oc", "orch", "eng", None])

    def test_a_room_that_still_holds_an_oc_chair_keeps_oc(self):
        self.assertEqual(self.canon(chairs=("oc", "orch")), ["oc", "orch", "eng", None])

    def test_the_steward_room_still_folds_to_stew_not_orch(self):
        with mock.patch("room.steward.is_steward_room", return_value=True):
            self.assertEqual(self.canon("steward", chairs=("stew", "orch")), ["stew", "orch", "eng", None])


class Epochs(Room):
    def test_an_enabled_native_epoch_written_under_oc_is_stews_and_the_hook_stays_shut(self):
        epoch = batches.fence(self.store, self.log, "oc", ARC, NATIVE)
        self.assertTrue(batches.enable(self.store, self.log, "oc", ARC, NATIVE, epoch))
        self.assertEqual(batches._active(self.store, "stew"), (NATIVE, 1, True))
        self.assertTrue(batches._owns(self.store, "stew", NATIVE, 1))
        self.assertFalse(batches._owns(self.store, "stew", batches.LEGACY, 0), "epoch 0 legacy must not reopen")
        self.mail()
        self.assertIsNone(batches.make(self.store, self.log, "stew", ARC, SEATED, G, S, "wake"))

    def test_a_fenced_epoch_under_oc_pauses_stew_too(self):
        batches.fence(self.store, self.log, "oc", ARC, NATIVE)
        self.mail()
        self.assertFalse(batches._owns(self.store, "stew", batches.LEGACY, 0))
        self.assertFalse(batches._owns(self.store, "stew", NATIVE, 1))
        self.assertIsNone(batches.make(self.store, self.log, "stew", ARC, SEATED, G, S, "wake", transport=NATIVE, epoch=1))
        self.assertEqual(self.events("batch"), [])

    def test_stews_own_fence_continues_the_epoch_count(self):
        epoch = batches.fence(self.store, self.log, "oc", ARC, NATIVE)
        self.assertEqual(batches.fence(self.store, self.log, "stew", ARC, NATIVE), epoch + 1)

    def test_in_another_room_stew_has_no_ocs_epoch(self):
        with mock.patch("room.steward.is_steward_room", return_value=False):      # the history is written in that room too
            epoch = batches.fence(self.store, self.log, "oc", ARC, NATIVE)
            batches.enable(self.store, self.log, "oc", ARC, NATIVE, epoch)
            self.assertEqual(batches._active(self.store, "stew"), (batches.LEGACY, 0, True))
            self.assertEqual(batches._active(self.store, "oc"), (NATIVE, 1, True))


class Claims(Room):
    def claimed(self):
        self.mail()
        epoch = batches.fence(self.store, self.log, "oc", ARC, NATIVE)
        batches.enable(self.store, self.log, "oc", ARC, NATIVE, epoch)
        got = batches.claim(self.store, self.log, "oc", ARC, SEATED, G, S, NATIVE, epoch)
        self.assertIsNotNone(got)
        return got, epoch

    def test_an_attempt_claimed_under_oc_still_blocks_stew_until_a_recorded_release(self):
        got, epoch = self.claimed()
        standing = batches.unresolved(self.store, "stew")
        self.assertEqual([a["batch_id"] for a in standing], [got["batch_id"]])
        self.mail(body="newer")
        self.assertIsNone(batches.make(self.store, self.log, "stew", ARC, SEATED, G + 1, "S2", "native", transport=NATIVE, epoch=epoch))
        self.assertFalse(batches.release(self.store, self.log, "stew", ARC, got["batch_id"], "stew", "room:1"), "a chair may not release")
        self.assertTrue(batches.release(self.store, self.log, "stew", ARC, got["batch_id"], "jake", "room:1"))
        self.assertEqual(batches.unresolved(self.store, "stew"), [])

    def test_in_another_room_stew_inherits_nothing(self):
        with mock.patch("room.steward.is_steward_room", return_value=False):
            self.claimed()
            self.assertEqual(batches.unresolved(self.store, "stew"), [])
            self.assertEqual(len(batches.unresolved(self.store, "oc")), 1)

    def test_progress_pairs_file_under_the_canonical_chair(self):
        for event, extra in (("item", {"item": "agentMessage"}), ("turn", {"status": "completed"})):
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body=event,
                      meta=dict(event=event, chair="oc", turn="t1", **extra))
        self.assertIn(("stew", "t1"), batches._fold(self.store, "item", batches._Items).turns)
        self.assertIn(("stew", "t1"), batches._fold(self.store, "turn", batches._Completed).turns)


class Mail(Room):
    def test_mail_to_oc_acked_under_oc_stays_read_for_stew(self):
        first, second = self.mail(), self.mail(body="two")
        self.assertEqual({e["id"] for e in bridge.unread(self.store, "stew", SEATED, G)}, {first, second})
        bridge.deliver(self.store, self.log, "oc", ARC, [first], "inbox", generation=G)
        self.assertEqual([e["id"] for e in bridge.unread(self.store, "stew", SEATED, G)], [second])
        self.assertIn(first, projections.delivered(self.store, "stew"))

    def test_a_wake_recorded_under_oc_is_not_announced_again_to_stew(self):
        first = self.mail()
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, refs=[first], body="woke",
                  meta={"event": "woke", "chair": "oc"})
        self.assertIn(first, projections.woken(self.store, "stew"))

    def test_native_batches_settled_under_oc_count_for_stew(self):
        first = self.mail()
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, refs=[first], body="settled",
                  meta={"event": "batch_settled", "chair": "oc", "ids": [first], "sent_at": "2026-10-28T00:00:00Z"})
        self.assertEqual(list(projections.settled(self.store, "stew")), [first])

    def test_a_message_stew_sent_is_not_its_own_mail_and_neither_is_ocs(self):
        db.record(self.log, self.store, frm="oc", to=["Stew"], kind="say", arc=ARC, body="note to self")
        db.record(self.log, self.store, frm="stew", to=["oc"], kind="say", arc=ARC, body="note to self")
        self.assertEqual(bridge.unread(self.store, "stew", SEATED, G), [])


class EndToEnd(Room):
    """revw 755674: the conditions beyond the direct fold checks."""

    def test_replay_from_literal_oc_history_equals_the_live_store(self):
        first = self.mail()
        epoch = batches.fence(self.store, self.log, "oc", ARC, NATIVE)
        batches.enable(self.store, self.log, "oc", ARC, NATIVE, epoch)
        batches.claim(self.store, self.log, "oc", ARC, SEATED, G, S, NATIVE, epoch)
        bridge.deliver(self.store, self.log, "oc", ARC, [first], "inbox", generation=G)
        replayed = Store()
        db.replay(self.log, replayed)                        # a boot: the registry already says stew, the log only says oc
        for store in (self.store, replayed):
            self.assertEqual(batches._active(store, "stew"), (NATIVE, 1, True))
            self.assertEqual(len(batches.unresolved(store, "stew")), 1)
            self.assertIn(first, projections.delivered(store, "stew"))
            self.assertEqual(bridge.unread(store, "stew", SEATED, G), [])

    def test_an_evicting_store_holds_the_same_stew_acks_as_a_full_walk_of_the_oc_log(self):
        """test_store_evict's differential, in the Steward room: acks written under oc, a fold that lets the old ones go."""
        self.store.cold = self.log
        state = self.store.register_fold("delivered", ("event", "delivered"), projections._Delivered, cap=3, hysteresis=1)
        for n in range(1, 25):
            db.record(self.log, self.store, frm="room", to=["oc"], kind="system", arc=ARC, refs=[f"room:{n}"], body=f"ack {n}",
                      meta={"event": "delivered", "chair": "oc", "via": "inbox", "reader_generation": 1,
                            "migration_id": "m1" if n % 4 == 0 else None, "generation": 1, "origins": [f"o{n}"]})
        self.assertLess(len(self.store.events), 24, "some acks were evicted")
        control = Store()
        db.replay(self.log, control)
        want = projections.fold(control, "delivered", ("event", "delivered"), projections._Delivered)
        self.assertEqual((state.by_chair, state.handed), (want.by_chair, want.handed))
        self.assertEqual(list(state.by_chair), ["stew"])
        for n in (1, 2, 24):                                 # an evicted ack and a hot one both read as delivered to stew
            self.assertIn(f"room:{n}", projections.delivered(self.store, "stew"))

    def test_settle_progress_acks_a_batch_made_under_oc_from_a_turn_filed_under_oc(self):
        self.mail()
        got = batches.make(self.store, self.log, "oc", ARC, SEATED, G, S, "wake")
        batches.sent(self.store, self.log, "oc", ARC, G, S, got["batch_id"], "t1", body_sha256=got["body_sha256"])
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="item",
                  meta={"event": "item", "chair": "oc", "turn": "t1", "item": "agentMessage"})
        self.assertTrue(batches.settle_progress(self.store, self.log, "stew", ARC, G, S))
        self.assertEqual(bridge.unread(self.store, "stew", SEATED, G), [])

    def test_the_mail_floor_follows_a_spawn_recorded_under_oc(self):
        spawn = db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=ARC, body="spawn",
                          meta={"event": "spawn", "chair": "oc", "session_id": "s1", "generation": 4})
        seated = {"session_id": "s1", "recorded": 99999999999.0}
        self.assertEqual(bridge.occupant_since(self.store, "stew", seated), bridge.epoch_of(spawn))
        with mock.patch("room.steward.is_steward_room", return_value=False):
            self.assertEqual(bridge.occupant_since(self.store, "stew", seated), 99999999999.0, "tsar's stew has no such spawn")

    def test_a_respawned_stew_lifts_a_fence_logged_under_oc(self):
        from room import native
        batches.fence(self.store, self.log, "oc", ARC, native.TRANSPORT)
        batches._record(self.store, self.log, "native_hello", "stew", ARC, 2, "S2", capable=True)
        self.assertTrue(native._fence_predates_hello(self.store, "stew", 2))
        with mock.patch("room.steward.is_steward_room", return_value=False):
            self.assertFalse(native._fence_predates_hello(self.store, "stew", 2), "in another room the fence is oc's")


class OtherRoom(Room):
    STEWARD = False
    CHAIRS = ("oc", "stew")

    def test_in_tsar_oc_and_stew_stay_two_chairs(self):
        first = self.mail()
        bridge.deliver(self.store, self.log, "oc", ARC, [first], "inbox", generation=G)
        self.assertNotIn(first, projections.delivered(self.store, "stew"))
        self.assertIn(first, projections.delivered(self.store, "oc"))


class Notes(Room):
    def note(self, chair):
        return ledger.record(self.log, self.store, chair, chair, 1, ARC, {"ruling": "r", "why": "w"}, [])["id"]

    def test_stew_may_retire_a_note_oc_wrote_in_the_steward_room(self):
        oc_note = self.note("oc")
        ledger.owned(self.store, "stew", ARC, [oc_note])

    def test_in_tsar_a_chair_stew_may_not_retire_ocs_note(self):
        oc_note = self.note("oc")
        with mock.patch("room.steward.is_steward_room", return_value=False), self.assertRaises(ledger.LedgerError):
            ledger.owned(self.store, "stew", ARC, [oc_note])

    def test_stews_boot_read_carries_ocs_notes(self):
        self.note("oc")
        self.assertIn("Room context · stew", ledger.seat_slice(self.store, ARC, "stew"))


if __name__ == "__main__":
    unittest.main()
