"""oc#96 slice 1 (oc g59 room:41214/41262/41345/41417, cxc2 room:41233/41440): OC continuity from the ROOM LOG. A chair's
`room.note` records only the judgment the log can't hold (a ruling, its why, its refs, or "no material change"); the room
projects everything else, in memory, from the events it already holds; the handoff document and an OC's boot slice are
rendered from that projection. A real log, store and MCP room over a temp root; no pane or process is touched.

    python -m unittest room.tests.test_ledger
"""
import hashlib
import json
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from room import board, config, db, directives, eviction, ledger, mcp, phases, roomconfig
from room.occupancy import Principal
from room.store import Store, StoreError
from room.tests import legacy_ledger, test_lifecycle, test_requests

ARC = "T_arc"
SHA = "a" * 64


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, ARC)

    def note(self, args, who="oc"):
        return self.room.call(who, "note", args)

    def as_oc(self):
        """P37-3: only this arc's OC may mark a canon promotion, so a test that does needs a registry that names one (oc1) and an ENG (e1)."""
        was = roomconfig.freeze(roomconfig.parse('[chairs.oc1]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n'
                                                 '[chairs.e1]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)

    def notes(self):
        return [e for e in self.store.bucket(("event", ledger.EVENT))]

    def owner(self, body, arc=ARC):
        return db.record(self.log, self.store, frm="jake", to=["oc"], kind="say", arc=arc, body=body)


class Note(Base):
    def test_a_ruling_is_recorded_with_its_why_refs_and_author(self):
        out = self.note({"ruling": "in-memory projection", "why": "renders are rare", "refs": ["room:41417"]},
                        who=Principal("oc", 59))
        ev = self.store.events[out["id"]]
        self.assertEqual((ev["kind"], ev["to"], ev["refs"]), ("system", ["room"], ["room:41417"]))
        m = ev["meta"]
        self.assertEqual((m["event"], m["chair"], m["generation"], m["ruling"], m["why"]),
                         ("note", "oc", 59, "in-memory projection", "renders are rare"))

    def test_no_material_change_stands_alone(self):
        out = self.note({"none": True}, who=Principal("oc", 59))
        self.assertTrue(self.store.events[out["id"]]["meta"]["none"])
        for bad in ({"none": True, "ruling": "x"}, {"none": True, "why": "x"}, {"none": True, "canon": SHA},
                    {"none": False}, {"none": "yes"}):
            with self.subTest(bad=bad), self.assertRaisesRegex(mcp.ToolError, "note"):
                self.note(bad)

    def test_a_ruling_needs_its_why_and_a_ref(self):
        for bad, said in (({"ruling": "x", "why": "y"}, "ref"),
                          ({"why": "y", "refs": ["room:1"]}, "ruling"), ({}, "ruling"),
                          ({"ruling": " ", "why": "y", "refs": ["room:1"]}, "ruling")):
            with self.subTest(bad=bad), self.assertRaisesRegex(mcp.ToolError, said):
                self.note(bad)
        self.assertEqual(self.notes(), [], "a refused note records nothing")

    def test_the_why_is_optional_since_oc188(self):
        out = self.note({"ruling": "one concise line", "refs": ["room:1"]})
        self.assertEqual(self.store.events[out["id"]]["meta"]["why"], "")

    def test_an_unknown_key_is_refused_by_name(self):
        """Project Canon §0.4: a write that returns ok and drops a field is the signature defect."""
        with self.assertRaisesRegex(mcp.ToolError, "next"):
            self.note({"ruling": "x", "why": "y", "refs": ["room:1"], "next": "z"})

    def test_canon_marks_a_promotion_and_must_be_a_sha(self):
        self.as_oc()
        out = self.note({"ruling": "promoted §2.12", "why": "settled", "refs": ["room:9"], "canon": "3e26ce2"}, who="oc1")
        self.assertEqual(self.store.events[out["id"]]["meta"]["canon"], "3e26ce2")
        with self.assertRaisesRegex(mcp.ToolError, "canon"):
            self.note({"ruling": "x", "why": "y", "refs": ["room:9"], "canon": "not a sha"}, who="oc1")

    def test_only_the_arcs_oc_may_mark_a_canon_promotion(self):
        """P37-3 F3: the newest note with `canon` is the cutoff that hides every earlier ruling and the owner's word from the next
        handoff view, so a chair that is not the arc's OC is refused by name and nothing is recorded."""
        self.as_oc()
        self.note({"ruling": "kept ruling", "why": "w", "refs": ["room:1"]}, who="oc1")
        with self.assertRaisesRegex(mcp.ToolError, "canon marks an OC's promotion"):
            self.note({"ruling": "promoted", "why": "w", "refs": ["room:2"], "canon": "3e26ce2"}, who="e1")
        self.assertEqual(len(self.notes()), 1, "the refused note records nothing")
        self.assertIsNone(ledger.project(self.store, ARC)["promoted"])
        self.assertEqual(len(ledger.project(self.store, ARC)["rulings"]), 1, "the earlier ruling is still in view")

    def test_the_note_tool_is_listed(self):
        self.assertIn("note", {t["name"] for t in self.room.tools_list()})


class Project(Base):
    def setUp(self):
        super().setUp()
        k = [board.record(self.log, self.store, "cc7", ARC, "add", f"cc7#{n}", {"lede": f"item {n}"}, owner="cc7")
             for n in (1, 2, 3)]
        board.record(self.log, self.store, "cc7", ARC, "done", "cc7#1", {}, owner="cc7")
        self.defer = board.record(self.log, self.store, "cc7", ARC, "defer", "cc7#2",
                                  {"home": "ledger.py", "trigger": "a render over 1 s"}, owner="cc7")
        board.record(self.log, self.store, "zz", "OTHER", "add", "zz#1", {"lede": "another arc"}, owner="zz")
        self.keys = k

    def test_the_table_is_the_arcs_open_board_with_its_evidence(self):
        rows = {r["item"]: r for r in ledger.project(self.store, ARC)["rows"]}
        self.assertEqual(sorted(rows), ["cc7#2", "cc7#3"], "built items and other arcs are not live state")
        self.assertEqual((rows["cc7#2"]["state"], rows["cc7#2"]["owner"], rows["cc7#2"]["evidence"],
                          rows["cc7#2"]["next"]), ("deferred", "cc7", self.defer["id"], "a render over 1 s"))
        self.assertEqual(rows["cc7#3"]["state"], "tobuild")

    def test_an_open_review_is_a_row_until_its_result(self):
        self.room.call("cc7", "review", {"op": "request", "review_id": "r1", "paths": [{"path": "a.py", "sha": SHA}]})
        rows = {r["item"]: r for r in ledger.project(self.store, ARC)["rows"]}
        self.assertEqual(rows["review r1 a.py"]["state"], "due")
        self.room.call("occ", "review", {"op": "result", "review_id": "r1", "status": "pass",
                                         "paths": [{"path": "a.py", "sha": SHA}]})
        self.assertNotIn("review r1 a.py", {r["item"] for r in ledger.project(self.store, ARC)["rows"]})

    def test_rulings_and_the_owners_words_start_after_the_last_canon_promotion(self):
        self.as_oc()
        self.note({"ruling": "old", "why": "w", "refs": ["room:1"]})
        self.owner("before the promotion")
        self.note({"ruling": "promoted", "why": "w", "refs": ["room:2"], "canon": "3e26ce2"}, who="oc1")
        after = self.note({"ruling": "new", "why": "because", "refs": ["room:3"]})
        said = self.owner("after the promotion")
        self.owner("another arc's", arc="OTHER")
        p = ledger.project(self.store, ARC)
        self.assertEqual([r["id"] for r in p["rulings"]], [after["id"]])
        self.assertEqual([e["id"] for e in p["jake"]], [said["id"]])

    def test_the_cursor_is_the_newest_room_rowid_in_the_snapshot(self):
        last = self.owner("newest")
        self.assertEqual(ledger.project(self.store, ARC)["cursor"], last["source"]["rowid"])

    def test_every_projected_field_derives_from_log_rows(self):
        """cxc2 room:41395 / oc room:41345: nothing in the projection that the log can't regenerate. A store rebuilt
        from the log alone projects and renders the same thing."""
        self.note({"ruling": "r", "why": "w", "refs": ["room:1"]}, who=Principal("oc", 5))
        self.owner("words")
        self.room.call("cc7", "review", {"op": "request", "review_id": "r2", "paths": [{"path": "b.py", "sha": SHA}]})
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(ledger.project(fresh, ARC), ledger.project(self.store, ARC))
        self.assertEqual(ledger.render(ledger.project(fresh, ARC, own=("oc", 5)), "oc", 5, "next"),
                         ledger.render(ledger.project(self.store, ARC, own=("oc", 5)), "oc", 5, "next"))

    def test_the_same_events_render_the_same_document(self):
        a = ledger.render(ledger.project(self.store, ARC, own=("cc7", 5)), "cc7", 5, "next")
        self.assertEqual(a, ledger.render(ledger.project(self.store, ARC, own=("cc7", 5)), "cc7", 5, "next"))
        self.assertIn("cc7#2", a)
        self.assertIn(f"room:{ledger.project(self.store, ARC)['cursor']}", a)


class Bound(Base):
    """note 73581, cxc2 73676: the handoff document is a short action doc. Next, this generation's notes and the rows
    the chair owns or touched this generation, each cut to its quota, so it never passes config.HANDOFF_BYTES; a line
    alone over its quota is left out by id, and accumulated history never refuses."""

    def render(self, chair="cc7", g=5, nxt="next"):
        return ledger.render(ledger.project(self.store, ARC, own=(chair, g)), chair, g, nxt)

    def test_a_large_board_and_many_notes_stay_under_20_kb(self):
        for n in range(500):
            board.record(self.log, self.store, "cc7", ARC, "add", f"cc7#{n}", {"lede": "a long lede " * 20},
                         owner="cc7", generation=5)
        for n in range(200):
            self.note({"ruling": f"ruling {n} " + "x" * 370, "why": "w", "refs": [f"room:{n}"]}, who=Principal("cc7", 5))
        text = self.render(nxt="n" * config.NEXT_BYTES)
        self.assertLessEqual(len(text.encode("utf-8")), config.HANDOFF_BYTES)
        self.assertRegex(text, r"- \d+ notes omitted: `log kind=system q=note:` from cc7")
        self.assertRegex(text, r"- \d+ rows omitted: `board op=show owner=cc7`")

    def test_a_line_alone_over_its_quota_is_left_out_by_id(self):
        board.record(self.log, self.store, "cc7", ARC, "add", "cc7#1", {"lede": "short"}, owner="cc7")
        board.record(self.log, self.store, "cc7", ARC, "add", "cc7#2", {"lede": "y" * 150}, owner="cc7")
        note = self.note({"ruling": "z" * 150, "why": "w", "refs": ["room:1"]}, who=Principal("cc7", 5))
        room = 80 + ledger.POINTER_BYTES                  # each section's quota carries its pointer line
        with mock.patch.object(config, "ROWS_BYTES", room), mock.patch.object(config, "NOTES_BYTES", room):
            text = self.render()
        self.assertIn("- cc7#1 short", text)
        self.assertIn("1 rows omitted: `board op=show owner=cc7` (cc7#2 over its quota alone)", text)
        self.assertIn(f"1 notes omitted: `log kind=system q=note:` from cc7 ({note['id']} over its quota alone)", text)

    def test_an_omitted_id_of_any_length_never_breaks_the_bound(self):
        """Fable F11: a review item's id carries the file's name, which nothing caps; its pointer is cut, so the 20 KB
        raise stays unreachable."""
        self.room.call("cc7", "review", {"op": "request", "review_id": "r1",
                                         "paths": [{"path": "a" * 30_000 + ".py", "sha": SHA}]})
        text = self.render(nxt="n" * config.NEXT_BYTES)
        self.assertLessEqual(len(text.encode("utf-8")), config.HANDOFF_BYTES)
        self.assertIn("1 rows omitted: `board op=show owner=cc7` (review r1 aaa", text)

    def test_a_note_its_generation_superseded_is_left_out(self):
        """Fable F2b: a same-generation supersession retires the older line from the handoff, as from the boot slice."""
        old = self.note({"ruling": "first reading", "why": "w", "refs": ["room:1"]}, who=Principal("cc7", 5))
        self.note({"ruling": "corrected", "why": "w", "refs": [old["id"]], "supersedes": [old["id"]]},
                  who=Principal("cc7", 5))
        text = self.render()
        self.assertIn("corrected", text)
        self.assertNotIn("first reading", text)

    def test_an_oversize_next_is_refused_by_name(self):
        with self.assertRaisesRegex(ledger.LedgerError, f"over {config.NEXT_BYTES}"):
            self.render(nxt="n" * (config.NEXT_BYTES + 1))

    def test_rows_are_the_chairs_own_and_the_ones_it_touched_this_generation(self):
        board.record(self.log, self.store, "cc7", ARC, "add", "cc7#1", {"lede": "mine"}, owner="cc7")
        board.record(self.log, self.store, "zz", ARC, "add", "zz#1", {"lede": "theirs, untouched"}, owner="zz")
        board.record(self.log, self.store, "zz", ARC, "add", "zz#2", {"lede": "theirs, touched now"}, owner="zz")
        board.record(self.log, self.store, "zz", ARC, "add", "zz#3", {"lede": "theirs, touched before"}, owner="zz")
        for key, g in (("zz#2", 5), ("zz#3", 4)):
            board.record(self.log, self.store, "cc7", ARC, "defer", key, {"home": "h", "trigger": "t"}, owner="cc7",
                         generation=g)
        text = self.render()
        self.assertIn("cc7#1 mine", text)
        self.assertIn("zz#2 theirs, touched now", text)
        self.assertNotIn("zz#1", text)
        self.assertNotIn("zz#3", text, "a board event from an earlier generation doesn't spend this one's quota")

    def test_notes_are_this_generations_own(self):
        self.note({"ruling": "this generation", "why": "w", "refs": ["room:1"]}, who=Principal("cc7", 5))
        self.note({"ruling": "an earlier one", "why": "w", "refs": ["room:1"]}, who=Principal("cc7", 4))
        self.note({"ruling": "another chair's", "why": "w", "refs": ["room:1"]}, who=Principal("oc", 5))
        text = self.render()
        self.assertIn("this generation", text)
        self.assertNotIn("an earlier one", text)
        self.assertNotIn("another chair's", text)


class SeatSlice(Base):
    def test_a_chair_boots_with_its_own_notes_only(self):
        self.note({"ruling": "cc7's call", "why": "w", "refs": ["room:1"]}, who=Principal("cc7", 3))
        self.note({"ruling": "oc's call", "why": "w", "refs": ["room:1"]}, who=Principal("oc", 9))
        text = ledger.seat_slice(self.store, ARC, "cc7")
        self.assertIn("cc7's call", text)
        self.assertNotIn("oc's call", text)

    def test_a_chair_with_no_notes_gets_no_read(self):
        self.assertIsNone(ledger.seat_slice(self.store, ARC, "cc7"))
        self.assertIsNone(ledger.boot_context(self.store, ARC, "cc7"))


class BootSlice(Base):
    def test_the_owners_words_are_capped_by_count_and_bytes_with_a_cursor_to_the_rest(self):
        for n in range(30):
            self.owner(f"message {n}")
        text = ledger.boot_slice(self.store, ARC, notes=5, jake=5, cap=100_000)
        self.assertIn("message 29", text)
        self.assertNotIn("message 24", text)
        self.assertIn("25 older", text)
        small = ledger.boot_slice(self.store, ARC, notes=5, jake=30, cap=300)
        frame = small.replace(directives.render([], ARC), "")      # P22-3/4: the boards are carried whole, outside the words' cap
        self.assertLessEqual(len(frame.encode("utf-8")), 300 + 400, "the cap bounds the words, not the frame")
        self.assertIn("message 29", small)
        self.assertIn("older", small)

    def test_the_newest_notes_are_capped_too(self):
        for n in range(8):
            self.note({"ruling": f"ruling {n}", "why": "w", "refs": ["room:1"]})
        text = ledger.boot_slice(self.store, ARC, notes=3, jake=5, cap=100_000)
        self.assertIn("ruling 7", text)
        self.assertNotIn("ruling 4", text)
        self.assertIn("5 older", text)

    def test_a_superseded_note_leaves_the_slice_and_its_successor_names_it(self):
        """oc#111 2b (oc room:62243, cxc2 62232): explicit supersession only; the header counts it, the log keeps it."""
        old = self.note({"ruling": "old ruling", "why": "w", "refs": ["room:1"]})
        kept = self.note({"ruling": "cited ruling", "why": "w", "refs": ["room:1"]})
        new = self.note({"ruling": "new ruling", "why": "w", "refs": [old["id"], kept["id"]], "supersedes": [old["id"]]})
        text = ledger.boot_slice(self.store, ARC, notes=5, jake=5, cap=100_000)
        self.assertNotIn("old ruling", text)
        self.assertIn("cited ruling", text, "a ref alone never retires a note")
        self.assertIn(f"{new['id']} · oc · new ruling — w · refs {old['id']}, {kept['id']} · supersedes {old['id']}", text)
        self.assertIn("(2 shown, 1 superseded, 0 older", text)
        self.assertIn(old["id"], {e["id"] for e in self.notes()})
        with self.assertRaisesRegex(mcp.ToolError, "your own notes"):        # oc#188: refused, not merely ignored
            mcp.Room(self.store, self.log, "OTHER").call(
                "oc", "note", {"ruling": "x", "why": "w", "refs": [kept["id"]], "supersedes": [kept["id"]]})
        self.assertIn("cited ruling", ledger.boot_slice(self.store, ARC), "another arc's note retires nothing here")

    def test_supersedes_is_room_ids_that_are_also_refs(self):
        for bad, said in (({"supersedes": ["room:2"]}, "refs"), ({"supersedes": "room:1"}, "supersedes"),
                          ({"supersedes": []}, "supersedes"), ({"supersedes": ["abc1234"]}, "supersedes")):
            with self.subTest(bad=bad), self.assertRaisesRegex(mcp.ToolError, said):
                self.note(dict({"ruling": "x", "why": "w", "refs": ["room:1", "abc1234"]}, **bad))
        with self.assertRaisesRegex(mcp.ToolError, "supersedes"):
            self.note({"none": True, "supersedes": ["room:1"]})
        self.assertEqual(self.notes(), [], "a refused note records nothing")

    def test_an_empty_room_says_so(self):
        self.assertIn("none", ledger.boot_slice(self.store, ARC).lower())

    def test_the_boot_context_fails_open(self):
        """oc g61 room:43357: a render error must never stop an OC from booting; the file it reads says why."""
        self.owner("words")
        self.assertEqual(ledger.boot_context(self.store, ARC), ledger.boot_slice(self.store, ARC))
        before = len(self.log.since(0))
        with mock.patch.object(ledger, "project", side_effect=KeyError("board")):
            text = ledger.boot_context(self.store, ARC, log=self.log)
        self.assertIn("context unavailable: KeyError", text)
        self.assertIn("board", text)
        rows = self.log.since(0)[before:]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["meta"]["event"], "context_unavailable")


class Handoff(test_requests.Rig):
    """The seam (oc room:41262/41345): handoff(next=...) with no doc -> the room renders the document and files it the
    way a chair's own document is filed, so the successor's sha ack is unchanged."""

    def setUp(self):
        super().setUp()
        self.phase_path = self.ws / "phases.json"
        self.phase_patch = mock.patch.object(config, "PHASES", self.phase_path)
        self.phase_patch.start()
        self.addCleanup(self.phase_patch.stop)
        self.room.render_handoff = lambda chair, g, nxt, oc: ledger.handoff_doc(self.log, self.store, ARC, chair, g,
                                                                                 nxt, str(self.ws), oc=oc)

    def as_oc(self):
        was = roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)

    def test_next_renders_the_document_and_files_it(self):
        out = self.call(Principal("x1", 1), "handoff", {"next": "land slice 1"})
        r = self.reqs.get(out["request"])
        path = pathlib.Path(r["doc"]["path"])
        self.assertEqual(path, self.ws / "_scratch" / "handoff" / "x1_g1_room.md")
        text = path.read_text(encoding="utf-8")
        self.assertIn("land slice 1", text)
        self.assertIn("log cursor room:", text)

    def test_no_note_this_generation_is_a_loud_flag_not_a_block(self):
        out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        text = pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text(encoding="utf-8")
        self.assertTrue(text.splitlines()[1].startswith("⚠ no notes recorded this generation"))
        warns = self.events("note_missing")
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0]["kind"], "say", "loud: a chair reads it")

    def test_a_note_this_generation_clears_the_flag(self):
        self.call(Principal("x1", 1), "note", {"none": True})
        out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        text = pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text(encoding="utf-8")
        self.assertNotIn("no notes recorded", text)
        self.assertEqual(self.events("note_missing"), [])

    def test_an_earlier_generations_note_does_not_count(self):
        self.call(Principal("x1", 0), "note", {"none": True})
        out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        self.assertIn("no notes recorded", pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text("utf-8"))

    def test_doc_or_next_one_of_them(self):
        with self.assertRaisesRegex(mcp.ToolError, "doc or next"):
            self.call(Principal("x1", 1), "handoff", {})
        with self.assertRaisesRegex(mcp.ToolError, "doc or next"):
            self.call(Principal("x1", 1), "handoff", {"doc": self.doc(), "next": "n"})

    def test_a_render_failure_refuses_and_files_nothing(self):
        def broken(*_):
            raise OSError("disk full")
        self.room.render_handoff = broken
        with self.assertRaisesRegex(mcp.ToolError, "could not render.*disk full"):
            self.call(Principal("x1", 1), "handoff", {"next": "n"})
        self.assertEqual(self.reqs.open_for("x1"), [])

    def test_a_chairs_own_document_still_works(self):
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertEqual(self.reqs.get(out["request"])["doc"]["path"], self.doc())

    def test_an_oversize_next_refuses_and_files_nothing(self):
        with self.assertRaisesRegex(mcp.ToolError, f"handoff: next is \\d+ bytes, over {config.NEXT_BYTES}"):
            self.call(Principal("x1", 1), "handoff", {"next": "n" * (config.NEXT_BYTES + 1)})
        self.assertEqual(self.reqs.open_for("x1"), [])

    def test_an_oc_may_not_hand_off_its_own_document(self):
        self.as_oc()
        self.call(Principal("x1", 1), "note", {"none": True})
        with self.assertRaisesRegex(mcp.ToolError, "an OC hands off with next"):
            self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertEqual(self.reqs.open_for("x1"), [])

    def test_an_oc_with_no_note_this_generation_is_refused(self):
        self.as_oc()
        with self.assertRaisesRegex(mcp.ToolError, "records a note this generation first"):
            self.call(Principal("x1", 1), "handoff", {"next": "n"})
        self.assertEqual(self.reqs.open_for("x1"), [])

    def test_an_oc_handoff_files_with_a_proposed_changelog_digest_and_names_it(self):
        self.as_oc()
        self.call(Principal("x1", 1), "note", {"ruling": "keep it short", "why": "usage", "refs": ["room:73581"]})
        out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        digest = self.ws / "_scratch" / "handoff" / "x1_g1_changelog.md"
        text = digest.read_text(encoding="utf-8")
        self.assertIn("PROPOSED", text)
        self.assertIn("keep it short\n  why: usage\n  refs room:73581", text)
        doc = pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text(encoding="utf-8")
        self.assertIn(f"Proposed changelog digest: {digest.as_posix()}", doc)
        filed = self.events("request_filed")[-1]
        self.assertEqual(filed["meta"]["changelog"], digest.as_posix())
        self.assertIn(digest.as_posix(), filed["body"])
        self.assertFalse((self.ws / "canon").exists(), "the daemon never writes canon")

    def test_a_non_oc_handoff_has_no_digest(self):
        out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        self.assertFalse((self.ws / "_scratch" / "handoff" / "x1_g1_changelog.md").exists())
        self.assertIsNone(self.events("request_filed")[-1]["meta"]["changelog"])
        self.assertNotIn("changelog", pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text("utf-8"))

    def test_oc_advisory_carries_unmapped_done_rows_without_blocking_and_non_oc_does_not_read_phases(self):
        self.as_oc()
        self.room.phase_ledger = phases.FileLedger(self.store, ARC, self.ws, "fixture", self.phase_path)
        self.phase_path.write_text(json.dumps({"phases": [], "observed": []}), encoding="utf-8")
        self.call(Principal("x1", 1), "note", {"none": True})
        key = self.call(Principal("x1", 1), "board", {"op": "add", "lede": "no code"})["key"]
        self.call(Principal("x1", 1), "board", {"op": "done", "key": key})
        out = self.call(Principal("x1", 1), "handoff", {"next": "reconcile"})
        text = pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text("utf-8")
        self.assertIn("Ledger candidates", text)
        self.assertIn("built unmatched candidate", text)
        self.assertIn(key, text)
        self.assertFalse((self.ws / "canon").exists())

    def test_non_oc_handoff_never_captures_or_renders_the_ledger_check(self):
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("non-OC read")):
            out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        text = pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text("utf-8")
        self.assertNotIn("Ledger candidates", text)


class Snapshot(test_lifecycle.Rig):
    """cxc2 room:41233: at an OC compaction the room snapshots if it can; a failed snapshot warns loudly and never
    blocks."""

    def row_oc(self):
        return self.row("oc", "OC", "s-oc", 10)

    def test_each_new_compaction_snapshots_once(self):
        took = []
        self.watch.snapshot = lambda seat, sid, n: took.append((seat, n))
        self.comps["s-oc"] = 1
        self.watch.pass_([self.row_oc()])
        self.watch.pass_([self.row_oc()])
        self.comps["s-oc"] = 2
        self.watch.pass_([self.row_oc()])
        self.assertEqual(took, [("oc", 1), ("oc", 2)])

    def test_a_failed_snapshot_is_one_loud_event_and_the_pass_goes_on(self):
        def broken(*_):
            raise OSError("no space")
        self.watch.snapshot = broken
        self.comps["s-oc"] = 1
        self.watch.pass_([self.row_oc()])
        warn = [e for e in self.room.store.events.values() if (e.get("meta") or {}).get("event") == "snapshot_failed"]
        self.assertEqual(len(warn), 1)
        self.assertIn("no space", warn[0]["body"])
        self.assertIn(("oc", "order", "oc_compaction"), self.said(), "the pass's own orders still go out")

    def test_the_snapshot_file_is_the_rendered_projection(self):
        path = ledger.snapshot(self.room.store, config.ROOM_ARC, "oc", 7, str(self.dir), 2)
        self.assertEqual(pathlib.Path(path), self.dir / "_scratch" / "handoff" / "oc_g7_compact2.md")
        self.assertIn("log cursor room:", pathlib.Path(path).read_text(encoding="utf-8"))


TOML = ('[chairs.oc1]\nvendor = "claude"\nroles = ["OC"]\n[chairs.e1]\nvendor = "claude"\nroles = ["ENG"]\n'
        '[chairs.e2]\nvendor = "claude"\nroles = ["ENG"]\n[chairs.q1]\nvendor = "claude"\nroles = ["QC"]\n'
        '[chairs.dsk]\nvendor = "claude"\nroles = ["DESK"]\n'
        '[chairs.z1]\nvendor = "claude"\nroles = ["ENG"]\narc = "Other_arc"\n')


class Rows(Base):
    """oc#188 (oc room:133186, 133312): one concise line per row; own = same chair, any generation; the views never cross
    arcs; a change row is landed by the Desk."""

    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.arc = config.ROOM_ARC

    def row(self, who, ruling="a call", **more):
        return self.note(dict({"ruling": ruling, "refs": ["room:1"]}, **more), who=who)

    def change(self, who, line="did it", **more):
        return self.room.call(who, "change", dict({"line": line, "key": "oc#1"}, **more))

    def test_the_cap_is_300_for_an_oc_and_400_for_any_other_chair_and_a_long_row_is_refused_not_cut(self):
        self.row(Principal("oc1", 1), "r" * 200, why="w" * 100)                                  # 300: fits
        with self.assertRaisesRegex(mcp.ToolError, "301 characters, over your 300"):
            self.row(Principal("oc1", 1), "r" * 200, why="w" * 101)
        self.row(Principal("e1", 1), "r" * 300, why="w" * 100)                                   # 400: fits
        with self.assertRaisesRegex(mcp.ToolError, "401 characters, over your 400"):
            self.row(Principal("e1", 1), "r" * 300, why="w" * 101)
        self.assertEqual(len(self.notes()), 2, "a refused row records nothing and nothing was trimmed")

    def test_a_row_records_the_roles_its_chair_holds(self):
        out = self.row(Principal("e1", 3))
        self.assertEqual(self.store.events[out["id"]]["meta"]["roles"], ["ENG"])

    def test_a_successor_retires_its_predecessors_row_but_never_another_chairs(self):
        old = self.row(Principal("e1", 3), "stale state")
        theirs = self.row(Principal("q1", 1), "not e1's")
        out = self.note({"retire": [old["id"]]}, who=Principal("e1", 4))                          # same chair, later generation
        self.assertEqual(out["note"], "retired")
        for args in ({"retire": [theirs["id"]]},
                     {"ruling": "replaces", "refs": [theirs["id"]], "supersedes": [theirs["id"]]}):
            with self.subTest(args=args), self.assertRaisesRegex(mcp.ToolError, "your own notes"):
                self.note(args, who=Principal("e1", 4))
        with self.assertRaisesRegex(mcp.ToolError, "your own notes"):
            self.note({"retire": ["room:9999"]}, who=Principal("e1", 4))                          # not even a row

    def test_the_views_show_current_rows_and_history_shows_the_retired_marked(self):
        old = self.row(Principal("e1", 3), "stale state")
        keep = self.row(Principal("e1", 4), "current state")
        tomb = self.note({"retire": [old["id"]]}, who=Principal("e1", 4))
        now = self.room.call("e1", "rows", {})["rows"]
        self.assertEqual([r["id"] for r in now], [keep["id"]])
        past = {r["id"]: r for r in self.room.call("e1", "rows", {"history": True})["rows"]}
        self.assertEqual(past[old["id"]]["retired_by"], tomb["id"])
        self.assertTrue(past[tomb["id"]]["tombstone"])
        self.assertIn(keep["id"], past)

    def test_a_role_cohort_spans_chairs_and_generations_and_a_chair_view_only_its_own(self):
        a, b, c = self.row(Principal("e1", 1)), self.row(Principal("e2", 7)), self.row(Principal("q1", 2))
        eng = {r["id"] for r in self.room.call("q1", "rows", {"role": "ENG"})["rows"]}
        self.assertEqual(eng, {a["id"], b["id"]})
        self.assertEqual({r["id"] for r in self.room.call("q1", "rows", {"chair": "q1"})["rows"]}, {c["id"]})
        self.assertEqual({r["id"] for r in self.room.call("q1", "rows", {"chair": "e2", "role": "ENG"})["rows"]}, {b["id"]})

    def test_no_view_ever_crosses_an_arc(self):
        mine = self.row(Principal("e1", 1))
        other = self.row(Principal("z1", 1), "in the other arc")
        self.assertEqual(self.store.events[other["id"]]["arc"], "Other_arc")
        chg = self.change(Principal("z1", 1), "a change over there")
        for who, foreign in (("e1", other["id"]), ("z1", mine["id"])):
            ids = {r["id"] for r in self.room.call(who, "rows", {"history": True})["rows"]}
            self.assertNotIn(foreign, ids)
        self.assertNotIn(chg["id"], {r["id"] for r in self.room.call("e1", "rows", {})["rows"]})
        self.assertNotIn(chg["id"], {r["id"] for r in ledger.rows_view(self.store, self.arc)["rows"]})
        with self.assertRaisesRegex(mcp.ToolError, "your own notes"):                             # nor can a row be retired across
            self.note({"retire": [other["id"]]}, who=Principal("e1", 1))

    def mixed(self):
        """Over ten notes, two arcs, several chairs and generations: none rows, a tombstone, supersede chains. -> ids by name."""
        ids, e1 = {}, Principal("e1", 3)
        ids["first"] = self.row(Principal("e1", 1), "first call")["id"]
        ids["stale"] = self.row(Principal("e1", 2), "stale state")["id"]
        ids["other_chair"] = self.row(Principal("e2", 7), "e2 call")["id"]
        ids["none"] = self.note({"none": True}, who=e1)["id"]
        ids["qc"] = self.row(Principal("q1", 2), "qc call", why="because")["id"]
        ids["foreign"] = self.row(Principal("z1", 1), "in the other arc")["id"]
        ids["old"] = self.row(e1, "old ruling")["id"]
        ids["new"] = self.note({"ruling": "replaces old", "refs": [ids["old"]], "supersedes": [ids["old"]]}, who=e1)["id"]
        ids["newer"] = self.note({"ruling": "replaces new", "refs": [ids["new"]], "supersedes": [ids["new"]]}, who=e1)["id"]
        ids["tomb"] = self.note({"retire": [ids["stale"]]}, who=Principal("e1", 4))["id"]
        for n in range(8):
            ids[f"bulk{n}"] = self.row(Principal("e1", 5), f"bulk {n}")["id"]
        ids["long"] = self.row(Principal("e1", 5), "short at first")["id"]
        self.store.events[ids["long"]]["meta"]["ruling"] = "L" * 700         # past the 600 cut; the tool refuses a long row
        return ids

    def test_a_notes_ask_matches_the_whole_log_projection_through_every_filter(self):
        """orch#154: kind="note" reads the note bucket; kind="all" does too (P55-16 F9). With no change rows the two must agree row for row,
        history and not, for every chair and role filter and limit (the cockpit's notes views are callers too)."""
        self.mixed()
        shown = 0
        for history in (False, True):
            for chair in (None, "e1", "e2", "q1", "z1"):
                for role in (None, "ENG", "QC"):
                    for limit in (1, 3, 10, 20, 50):
                        with self.subTest(history=history, chair=chair, role=role, limit=limit):
                            args = dict(chair=chair, role=role, history=history, limit=limit)
                            new = ledger.rows_view(self.store, self.arc, kind="note", **args)
                            self.assertEqual(new, ledger.rows_view(self.store, self.arc, kind="all", **args))
                            shown += len(new["rows"])
        self.assertGreater(shown, 100, "the comparison walked real rows")

    def test_the_bucket_read_keeps_the_marks_the_cut_and_the_arc(self):
        ids = self.mixed()
        self.assertGreater(len(self.notes()), 14)
        every = {r["id"]: r for r in ledger.rows_view(self.store, self.arc, kind="note", history=True, limit=50)["rows"]}
        self.assertEqual(len(every[ids["long"]]["text"]), 600, "the 600-character cut survives")
        self.assertEqual(every[ids["old"]]["retired_by"], ids["new"])
        self.assertTrue(every[ids["tomb"]]["tombstone"])
        self.assertNotIn(ids["foreign"], every)

    def test_a_retired_or_superseded_note_never_fills_a_slot_before_the_limit(self):
        ids = self.mixed()
        got = ledger.rows_view(self.store, self.arc, kind="note", limit=10)
        live = [r["id"] for r in got["rows"]]
        self.assertEqual(len(live), 10)
        self.assertEqual(live, sorted(live, key=lambda i: -int(i[5:])))
        for gone in ("none", "stale", "tomb", "old", "new", "foreign"):
            self.assertNotIn(ids[gone], live)
        self.assertIn(ids["newer"], {r["id"] for r in ledger.rows_view(self.store, self.arc, kind="note", chair="e1", limit=50)["rows"]})
        self.assertEqual(got["more"], len(ledger.rows_view(self.store, self.arc, kind="note", limit=50)["rows"]) - 10)

    def test_no_rows_ask_sieves_the_log_or_builds_the_board_and_reviews(self):
        """P55-16 F9: kind all and change read the note bucket too, not the whole-log projection, and the notes they read are
        the projection's own (with no upto or own, project()['notes'] IS the arc's note fold)."""
        self.mixed()
        self.change(Principal("e1", 5), "a change row to show")
        self.assertEqual(ledger.project(self.store, self.arc)["notes"], ledger._arc_notes(self.store, self.arc))
        for kind in ("all", "note", "change"):
            with self.subTest(kind=kind):
                want = ledger.rows_view(self.store, self.arc, kind=kind)
                self.assertTrue(want["rows"], "the comparison walked real rows")
                with mock.patch.object(ledger, "project", side_effect=AssertionError("project")), \
                        mock.patch.object(ledger.board, "build_board", side_effect=AssertionError("build_board")), \
                        mock.patch.object(ledger.reviews, "project", side_effect=AssertionError("reviews")), \
                        mock.patch.object(self.store, "all_events", side_effect=AssertionError("all_events")):
                    self.assertEqual(ledger.rows_view(self.store, self.arc, kind=kind), want)

    def test_no_note_reader_needs_the_note_bucket_which_may_be_evicted(self):
        self.mixed()
        with mock.patch.object(self.store, "bucket", side_effect=AssertionError("bucket")):
            ledger.rows_view(self.store, self.arc, kind="note")
            ledger.noted(self.store, "e1", 5)
            ledger.own_note_texts(self.store, "e1", 5)

    def test_a_change_row_is_one_line_tied_to_a_work_item_or_files_and_only_the_desk_lands_it(self):
        row = self.change(Principal("e1", 2), "Lists tab lands", files=["web/panels/lists.js"])
        with self.assertRaisesRegex(mcp.ToolError, "at most 240|over 240"):
            self.change(Principal("e1", 2), "x" * 241)
        with self.assertRaisesRegex(mcp.ToolError, "work item"):
            self.room.call("e1", "change", {"line": "no key, no files"})
        with self.assertRaisesRegex(mcp.ToolError, r"'orch#180 P23-161 huddle turns' is not a board key.*oc#12"):
            self.room.call("e1", "change", {"line": "bad key", "key": " orch#180 P23-161 huddle turns "})
        self.assertEqual(ledger.check_change({"line": "files only", "key": "  ", "files": ["a.py"]})["key"], "")     # no key stays legal
        with self.assertRaisesRegex(mcp.ToolError, "belong to op land"):
            self.change("e1", sha="abcdef1")
        with self.assertRaisesRegex(mcp.ToolError, "only the DESK holder"):
            self.room.call("e1", "change", {"op": "land", "sha": "abcdef1", "rows": [row["id"]]})
        with self.assertRaisesRegex(mcp.ToolError, "not found"):
            self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": ["room:9999"]})
        for key, val in (("line", "x"), ("key", "oc#1"), ("files", ["a.py"])):          # QCA F6 (room:143298)
            with self.subTest(key=key), self.assertRaisesRegex(mcp.ToolError, "belong to op record"):
                self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": [row["id"]], key: val})
        self.assertEqual(self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": [row["id"]]})["landed"], 1)
        shown = self.room.call("e1", "rows", {"kind": "change"})["rows"]
        self.assertEqual([(r["id"], r["sha"]) for r in shown], [(row["id"], "abcdef1")])


class Manifest(Base):
    """oc#188: the handoff records ONE immutable manifest; the document and the drift review read the log as of its cursor."""

    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.arc = config.ROOM_ARC

    def test_project_upto_ignores_every_row_after_the_cursor(self):
        first = self.note({"ruling": "before", "refs": ["room:1"]}, who=Principal("e1", 1))
        cursor = ledger.project(self.store, self.arc)["cursor"]
        self.note({"ruling": "after", "refs": ["room:1"]}, who=Principal("e1", 1))
        self.assertEqual([n["id"] for n in ledger.project(self.store, self.arc, upto=cursor)["notes"]], [first["id"]])
        self.assertEqual(len(ledger.project(self.store, self.arc)["notes"]), 2)

    def test_one_manifest_per_generation_with_cursor_rows_roles_and_next(self):
        a = self.note({"ruling": "mine", "refs": ["room:1"]}, who=Principal("e1", 4))
        self.note({"ruling": "another chair's", "refs": ["room:1"]}, who=Principal("q1", 4))
        got = ledger.file_manifest(self.log, self.store, self.arc, "e1", 4, ["ENG"], "the next steps")
        m = got["meta"]
        self.assertEqual((m["chair"], m["generation"], m["roles"], m["rows"], m["next"]),
                         ("e1", 4, ["ENG"], [a["id"]], "the next steps"))
        self.note({"ruling": "later", "refs": ["room:1"]}, who=Principal("e1", 4))
        again = ledger.file_manifest(self.log, self.store, self.arc, "e1", 4, ["ENG"], "changed my mind")
        self.assertEqual(again["id"], got["id"], "a retry reuses the manifest: the cursor never moves")
        self.assertEqual(len(self.store.bucket(("event", ledger.MANIFEST))), 1)
        self.assertEqual(ledger.handoff_bound(self.store, "e1", 4), {"upto": m["cursor"], "relay": set()})
        self.assertEqual(ledger.handoff_bound(self.store, "e1", 5), {})

    def test_a_relay_event_that_arrived_after_the_manifest_is_out_of_its_projection(self):
        """cxqc F1 (room:134610, 134707): a relay file has no rowid and its ts is its author's, so neither a later ts nor
        a delayed import with an OLDER ts may enter the document or the review; the manifest's receipt list decides."""
        def relay(name, ts):
            self.store.upsert_event({"id": f"relay:{name}", "ts": ts, "arc": self.arc, "from": "jake", "to": ["oc"],
                                     "kind": "say", "subject": "", "body": name, "refs": [], "meta": {},
                                     "source": {"type": "relay_file"}})
        relay("before", "2000-01-01T00:00:00Z")
        got = ledger.file_manifest(self.log, self.store, self.arc, "e1", 4, ["ENG"], "n")
        self.assertEqual(got["meta"]["relay"], ["relay:before"])
        relay("later ts", "2999-01-01T00:00:00Z")
        relay("delayed import, older ts", "1999-01-01T00:00:00Z")            # written before, imported after
        bound = ledger.handoff_bound(self.store, "e1", 4)
        said = [j["body"] for j in ledger.project(self.store, self.arc, **bound)["jake"]]
        self.assertEqual(said, ["before"])
        self.assertEqual(len(ledger.project(self.store, self.arc)["jake"]), 3)

    def test_the_no_note_flag_reads_the_same_bounded_projection_as_the_document(self):
        """cxqc F2 (room:134710): a note added after the manifest, while the review waits, must not clear the warning
        for a document that does not show it."""
        ledger.file_manifest(self.log, self.store, self.arc, "e1", 4, ["ENG"], "n")
        self.note({"ruling": "written after the call", "refs": ["room:1"]}, who=Principal("e1", 4))
        doc = ledger.handoff_doc(self.log, self.store, self.arc, "e1", 4, "n", str(self.dir))["doc"]
        text = pathlib.Path(doc).read_text(encoding="utf-8")
        self.assertIn(ledger.FLAG, text)
        self.assertNotIn("written after the call", text)

    def test_the_document_is_rendered_as_of_the_cursor(self):
        self.note({"ruling": "in the manifest", "refs": ["room:1"]}, who=Principal("e1", 4))
        ledger.file_manifest(self.log, self.store, self.arc, "e1", 4, ["ENG"], "n")
        self.note({"ruling": "written after the call", "refs": ["room:1"]}, who=Principal("e1", 4))
        doc = ledger.handoff_doc(self.log, self.store, self.arc, "e1", 4, "n", str(self.dir))["doc"]
        text = pathlib.Path(doc).read_text(encoding="utf-8")
        self.assertIn("in the manifest", text)
        self.assertNotIn("written after the call", text)

    def test_the_previous_mark_is_the_chairs_newest_earlier_generation_manifest(self):
        self.assertEqual(ledger.prev_cursor(self.store, "e1", 3), 0)
        self.note({"ruling": "g2 row", "refs": ["room:1"]}, who=Principal("e1", 2))
        g2 = ledger.file_manifest(self.log, self.store, self.arc, "e1", 2, ["ENG"], "n")
        self.note({"ruling": "g3 row", "refs": ["room:1"]}, who=Principal("e1", 3))
        ledger.file_manifest(self.log, self.store, self.arc, "q1", 1, ["QC"], "n")            # another chair's is never it
        self.assertEqual(ledger.prev_cursor(self.store, "e1", 3), g2["meta"]["cursor"])
        self.assertEqual(ledger.prev_cursor(self.store, "e1", 2), 0, "a generation's mark is an EARLIER one's")
        self.assertEqual(ledger.prev_cursor(self.store, "e1", None), 0)

    def test_an_evicted_manifest_is_still_found_by_chair_and_generation_and_marks_the_window(self):
        from room import eviction
        store = Store()
        with mock.patch.object(eviction, "MANIFEST_CAP", 2):
            eviction.register(store, self.log)
        made = {g: ledger.file_manifest(self.log, store, self.arc, "e1", g, ["ENG"], "n") for g in range(1, 8)}
        other = ledger.file_manifest(self.log, store, self.arc, "q1", 1, ["QC"], "n")
        hot = store._index[("event", ledger.MANIFEST)]
        self.assertLess(len(hot), 8)                                                         # the trim really dropped some dicts
        self.assertNotIn(made[1]["id"], store.events)
        for g in (1, 2, 7):                                                                  # an evicted and a hot one read the same
            got = ledger.manifest_of(store, "e1", g)
            self.assertEqual((got["id"], got["meta"]), (made[g]["id"], made[g]["meta"]))
        self.assertEqual(ledger.manifest_of(store, "e1")["id"], made[7]["id"])
        self.assertEqual(ledger.manifest_of(store, "q1")["id"], other["id"])
        self.assertIsNone(ledger.manifest_of(store, "e1", 99))
        self.assertEqual(ledger.handoff_bound(store, "e1", 1)["upto"], made[1]["meta"]["cursor"])
        self.assertEqual(ledger.prev_cursor(store, "e1", 3), made[2]["meta"]["cursor"])
        self.assertEqual(ledger.window_start(store, "e1", 3),
                         {"since": made[2]["meta"]["cursor"], "gen": 2, "basis": "earlier-generation manifest"})
        self.assertEqual(ledger.window_start(store, "e1", 1), {"since": 0, "gen": None, "basis": "log start"})

    def test_the_handoff_tool_records_the_manifest_and_a_refused_call_records_none(self):
        self.room.requests = mock.Mock()
        self.room.render_handoff = lambda chair, g, nxt, oc: {"doc": "d.md", "changelog": None}
        with self.assertRaisesRegex(mcp.ToolError, "1536"):
            self.room.call("e1", "handoff", {"next": "n" * (config.NEXT_BYTES + 1)})
        self.assertEqual(self.store.bucket(("event", ledger.MANIFEST)), ())
        self.room.call("e1", "handoff", {"next": "steps"})
        self.assertEqual(len(self.store.bucket(("event", ledger.MANIFEST))), 1)

    def test_a_successor_catches_up_on_other_chairs_rows_after_the_cursor(self):
        self.note({"ruling": "e1's own", "refs": ["room:1"]}, who=Principal("e1", 4))
        ledger.file_manifest(self.log, self.store, self.arc, "e1", 4, ["ENG"], "n")
        self.note({"ruling": "q1 spoke after", "refs": ["room:1"]}, who=Principal("q1", 1))
        self.room.call("q1", "change", {"line": "q1 changed after", "key": "oc#2"})
        self.note({"ruling": "e1 itself after", "refs": ["room:1"]}, who=Principal("e1", 5))
        text = ledger.seat_slice(self.store, self.arc, "e1")
        self.assertIn("## Since your predecessor's handoff", text)
        self.assertIn("q1 spoke after", text)
        self.assertIn("q1 changed after", text)
        self.assertEqual(text.count("e1 itself after"), 1, "its own rows are the notes list, not the catch-up")

    def test_phase_snapshot_uses_cursor_rows_not_cached_board_and_retry_never_reads_new_phases(self):
        phase_path = self.dir / "phases.json"
        raw = b'{"phases": [], "observed": []}'
        phase_path.write_bytes(raw)
        board.record(self.log, self.store, "oc1", self.arc, "add", "oc1#1", {"lede": "before"}, owner="oc1")
        row = ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"],
                                   {"line": "before", "key": "oc1#1", "files": []})
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        real_project = ledger.project

        def after_project(*args, **kwargs):
            p = real_project(*args, **kwargs)
            board.record(self.log, self.store, "oc1", self.arc, "add", "oc1#2", {"lede": "late"}, owner="oc1")
            late = ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"],
                                        {"line": "late", "key": "oc1#2", "files": []})
            ledger.land(self.log, self.store, "dsk", self.arc, "abcdef2", [late["id"]])
            self.store.set_board({"boards": []})
            return p

        with mock.patch.object(config, "PHASES", phase_path), mock.patch.object(ledger, "project", after_project):
            service = phases.FileLedger(self.store, self.arc, self.dir, "fixture", phase_path)
            manifest = ledger.file_manifest(self.log, self.store, self.arc, "oc1", 1, ["OC"], "n",
                                            phase_service=service)
        check = manifest["meta"]["phase_check"]
        self.assertEqual(check["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual([r["key"] for r in check["entries"]], ["oc1#1"])
        self.assertEqual(check["entries"][0]["landings"], [{"id": row["id"], "sha": "abcdef1"}])
        phase_path.write_bytes(b"{")
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("retry read")):
            again = ledger.file_manifest(self.log, self.store, self.arc, "oc1", 1, ["OC"], "n")
            got = ledger.handoff_doc(self.log, self.store, self.arc, "oc1", 1, "n", self.dir, oc=True)
        self.assertEqual(again["id"], manifest["id"])
        text = pathlib.Path(got["doc"]).read_text("utf-8")
        self.assertIn(check["sha256"], text)
        self.assertIn(manifest["id"], text)
        self.assertIn("oc1#1", text)
        self.assertNotIn("oc1#2", text)

    def test_legacy_manifest_and_unreadable_phases_are_unavailable_not_clean(self):
        manifest = ledger.file_manifest(self.log, self.store, self.arc, "oc1", 1, ["ENG"], "n")
        got = ledger.handoff_doc(self.log, self.store, self.arc, "oc1", 1, "n", self.dir, oc=True)
        text = pathlib.Path(got["doc"]).read_text("utf-8")
        self.assertIn("unavailable", text)
        self.assertIn(manifest["id"], text)
        with mock.patch.object(config, "PHASES", self.dir / "missing.json"):
            ledger.file_manifest(self.log, self.store, self.arc, "oc1", 2, ["OC"], "n")
        got = ledger.handoff_doc(self.log, self.store, self.arc, "oc1", 2, "n", self.dir, oc=True)
        self.assertIn("unavailable", pathlib.Path(got["doc"]).read_text("utf-8"))

    def test_candidate_section_spends_existing_budget_and_reports_denominator(self):
        from room import phase_check
        p = ledger.project(self.store, self.arc)
        items = [{"key": f"oc#{i}", "project": self.arc, "section": "built", "events": []} for i in range(500)]
        snapshot = dict(phase_check.project({"phases": [], "observed": []}, self.arc, items, []),
                        sha256="a" * 64, error=None)
        p["phase_check"], p["phase_manifest"] = snapshot, "room:9"
        text = ledger.render(p, "oc1", 1, "n" * config.NEXT_BYTES,
                             drift=("## Drift review", ["x" * 200 for _ in range(100)]))
        self.assertLessEqual(len(text.encode()), config.HANDOFF_BYTES)
        self.assertIn("500", text)
        self.assertIn("shown", text)
        self.assertIn("omitted", text)


class LandAdvisory(Base):
    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.arc = config.ROOM_ARC
        self.phase_path = self.dir / "phases.json"
        self.phase_path.write_text(json.dumps({"phases": [{"id": 19, "observations": [
            {"name": "oc#23", "description": "", "acceptance": "whole"}]}], "observed": []}), encoding="utf-8")
        self.room.phase_ledger = phases.FileLedger(self.store, self.arc, self.dir, "fixture", self.phase_path)
        patch = mock.patch.object(config, "PHASES", self.phase_path)
        patch.start()
        self.addCleanup(patch.stop)

    def rows(self):
        return [self.room.call("e1", "change", {"line": "part", "key": key, "files": ["room/a.py"]})["id"]
                for key in ("oc#23", "oc#23", "")]

    def test_one_candidate_summary_per_successful_call_dedupes_keys_and_declares_repeat_policy(self):
        ids = self.rows()
        for _ in range(2):
            out = self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": ids})
            self.assertEqual(out["landed"], 3)
        mail = list(self.store.bucket(("event", "phase_check_notice")))
        self.assertEqual(len(mail), 2)
        self.assertEqual(mail[0]["to"], ["oc1"])
        self.assertEqual(mail[0]["body"].count("oc#23"), 1)
        self.assertIn("candidate", mail[0]["body"].lower())
        self.assertIn("file-only", mail[0]["body"])
        self.assertIn("repeat", mail[0]["body"].lower())
        self.assertIn(out["id"], mail[1]["refs"])

    def test_failed_or_unavailable_advisory_never_changes_landing_echo(self):
        ids = self.rows()
        original = db.record

        def refuse_mail(*args, **kwargs):
            if kwargs.get("meta", {}).get("event") == "phase_check_notice":
                raise OSError("mail failed")
            return original(*args, **kwargs)

        with mock.patch.object(db, "record", refuse_mail):
            out = self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": ids})
        self.assertEqual(out["landed"], 3)
        self.assertEqual({r["sha"] for r in ledger.change_rows(self.store, self.arc)}, {"abcdef1"})
        self.assertIn("mail failed", self.store.errors["phase_check_notice"]["detail"])
        self.phase_path.write_bytes(b"{")
        out = self.room.call("dsk", "change", {"op": "land", "sha": "abcdef2", "rows": ids})
        self.assertEqual(out["landed"], 3)
        self.assertIn("unavailable", self.store.bucket(("event", "phase_check_notice"))[-1]["body"])

    def test_rejected_land_and_other_arcs_never_emit_an_advisory(self):
        ids = self.rows()
        self.room.call("z1", "change", {"line": "foreign", "key": "oc#999"})
        with self.assertRaises(mcp.ToolError):
            self.room.call("e1", "change", {"op": "land", "sha": "abcdef1", "rows": ids})
        self.assertEqual(self.store.bucket(("event", "phase_check_notice")), ())
        self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": ids})
        self.assertNotIn("oc#999", self.store.bucket(("event", "phase_check_notice"))[0]["body"])


class DBAdvisory(Base):
    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.arc = config.ROOM_ARC
        self.authority = self.owner("fixture phase authority", arc=self.arc)["id"]
        self.service = phases.Ledger(self.log, self.store, self.arc, self.dir)
        from room.tests.test_phases import fixture
        source, mapping = fixture()
        self.service.import_data(source, mapping, {"sha256": "fixture"}, "oc1", 1)
        self.room.phase_ledger = self.service
        self.counter = 0

    def rule(self, op, **fields):
        """The retired rulings and the adds, appended in their old shape: the window and _cleared read that history."""
        return legacy_ledger.rule(self.service, op, actor="oc1", generation=1, authority=[self.authority],
                                  evidence="fixture evidence", **fields)

    def keyed(self):
        self.rule("add_item", phase_id=16, item_id="P16-9", fields={
            "name": "No board key in prose", "description": "plain text", "acceptance": "real behavior",
            "board_keys": ["oc#333"]})
        board.record(self.log, self.store, "oc1", self.arc, "add", "oc#333", {"lede": "fixture"}, owner="oc1")
        return ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"],
                                    {"line": "part", "key": "oc#333", "files": []})

    def test_landing_uses_the_bound_db_keys_not_the_stale_file_and_does_not_check(self):
        row = self.keyed()
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("stale file read")):
            out = self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": [row["id"]]})
        notice = self.store.bucket(("event", "phase_check_notice"))[-1]
        self.assertEqual(out["landed"], 1)
        self.assertIn("P16-9", notice["body"])
        self.assertIn("unobserved", notice["body"])
        self.assertNotIn("no home matched", notice["body"])
        self.assertNotIn("real behavior", [r["observation"] for r in self.service.snapshot()["observed"]])

    def test_historical_snapshot_keeps_keys_checks_board_and_changes_at_one_cutoff(self):
        row = self.keyed()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        cutoff = self.log.head()
        phase_cursor = self.service.snapshot()["cursor"]
        self.rule("amend", item_id="P16-9", fields={"board_keys": ["oc#334"]})
        self.rule("check", item_id="P16-9")
        board.record(self.log, self.store, "oc1", self.arc, "add", "oc#334", {"lede": "late"}, owner="oc1")
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("file read")):
            result = ledger.phase_snapshot(self.store, self.arc, upto=cutoff, phase_service=self.service)
        self.assertIsNone(result["error"])
        self.assertEqual(result["source"], {"kind": "db", "version": 2, "cursor": phase_cursor, "cutoff": cutoff})
        self.assertEqual([r["key"] for r in result["entries"]], ["oc#333"])
        self.assertEqual(result["entries"][0]["homes"][0]["item_id"], "P16-9")
        self.assertFalse(result["entries"][0]["homes"][0]["observed"])

    def test_current_capture_freezes_high_water_before_a_later_db_rule(self):
        self.keyed()
        cutoff = self.log.head()
        snapshot = self.service.snapshot
        def mutate_after_sample(cursor=None, **kwargs):
            if kwargs.get("include_board_keys"):
                self.rule("amend", item_id="P16-9", fields={"board_keys": ["oc#334"]})
            return snapshot(cursor, **kwargs)
        with mock.patch.object(self.service, "snapshot", side_effect=mutate_after_sample):
            result = ledger.phase_snapshot(self.store, self.arc, phase_service=self.service)
        self.assertEqual(result["source"]["cutoff"], cutoff)
        self.assertEqual(result["entries"][0]["homes"][0]["item_id"], "P16-9")

    def test_landing_cutoff_is_the_durable_join_not_a_later_phase_check(self):
        row = self.keyed()
        original = ledger.land
        def check_after_land(*args, **kwargs):
            ev = original(*args, **kwargs)
            self.rule("check", item_id="P16-9")
            return ev
        with mock.patch.object(ledger, "land", side_effect=check_after_land):
            self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": [row["id"]]})
        self.assertIn("unobserved", self.store.bucket(("event", "phase_check_notice"))[-1]["body"])

    def test_handoff_freezes_db_version_cursor_and_retry_does_not_read_again(self):
        row = self.keyed()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        manifest = ledger.file_manifest(self.log, self.store, self.arc, "oc1", 1, ["OC"], "n",
                                        phase_service=self.service)
        check = manifest["meta"]["phase_check"]
        self.assertEqual(check["source"]["cutoff"], manifest["meta"]["cursor"])
        self.assertIsNone(check["sha256"])
        self.rule("check", item_id="P16-9")
        with mock.patch.object(self.service, "snapshot", side_effect=AssertionError("late DB read")):
            again = ledger.file_manifest(self.log, self.store, self.arc, "oc1", 1, ["OC"], "n",
                                         phase_service=self.service)
            got = ledger.handoff_doc(self.log, self.store, self.arc, "oc1", 1, "n", self.dir, oc=True)
        self.assertEqual(again["id"], manifest["id"])
        self.assertEqual(again["meta"]["phase_check"], check)
        self.assertIn("unobserved", pathlib.Path(got["doc"]).read_text("utf-8"))

    def window(self, since=None):
        return {"since": self.log.head() if since is None else since, "gen": 1, "basis": "acked handoff"}

    def summary(self, window):
        from room import phase_check
        return phase_check.summary(ledger.phase_snapshot(self.store, self.arc, phase_service=self.service, window=window),
                                   "fixture")

    def test_window_drops_what_landed_before_the_last_handoff(self):
        row = self.keyed()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        self.assertIn("oc#333", self.summary(None))
        self.assertEqual(self.summary(self.window()), "Ledger candidates: 0 since g1")

    def test_window_shows_a_row_authored_before_the_handoff_but_landed_after_it(self):
        row = self.keyed()
        window = self.window()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        self.assertIn("oc#333", self.summary(window))
        self.assertIn("since g1", self.summary(window))

    def test_window_clears_a_key_only_by_a_ledger_mutation_after_its_landing(self):
        row = self.keyed()
        window = self.window(0)
        self.rule("amend", item_id="P16-9", fields={"description": "between authoring and landing"})
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        self.assertIn("oc#333", self.summary(window), "an amend before the landing receipt clears nothing")
        self.rule("amend", item_id="P16-9", fields={"description": "current state"})
        self.assertEqual(self.summary(window), "Ledger candidates: 0 since g1")

    def test_window_reads_a_ruling_the_capped_store_no_longer_holds_and_none_past_its_cutoff(self):
        from room import ledger_tools
        row = self.keyed()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        before = self.log.head()                             # a handoff frozen before any ruling on the landing
        clearing = self.rule("amend", item_id="P16-9", fields={"description": "current state"})["id"]
        after = self.log.head()
        self.rule("amend", item_id="P16-9", fields={"description": "later still"})     # its actor's newest: it stays hot
        capped = Store()
        with mock.patch.multiple(eviction, CAP=1, HYSTERESIS=0), \
                mock.patch("room.steward.is_steward_room", return_value=False):
            eviction.register(capped, self.log)
        db.replay(self.log, capped)
        eviction.settle(capped)
        self.assertNotIn(clearing, capped.events)
        with self.assertRaises(StoreError):
            capped.bucket(("event", "phase_rule"))
        for upto, listed in ((before, ["oc#333"]), (after, []), (None, [])):
            with self.subTest(upto=upto):
                got, want = (ledger.phase_snapshot(store, self.arc, upto=upto, phase_service=self.service,
                                                   window=self.window(0)) for store in (capped, self.store))
                self.assertEqual(got, want)
                self.assertEqual([r["key"] for r in ledger_tools.pending(got)[0]], listed)

    def test_window_keeps_a_nonzero_file_only_count_when_no_entry_is_left(self):
        row = ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"], {"line": "x", "key": "", "files": ["a.py"]})
        window = self.window()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])
        text = self.summary(window)
        self.assertTrue(text.startswith("Ledger candidates: 0 total; 0 shown; 0 omitted since g1"), text)
        self.assertIn("file-only landed rows 1", text)

    # ---- P37-12 (orch#294): `change op=await`, a landing awaiting its live proof -------------------------------------
    def landed(self, sha="abcdef1"):
        """A boot b1, one keyed row landed at `sha`, a boot b2 after it; -> (row, landing, the args of `change op=await`)."""
        boot = lambda bid: db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                                     body=f"daemon boot {bid}", meta={"event": "boot", "boot_id": bid})
        boot("b1")
        row = self.keyed()
        landing = ledger.land(self.log, self.store, "dsk", self.arc, sha, [row["id"]])
        boot("b2")
        return row, landing, {"op": "await", "landing": landing["id"], "sha": sha, "item": "P16-9", "boot": "b2",
                              "observation": "the owner sees the typo refusal", "trigger": "the next live broadcast"}

    def test_await_clears_exactly_the_named_landing_and_a_later_landing_still_blocks(self):
        from room import ledger_tools
        blocking = lambda w: (lambda snap: [r["key"] for r in ledger_tools.pending(snap)[0]])(
            ledger.phase_snapshot(self.store, self.arc, phase_service=self.service, window=w))      # what blocks a retirement
        row, landing, args = self.landed()
        window = self.window(0)
        self.assertEqual(blocking(window), ["oc#333"])
        self.assertEqual(self.room.call("oc1", "change", args)["awaiting"], landing["id"])
        self.assertEqual(blocking(window), [])
        later = ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"], {"line": "more", "key": "oc#333", "files": []})
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef2", [later["id"]])
        self.assertEqual(blocking(window), ["oc#333"], "a later landing on the same key is not the awaited one")

    def test_await_names_the_landing_event_so_a_relanding_of_the_same_row_at_the_same_sha_shows_again(self):
        from room import ledger_tools
        pending = lambda: [r["key"] for r in ledger_tools.pending(ledger.phase_snapshot(
            self.store, self.arc, phase_service=self.service, window=self.window(0)))[0]]
        row, landing, args = self.landed()
        self.room.call("oc1", "change", args)
        self.assertEqual(pending(), [])
        again = ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"]])      # a new landing event, same row and sha
        self.assertNotEqual(again["id"], landing["id"])
        self.assertEqual(pending(), ["oc#333"])

    def test_await_in_a_mixed_item_landing_clears_only_the_named_items_rows(self):
        from room import ledger_tools
        pending = lambda: sorted(r["key"] for r in ledger_tools.pending(ledger.phase_snapshot(
            self.store, self.arc, phase_service=self.service, window=self.window(0)))[0])
        self.rule("add_item", phase_id=16, item_id="P16-10", fields={
            "name": "Other", "description": "d", "acceptance": "a", "board_keys": ["oc#444"]})
        board.record(self.log, self.store, "oc1", self.arc, "add", "oc#444", {"lede": "fixture"}, owner="oc1")
        other = ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"], {"line": "two", "key": "oc#444", "files": []})
        row = self.keyed()
        landing = ledger.land(self.log, self.store, "dsk", self.arc, "abcdef1", [row["id"], other["id"]])
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc, body="daemon boot b2",
                  meta={"event": "boot", "boot_id": "b2"})
        self.assertEqual(pending(), ["oc#333", "oc#444"])
        self.room.call("oc1", "change", {"op": "await", "landing": landing["id"], "sha": "abcdef1", "item": "P16-9", "boot": "b2",
                                         "observation": "the owner sees it", "trigger": "next live run"})
        self.assertEqual(pending(), ["oc#444"], "the other item's row in the same landing stays listed")

    def test_await_refuses_a_landing_that_is_no_longer_the_newest_of_any_of_the_items_rows(self):
        row, landing, args = self.landed()
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef2", [row["id"]])          # a re-landing since
        with self.assertRaisesRegex(mcp.ToolError, "is not the newest landing of any of item P16-9's rows"):
            self.room.call("oc1", "change", args)
        self.assertEqual(list(self.store.bucket(("event", "awaiting_proof"))), [])

    def test_await_with_one_row_relanded_and_one_still_current_clears_the_current_row_only(self):
        from room import ledger_tools
        pending = lambda: sorted(r["key"] for r in ledger_tools.pending(ledger.phase_snapshot(
            self.store, self.arc, phase_service=self.service, window=self.window(0)))[0])
        first, _, _ = self.landed()
        self.rule("amend", item_id="P16-9", fields={"board_keys": ["oc#333", "oc#334"]})
        board.record(self.log, self.store, "oc1", self.arc, "add", "oc#334", {"lede": "fixture"}, owner="oc1")
        second = ledger.record_change(self.log, self.store, "e1", 1, self.arc, ["ENG"], {"line": "two", "key": "oc#334", "files": []})
        landing = ledger.land(self.log, self.store, "dsk", self.arc, "abcdef3", [first["id"], second["id"]])
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc, body="daemon boot b3",
                  meta={"event": "boot", "boot_id": "b3"})
        ledger.land(self.log, self.store, "dsk", self.arc, "abcdef4", [first["id"]])        # only the first row moves on
        self.room.call("oc1", "change", {"op": "await", "landing": landing["id"], "sha": "abcdef3", "item": "P16-9", "boot": "b3",
                                         "observation": "the owner sees it", "trigger": "next live run"})
        self.assertEqual(pending(), ["oc#333"], "the re-landed row shows again; the still-current row is cleared")

    def test_await_is_not_a_check_the_item_stays_open_and_unobserved(self):
        _, _, args = self.landed()
        self.room.call("dsk", "change", args)
        self.assertNotIn("real behavior", [r["observation"] for r in self.service.snapshot()["observed"]])
        self.assertEqual([e for e in self.store.bucket(("event", "phase_rule")) if e["meta"].get("op") == "check"], [])

    def test_await_refuses_by_name_a_landing_sha_item_boot_or_text_it_cannot_prove(self):
        self.rule("add_item", phase_id=16, item_id="P16-10", fields={
            "name": "Other", "description": "d", "acceptance": "a", "board_keys": ["oc#444"]})
        _, landing, args = self.landed()
        cases = (({"landing": "room:9999"}, "is not a landing of this arc"),
                 ({"sha": "abcdef2"}, "is not the sha of"),
                 ({"item": "P99-9"}, "unknown item"),
                 ({"item": "P16-10"}, "holds none of the landed rows' keys"),
                 ({"boot": "b9"}, "is not a recorded boot"),
                 ({"boot": "b1"}, "is not newer than"),
                 ({"observation": " "}, "observation is empty"),
                 ({"trigger": ""}, "trigger is empty"),
                 ({"extra": 1}, "does not take"))
        for over, word in cases:
            with self.subTest(over=over), self.assertRaisesRegex(mcp.ToolError, word):
                self.room.call("oc1", "change", dict(args, **over))
        with self.assertRaisesRegex(mcp.ToolError, "only an OC or DESK holder"):
            self.room.call("e1", "change", args)
        self.rule("check", item_id="P16-9")
        with self.assertRaisesRegex(mcp.ToolError, "is not open"):
            self.room.call("oc1", "change", args)
        self.assertEqual(list(self.store.bucket(("event", "awaiting_proof"))), [])      # nothing was recorded by any refusal

    def test_window_start_prefers_the_acked_handoff_over_a_later_unacked_manifest(self):
        for g in (1, 2):
            ledger.file_manifest(self.log, self.store, self.arc, "oc1", g, ["OC"], "n", phase_service=self.service)
            if g == 1:
                db.record(self.log, self.store, frm="room", to=["oc1"], kind="system", arc=self.arc, body="acked",
                          meta={"event": "request_acked", "chair": "oc1", "kind": "handoff", "generation": 1})
        first = ledger.manifest_of(self.store, "oc1", 1)["meta"]["cursor"]
        self.assertEqual(ledger.window_start(self.store, "oc1", 3),
                         {"since": first, "gen": 1, "basis": "acked handoff"})
        self.assertEqual(ledger.window_start(self.store, "oc1", 1), {"since": 0, "gen": None, "basis": "log start"})
        self.assertEqual(ledger.window_start(self.store, "oc9", 3)["basis"], "log start")

    def test_window_start_falls_back_to_the_earlier_generation_manifest(self):
        ledger.file_manifest(self.log, self.store, self.arc, "oc1", 1, ["OC"], "n", phase_service=self.service)
        got = ledger.window_start(self.store, "oc1", 2)
        self.assertEqual((got["gen"], got["basis"]), (1, "earlier-generation manifest"))

    def test_missing_unimported_and_wrong_arc_are_unavailable_without_file_fallback(self):
        other = phases.Ledger(self.log, self.store, "OTHER", self.dir)
        unimported = phases.Ledger(db.Log(self.dir / "empty.db"), self.store, self.arc, self.dir)
        self.addCleanup(unimported.log.close)
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("stale fallback")):
            for service in (None, other, unimported):
                with self.subTest(service=service):
                    result = ledger.phase_snapshot(self.store, self.arc, phase_service=service)
                    self.assertTrue(result["error"])
                    self.assertEqual(result["entries"], [])
            self.room.phase_ledger = other
            row = self.keyed()
            out = self.room.call("dsk", "change", {"op": "land", "sha": "abcdef1", "rows": [row["id"]]})
        self.assertEqual(out["landed"], 1)
        self.assertIn("unavailable", self.store.bucket(("event", "phase_check_notice"))[-1]["body"])

    def test_file_service_uses_its_local_path_and_preserves_raw_hash(self):
        local = self.dir / "other_phases.json"
        raw = b'{"phases": [], "observed": []}'
        local.write_bytes(raw)
        service = phases.FileLedger(self.store, self.arc, self.dir, "other_project", local)
        with mock.patch.object(config, "PHASES", self.dir / "missing.json"):
            result = ledger.phase_snapshot(self.store, self.arc, upto=self.log.head(), phase_service=service)
        self.assertIsNone(result["error"])
        self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest())


class Timing(unittest.TestCase):
    def test_one_render_at_real_size(self):
        """oc room:41417: time one render at about the room's size and log it. TRIGGER for a persisted projection: a
        measured render over 1 s."""
        store = Store()
        for n in range(1, 48_001):
            store.upsert_event({"id": f"room:{n}", "ts": "2026-09-26T13:00:00Z", "arc": ARC, "from": "cc7",
                                "to": ["oc"], "kind": "say", "subject": "", "body": f"m{n}", "refs": [], "meta": {},
                                "source": {"type": "room", "rowid": n}})
        t = time.perf_counter()
        ledger.render(ledger.project(store, ARC, own=("oc", 1)), "oc", 1, "n")
        ms = (time.perf_counter() - t) * 1000
        print(f"\n[oc#96] one render over 48,000 events: {ms:.0f} ms")
        self.assertLess(ms, 5000, "far past the 1 s trigger: a persisted projection is due")


if __name__ == "__main__":
    unittest.main()
