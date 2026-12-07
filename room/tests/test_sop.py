"""P21-26, the Room SOP card (owner room:453425/453452; REV room:453563/454190): room/sop.md reaches every fresh and handoff
generation; resume gets none; a card that cannot be read never blocks the spawn. orch#220: with a canon wired the card (original
bytes) and the ignition's identity text are the first two READ files of the manifest and the typed line is a short stub, because a
raw typed burst loses every full 1024-char chunk of itself; a typed pane turn over TYPED_MAX bytes is refused before typing.

    python -m unittest room.tests.test_sop
"""
import hashlib
import pathlib
import unittest
from unittest import mock

from room import adapter, canon, codex, roomconfig, sop, stream
from room.occupancy import OccupantRef, Occupancy
from room.tests.test_canon import FakeAdapter, FakeRoom, Tree
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

CARD = "## Card\n\n1. OC: one.\n2. Desk: two.\n"
FENCED = "[ROOM SOP CARD] ## Card 1. OC: one. 2. Desk: two. [END ROOM SOP CARD]"


class Card(unittest.TestCase):
    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "sop.md"

    def test_the_shipped_card_loads_as_one_line_with_its_ten_rules(self):
        block, digest = sop.load()
        self.assertNotIn("\n", block)
        self.assertEqual(digest, hashlib.sha256(sop.CARD.read_bytes()).hexdigest())
        for n in range(1, 11):
            self.assertIn(f" {n}. ", block)
        self.assertNotIn(" 11. ", block)
        for words in ("The Reviewer runs on a different vendor from the Orch; in full mode only the owner approves a same-vendor pair.",
                      "In LIMITED review (no Codex build pinned) it runs on the same vendor on a different underlying model instead",
                      "in LIMITED mode the room refuses a same-model pair even for the owner"):
            self.assertIn(words, block)

    def test_the_card_carries_no_personal_standing_rules(self):
        block, _ = sop.load()
        for words in ("Telegram", "Chrome or Brave", "room:"):
            self.assertNotIn(words, block)

    def test_the_card_tells_an_oc_to_seat_a_missing_desk_and_exempts_a_deskless_room(self):
        block, _ = sop.load()
        for words in ("needs a DESK and has no holder seats one with the seat tool (tree=project)",
                      "recover or start a stopped holder rather than add a duplicate",
                      "intentionally Desk-less rooms are exempt"):
            self.assertIn(words, block)

    def test_it_is_flattened_and_hashed_over_the_raw_bytes(self):
        self.path.write_bytes(CARD.encode())
        self.assertEqual(sop.load(self.path), (FENCED, hashlib.sha256(CARD.encode()).hexdigest()))

    def test_missing_empty_and_undecodable_cards_raise_the_card_error_only(self):
        with self.assertRaises(sop.SopError):
            sop.load(self.path)                                   # missing
        self.path.write_bytes(b" \n\t ")
        with self.assertRaisesRegex(sop.SopError, "empty"):
            sop.load(self.path)
        self.path.write_bytes(b"\xff\xfe\x00bad")
        with self.assertRaises(sop.SopError):
            sop.load(self.path)


class Boot(Tree):
    def setUp(self):
        super().setUp()
        self.room = FakeRoom(self._tmp.name)
        self.a = FakeAdapter()
        self.card = pathlib.Path(self._tmp.name) / "sop.md"
        self.card.write_bytes(CARD.encode())
        patch = mock.patch.object(sop, "CARD", self.card)
        patch.start()
        self.addCleanup(patch.stop)
        self.o = Occupancy(seating=None, adapters={"c1": self.a}, chairs=None, room=self.room,
                           canon=lambda chair, g, **extras: canon.manifest("proj", chair, g, sources=self.sources,
                                                                           folder=self.out, **extras))
        self.ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {})
        self.o._set("c1", "current", self.ref)

    def events(self, name):
        return [e for e in self.room.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def test_a_fresh_or_handoff_boot_types_a_stub_and_the_card_is_the_second_read_in_its_original_bytes(self):
        self.o.arm(self.ref, "ROOM IGNITION. You are chair c1 on arc A. Roles: ENG.", after_boot_text="Then end your turn.",
                   with_sop=True)
        self.o.ignite("c1")
        (turn,) = self.a.delivered
        m = self.o.booting("c1")
        self.assertNotIn("\n", turn)
        self.assertTrue(turn.startswith("ROOM IGNITION. You are chair c1. Before any work"))
        self.assertNotIn("SOP CARD", turn)
        self.assertNotIn("Roles: ENG", turn)
        self.assertLessEqual(len(turn.encode("utf-8")), adapter.ClaudeAdapter.TYPED_MAX)
        self.assertIn(f"The ack: booted proj 6 {m['sha256']} Then end your turn.", turn)
        identity, card = m["reads"][0], m["reads"][1]
        self.assertTrue(identity.endswith("c1_g3_identity.md") and card.endswith("c1_g3_sop.md"))
        self.assertEqual(pathlib.Path(identity).read_text(encoding="utf-8"), "ROOM IGNITION. You are chair c1 on arc A. Roles: ENG.")
        self.assertEqual(pathlib.Path(card).read_bytes(), CARD.encode())
        (ev,) = self.events("ignition")
        self.assertEqual(ev["meta"]["sop_sha256"], hashlib.sha256(CARD.encode()).hexdigest())
        self.assertEqual(ev["meta"]["count"], 6)
        for path in (identity, card):
            self.assertIn(path, self.o.boot_reads("c1"), "both vendors' narrow boot grant reads the new files")

    def test_a_resume_arm_carries_no_card_and_records_no_digest(self):
        self.o.arm(self.ref, "ROOM: c1 generation 3 is resumed.")
        self.o.ignite("c1")
        (turn,) = self.a.delivered
        self.assertNotIn("SOP", turn)
        (ev,) = self.events("ignition")
        self.assertNotIn("sop_sha256", ev["meta"])
        self.assertNotIn("sop", ev["meta"])

    def test_a_room_with_no_canon_still_gets_the_card(self):
        o = Occupancy(seating=None, adapters={"c1": self.a}, chairs=None, room=self.room)
        ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {})
        o._set("c1", "current", ref)
        o.arm(ref, "ROOM IGNITION.", with_sop=True)
        o.ignite("c1")
        self.assertEqual(self.a.delivered, [f"ROOM IGNITION. {FENCED}"])

    def test_a_refused_submit_resends_the_same_payload_and_never_rereads_the_card(self):
        self.o.arm(self.ref, "ROOM IGNITION.", with_sop=True)
        first = self.ref.pending_ignition
        with mock.patch.object(self.a, "deliver", side_effect=RuntimeError("pane refused")):
            with self.assertRaises(RuntimeError):
                self.o.ignite("c1")
        self.assertEqual(self.ref.pending_ignition, first)
        self.card.write_bytes(b"CHANGED AFTER ARM")             # a repaired or edited card waits for the next generation
        self.o.ignite("c1")
        self.assertEqual(self.a.delivered, [first])
        (ev,) = self.events("ignition")
        self.assertEqual(ev["meta"]["sop_sha256"], hashlib.sha256(CARD.encode()).hexdigest())

    def test_the_after_boot_ignition_reports_no_card_for_a_message_that_carried_none(self):
        for readable in (True, False):
            with self.subTest(readable=readable):
                self.room.store.events.clear()
                if not readable:
                    self.card.unlink()
                ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {})
                self.o._set("c1", "current", ref)
                self.o.arm(ref, "ROOM IGNITION.", with_sop=True)
                self.o.ignite("c1")
                ref.pending_ignition = "You are current. Read your handoff document."      # _activate_locked's after_boot step
                self.o.ignite("c1")
                first, second = self.events("ignition")
                self.assertIn("sop_sha256" if readable else "sop", first["meta"])
                self.assertNotIn("sop_sha256", second["meta"])
                self.assertNotIn("sop", second["meta"])

    def test_an_unreadable_card_never_blocks_the_spawn_and_says_so(self):
        for bad in (None, b"", b" \n ", b"\xff\xfe\x00"):
            self.room.store.events.clear()
            self.a.delivered.clear()
            self.card.unlink(missing_ok=True)
            if bad is not None:
                self.card.write_bytes(bad)
            ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {})
            self.o._set("c1", "current", ref)
            self.o.arm(ref, "ROOM IGNITION.", with_sop=True)
            self.o.ignite("c1")
            (turn,) = self.a.delivered
            m = self.o.booting("c1")
            self.assertNotIn("[ROOM SOP CARD]", turn)
            self.assertEqual([p for p in m["reads"] if p.endswith("_sop.md")], [], bad)
            self.assertIn(sop.UNAVAILABLE, pathlib.Path(m["reads"][0]).read_text(encoding="utf-8"), bad)   # named in the identity file
            self.assertIn("booted proj 5 ", turn)
            self.assertTrue(turn.endswith(f"The ack: {m['ack']}"), "the canon read and the ack flow on")
            (err,) = self.events("sop_card_unavailable")
            self.assertEqual(err["meta"]["generation"], 3)
            self.assertTrue(err["meta"]["why"])
            self.assertLessEqual(len(err["meta"]["why"]), 200)
            (ev,) = self.events("ignition")
            self.assertEqual(ev["meta"]["sop"], "unavailable")
            self.assertNotIn("sop_sha256", ev["meta"])

    def capped(self):
        """A pane adapter's bound, and one OC holder to tell (the not_going recipients)."""
        self.a.TYPED_MAX = adapter.ClaudeAdapter.TYPED_MAX
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={"c1": roomconfig.Chair("claude", roles=("ENG",)),
                                                              "o1": roomconfig.Chair("claude", roles=("OC",))}))
        self.addCleanup(roomconfig.freeze, was)

    def test_an_over_bound_ignition_is_told_once_before_typing_and_keeps_its_boot_fence(self):
        self.capped()
        self.o.arm(self.ref, "x" * 950)                              # no with_sop: the long text rides the typed line
        typed = self.ref.pending_ignition
        self.o.ignite("c1")
        self.assertEqual(self.a.delivered, [])
        self.assertEqual(self.events("inject"), [])                  # refused BEFORE _type: nothing was typed or logged as typed
        self.assertIsNone(self.ref.pending_ignition)
        self.assertIsNotNone(self.ref.booting)                       # the fence stays; the no-ack timeout is the backstop
        (told,) = self.events("ignition_too_long")
        self.assertEqual((told["kind"], told["to"]), ("say", ["o1"]))
        self.assertEqual({k: told["meta"][k] for k in ("phase", "bytes", "limit", "generation")},
                         {"phase": "ignition", "bytes": len(typed.encode("utf-8")), "limit": 900, "generation": 3})
        self.assertNotIn("xxxx", told["body"])                       # metadata only, never the text
        self.o.ignite("c1")                                          # nothing pending now: it speaks once
        self.assertEqual(len(self.events("ignition_too_long")), 1)

    def test_an_over_bound_after_boot_step_is_reported_undelivered_with_no_new_fence(self):
        self.capped()
        self.ref.booting = None                                      # a promoted successor has acked: _activate_locked
        self.ref.pending_ignition = "You are current. " + "y" * 900
        self.o.ignite("c1")
        self.assertEqual(self.a.delivered, [])
        self.assertIsNone(self.ref.booting)
        (told,) = self.events("ignition_too_long")
        self.assertEqual(told["meta"]["phase"], "after_boot")
        self.assertIn("NOT typed", told["body"])

    def test_the_bound_counts_utf8_bytes_and_a_line_exactly_at_it_is_typed(self):
        self.capped()
        self.ref.pending_ignition = "é" * 451                        # 451 chars, 902 bytes
        self.o.ignite("c1")
        self.assertEqual(self.a.delivered, [])
        self.assertEqual(len(self.events("ignition_too_long")), 1)
        self.ref.pending_ignition = "é" * 450                        # exactly 900 bytes
        self.o.ignite("c1")
        self.assertEqual(self.a.delivered, ["é" * 450])

    def test_only_the_pane_adapter_is_bounded_stream_and_codex_are_not(self):
        self.assertEqual(adapter.ClaudeAdapter.TYPED_MAX, 900)
        self.assertIsNone(stream.StreamAdapter.TYPED_MAX)            # it inherits ClaudeAdapter and must override
        self.assertFalse(hasattr(codex.CodexAdapter, "TYPED_MAX"))
        self.ref.pending_ignition = "z" * 5000                       # FakeAdapter has no bound: typed whole
        self.o.ignite("c1")
        self.assertEqual(self.a.delivered, ["z" * 5000])
        self.assertEqual(self.events("ignition_too_long"), [])

    def test_a_canon_failure_still_fails_the_ignition_with_no_card_event(self):
        (self.uni / "The_Governor.md").unlink()
        self.o.arm(self.ref, "ROOM IGNITION.", with_sop=True)
        self.assertIsNone(self.ref.pending_ignition)
        self.assertEqual(len(self.events("canon_manifest_failed")), 1)
        self.assertEqual(self.events("sop_card_unavailable"), [])


if __name__ == "__main__":
    unittest.main()
