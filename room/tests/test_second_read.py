"""P23-6A: the Steward's second read (room/second_read.py, its mcp tool and fence, bridge.unread's filter, ledger.seat_slice).

Unit: Reads on a temp record with every effect faked. Real spawn: test_occupancy's Rig (a real Occupancy, Room and log on the
fake Codex app-server) with its chair x1 standing in as the reviewer seat, so arrival, inbox, batches and the stop are the
room's own. Nothing here touches live state.

    python -m unittest room.tests.test_second_read
"""
import json
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import bridge, db, jsonstore, ledger, mcp, roomconfig, second_read, steward
from room.occupancy import Principal
from room.store import Store
from room.tests.test_occupancy import ARC, Rig
from room.tests.test_codex import wait_for

SECRET = "PRIMARY-VIEW-7f3e"              # the primary's why: it must never reach the reviewer before the reveal
TOML = (f'[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "{ARC}"\n'
        f'[chairs.x1]\nvendor = "codex"\nroles = ["REV"]\narc = "{ARC}"\n'
        f'[chairs.e1]\nvendor = "claude"\nroles = ["ENG"]\narc = "{ARC}"\n')


def Ref(generation, session):
    return types.SimpleNamespace(generation=generation, session_id=session)


def args(**over):
    base = {"question": "Should the room grant X?", "options": ["grant", "refuse"],
            "evidence": [{"source": "room:1", "text": "X asked twice"}],
            "conclusion": {"option": "grant", "why": SECRET, "flag_jake": False}}
    return {**base, **over}


class Fake:
    """The room around Reads: its log, the seat lifecycle and the occupant refs."""

    def __init__(self):
        self.refs, self.gen, self.busy = {"oc": Ref(7, "oc-s7")}, {"revw": 3}, []
        self.posts, self.calls, self.fail_start, self.fail_stop, self.echo = [], [], None, None, None

    def post(self, to, kind, body, meta):
        ev = {"id": f"room:{len(self.posts) + 1}", "from": "room", "to": to, "kind": kind, "body": body, "meta": meta}
        self.posts.append(ev)
        return ev

    def lifecycle(self, by, op, req):
        self.calls.append((by, op, dict(req)))
        if op == "start":
            if self.fail_start:
                raise self.fail_start
            g = self.gen["revw"] = self.gen["revw"] + 1
            self.refs["revw"] = Ref(g, f"rv-s{g}")
            return self.echo or {"op": "start", "seat": "revw", "generation": g,
                                 "spawn": {"generation": g, "session_id": f"rv-s{g}", "model": "claude-opus-5-5[1m]"}}
        if self.fail_stop:
            raise self.fail_stop
        self.refs.pop("revw", None)
        return {"stopping": req["generation"]}


class Unit(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "state" / second_read.FILE
        self.f = Fake()
        self.addCleanup(second_read._fence.clear)
        self.reads = self.make()

    def make(self):
        f = self.f
        return second_read.Reads(self.path, f.post, f.lifecycle, f.refs.get, lambda chair: list(f.busy),
                                 lambda chair: f.gen[chair], lambda: ["oc"], defer=lambda fn: fn())

    def open(self, **over):
        return self.reads.start("oc", 7, args(**over))

    def answer(self, **over):
        return self.reads.answer("revw", self.f.gen["revw"], {"option": "grant", "why": "it was asked twice", **over})

    def record(self):
        return next(iter(jsonstore.load(self.path)["reads"].values()))

    def said(self, to=None, event=None):
        return [p for p in self.f.posts if (to is None or p["to"] == [to]) and (event is None or p["meta"].get("event") == event)]

    def refused(self, status, word, fn, *a):
        with self.assertRaises(second_read.ReadError) as cm:
            fn(*a)
        self.assertEqual(cm.exception.status, status, cm.exception.detail)
        self.assertIn(word, cm.exception.detail)

    def text_before_reveal(self):
        """Everything the room logged or handed out before the reveal, as one string."""
        return json.dumps([p for p in self.f.posts if p["meta"].get("event") not in ("second_read_reveal", "second_read_jake")])

    # ---- start ----------------------------------------------------------------------------------------------------------
    def test_a_malformed_start_is_refused_by_name_before_anything_is_written_or_started(self):
        for over, word in (({"options": ["only"]}, "2 to 5"), ({"options": ["a", "A"]}, "distinct"),
                           ({"options": ["grant", "None"]}, "never an option"), ({"evidence": []}, "evidence"),
                           ({"evidence": [{"source": "s"}]}, "{source, text}"), ({"question": " "}, "question"),
                           ({"conclusion": {"option": "maybe", "why": "w"}}, "one of the options"),
                           ({"conclusion": {"option": "grant", "why": ""}}, "why"),
                           ({"conclusion": {"option": "grant", "why": "w", "extra": 1}}, "conclusion is"),
                           ({"to_jake": "yes"}, "true or false"), ({"question": "q" * 1025}, "over its 1024")):
            with self.subTest(over=over):
                self.refused(400, word, lambda: self.open(**over))
        self.assertEqual((self.f.calls, self.f.posts, self.path.exists()), ([], [], False))

    def test_start_seals_the_primarys_pick_binds_a_new_reviewer_and_fences_it(self):
        out = self.open()
        rec = self.record()
        self.assertEqual((out["state"], rec["state"]), ("open", "open"))
        self.assertEqual(rec["opener"], {"chair": "oc", "generation": 7, "session": "oc-s7"})
        self.assertEqual(rec["reviewer"], {"chair": "revw", "generation": 4, "session": "rv-s4", "model": "claude-opus-5-5[1m]"})
        self.assertEqual(self.f.calls, [("oc", "start", {"name": "revw"})], "the OC's own seat power, the seat by name only")
        [opened] = self.said(event="second_read_open")
        self.assertEqual(opened["meta"]["conclusion_sha"], second_read._sha(rec["conclusion"]))
        self.assertNotIn(SECRET, self.text_before_reveal(), "the sealed why is in no event before the reveal")
        [wake] = self.said("revw", "second_read_wake")
        self.assertEqual(wake["body"], second_read.WAKE)
        self.assertEqual(second_read.withheld("revw"), wake["id"])
        self.assertTrue(second_read.fenced("revw"))
        self.assertFalse(second_read.fenced("oc"))
        packet = self.reads.packet("revw", 4, {})
        self.assertEqual(set(packet), {"read", "question", "options", "evidence", "packet_sha"})
        self.assertNotIn(SECRET, json.dumps(packet))

    def test_one_read_at_a_time(self):
        self.open()
        self.refused(409, "one read at a time", self.open)
        self.assertEqual(len([c for c in self.f.calls if c[1] == "start"]), 1)

    def test_a_reviewer_that_is_not_vacant_is_never_adopted_or_stopped(self):
        self.f.busy = ["it has a current occupant", "a stop of it is not settled"]
        self.refused(409, "never one already running", self.open)
        self.assertEqual((self.f.calls, self.f.posts, self.path.exists()), ([], [], False))

    def test_a_start_that_fails_is_not_started_named_and_never_retried(self):
        self.f.fail_start = RuntimeError("no server origin yet")
        self.refused(409, "not started", self.open)
        self.assertEqual((self.record()["state"], second_read.fenced("revw")), ("not started", False))
        self.assertEqual(len(self.f.calls), 1)
        self.f.fail_start = None
        self.open()                                          # a new request is a new read with its own id
        self.assertEqual(len(jsonstore.load(self.path)["reads"]), 2)

    def test_an_echo_that_names_no_new_generation_is_unbound_stays_fenced_and_cancel_cleans_it_up_stopping_nothing(self):
        self.f.echo = {"generation": 3, "spawn": {"generation": 3, "session_id": "rv-s3"}}
        self.refused(409, "unbound", self.open)
        self.assertEqual(self.record()["state"], "unbound")
        self.assertEqual(second_read.withheld("revw"), "", "unbound: no mail, not even a wake")
        out = self.reads.cancel("oc", 7, {})
        self.assertEqual((out["state"], out["stopped"]), ("unbound", None))
        self.assertIn("nothing was stopped", out["note"])
        self.assertFalse(second_read.fenced("revw"))
        self.assertEqual([c for c in self.f.calls if c[1] == "stop"], [])

    # ---- packet and answer ----------------------------------------------------------------------------------------------
    def test_only_the_bound_reviewer_generation_reads_and_answers_once(self):
        self.open()
        self.refused(403, "only the reviewer seat", self.reads.packet, "oc", 7, {})
        self.refused(409, "bound to revw generation 4", self.reads.packet, "revw", 5, {})
        self.answer()
        self.refused(409, "no read is open", self.answer)

    def test_a_reviewer_whose_session_changed_voids_the_read_and_reads_nothing(self):
        self.open()
        self.f.refs["revw"] = Ref(4, "someone-else")
        self.refused(409, "no read is open", self.reads.packet, "revw", 4, {})
        rec = self.record()
        self.assertEqual(rec["state"], "void")
        self.assertIn("reviewer's bound generation or session", rec["why"])
        self.assertFalse(second_read.fenced("revw"))
        self.assertNotIn(SECRET, self.text_before_reveal())

    def test_answer_validation(self):
        self.open()
        for over, word in (({"option": "maybe"}, "or 'none'"), ({"option": "none"}, "alternate"),
                           ({"alternate": "x"}, "with option 'none' only"), ({"why": ""}, "why"), ({"flag_jake": 1}, "true or false")):
            with self.subTest(over=over):
                self.refused(400, word, lambda: self.answer(**over))
        self.assertEqual(self.record()["state"], "open")

    # ---- the reveal -----------------------------------------------------------------------------------------------------
    def test_a_same_pick_goes_to_the_oc_only_and_keeps_both_whys(self):
        self.open()
        out = self.answer(why="I'd grant it, but only because the cost is nil; the stated reason is wrong")
        self.assertEqual((out["outcome"], out["to_jake"], out["flags"]), (second_read.SAME, False, []))
        [reveal] = self.said("oc", "second_read_reveal")
        self.assertIn(SECRET, reveal["body"])
        self.assertIn("the stated reason is wrong", reveal["body"])
        self.assertIn("A same pick is not agreement", reveal["body"])
        self.assertIn("matches its sha256", reveal["body"])
        self.assertEqual(self.said("jake"), [])

    def test_the_owner_gets_both_on_a_different_pick_either_flag_or_to_the_owner(self):
        cases = (({}, {"option": "refuse"}, []), ({"conclusion": {"option": "grant", "why": SECRET, "flag_jake": True}}, {}, ["primary"]),
                 ({}, {"flag_jake": True}, ["reviewer"]), ({"to_jake": True}, {}, []))
        for start, ans, flags in cases:
            with self.subTest(start=start, ans=ans):
                self.f.posts.clear()
                self.open(**start)
                out = self.answer(**ans)
                self.assertTrue(out["to_jake"])
                self.assertEqual(out["flags"], flags)
                [card] = self.said("jake", "second_read_jake")
                self.assertIn(SECRET, card["body"])
                self.assertIn("best-effort commitment", card["body"])
                self.assertNotIn("conclusion", card["meta"], "the card's meta carries the read, not the sealed record")

    def test_a_none_pick_names_its_alternate(self):
        self.open()
        self.answer(option="none", alternate="grant it for one week only")
        self.assertIn("none, alternate: grant it for one week only", self.said("jake")[0]["body"])

    def test_the_stop_names_exactly_the_answering_generation_with_force_and_lifts_the_fence(self):
        self.open()
        self.answer()
        self.assertEqual(self.f.calls[-1], ("oc", "stop", {"name": "revw", "generation": 4, "force": True}))
        rec = self.record()
        self.assertEqual((rec["state"], rec["steps"]), ("closed", {"reveal": "done", "stop": "requested"}))
        self.assertFalse(second_read.fenced("revw"))

    def test_a_failed_stop_is_said_the_answer_stands_and_nothing_is_retried(self):
        self.open()
        self.f.fail_stop = RuntimeError("pane did not exit")
        self.assertEqual(self.answer()["outcome"], second_read.SAME)
        rec = self.record()
        self.assertTrue(rec["steps"]["stop"].startswith("failed: pane did not exit"))
        self.assertEqual(rec["state"], "closed")
        self.assertEqual(len(self.said("oc", "second_read_stop_failed")), 1)
        self.assertEqual(len(self.said("oc", "second_read_reveal")), 1)

    def test_a_failed_reveal_is_recorded_and_the_stop_still_runs(self):
        self.open()
        real = self.f.post

        def post(to, kind, body, meta):
            if meta.get("event") == "second_read_reveal":
                raise OSError("disk full")
            return real(to, kind, body, meta)
        self.f.post = post
        self.reads.post = post
        out = self.answer(option="refuse")
        self.assertEqual(out["failed"], ["reveal"])
        rec = self.record()
        self.assertEqual((rec["steps"]["jake"], rec["steps"]["stop"]), ("done", "requested"))

    # ---- cancel, handoff, restart ---------------------------------------------------------------------------------------
    def test_cancel_stops_only_the_bound_generation(self):
        self.open()
        out = self.reads.cancel("oc", 7, {})
        self.assertEqual((out["state"], out["stopped"]), ("cancelled", 4))
        self.assertEqual(self.f.calls[-1], ("oc", "stop", {"name": "revw", "generation": 4, "force": True}))
        self.open()
        self.f.refs["revw"] = Ref(9, "someone-else")             # not the bound occupant any more
        out = self.reads.cancel("oc", 7, {})
        self.assertEqual((out["state"], out["stopped"]), ("void", None))
        self.assertEqual(len([c for c in self.f.calls if c[1] == "stop"]), 1)

    def test_an_oc_handoff_before_the_packet_voids_the_read_and_the_successor_cleans_up_only_the_bound_reviewer(self):
        self.open()
        self.f.refs["oc"] = Ref(8, "oc-s8")                      # the opening OC handed off
        self.refused(409, "no read is open", self.reads.packet, "revw", 4, {})
        self.assertEqual(self.record()["state"], "void")
        self.assertNotIn(SECRET, self.text_before_reveal())
        out = self.reads.cancel("oc", 8, {})
        self.assertEqual(out["stopped"], 4)
        self.assertEqual(self.f.calls[-1], ("oc", "stop", {"name": "revw", "generation": 4, "force": True}))
        self.refused(409, "no read is active", self.reads.cancel, "oc", 8, {})

    def test_an_oc_handoff_during_the_answer_keeps_the_answer_as_history_and_compares_nothing(self):
        self.open()
        real = self.reads._save

        def save(rec):
            real(rec)
            if rec["state"] == "answered":
                self.f.refs["oc"] = Ref(8, "oc-s8")
        self.reads._save = save
        out = self.answer(option="refuse")
        self.assertEqual(out["state"], "void")
        rec = self.record()
        self.assertEqual((rec["state"], rec["answer"]["option"], rec["outcome"]), ("void", "refuse", None))
        self.assertEqual((self.said("oc", "second_read_reveal"), self.said("jake")), ([], []))
        self.assertEqual([c for c in self.f.calls if c[1] == "stop"], [], "a void read takes no action; cleanup is cancel's")

    def test_an_oc_handoff_after_the_saved_answer_changes_nothing(self):
        self.open()
        self.answer()
        before = (self.record(), list(self.f.posts), list(self.f.calls))
        self.f.refs["oc"] = Ref(8, "oc-s8")
        self.refused(409, "no read is active", self.reads.cancel, "oc", 8, {})
        self.make()
        self.assertEqual((self.record(), self.f.posts, self.f.calls), before)

    def test_a_restart_voids_an_open_read_and_cancel_then_stops_its_still_running_reviewer(self):
        self.open()
        second_read._set_fence(None)                             # a new process: nothing is published yet
        self.reads = self.make()
        rec = self.record()
        self.assertEqual((rec["state"], rec["why"]), ("void", "the daemon restarted while it was open"))
        [void] = self.said("oc", "second_read_void")
        self.assertIn("op=cancel stops exactly it", void["body"])
        self.assertNotIn(SECRET, self.text_before_reveal())
        self.assertEqual(self.reads.cancel("oc", 7, {})["stopped"], 4)

    def test_a_restart_mid_reveal_is_incomplete_and_never_retried(self):
        self.open()
        rec = self.record()
        rec.update(state="answered", answer={"option": "grant", "alternate": None, "why": "w", "flag_jake": False},
                   steps={"reveal": "attempting"})
        jsonstore.write_atomic(self.path, {"reads": {rec["id"]: rec}})
        posts = len(self.f.posts)
        self.reads = self.make()
        self.assertEqual(self.record()["state"], "incomplete")
        self.assertEqual([p["meta"]["event"] for p in self.f.posts[posts:]], ["second_read_incomplete"])

    def test_an_incomplete_read_names_its_reviewer_and_cancel_stops_exactly_that_generation_once(self):
        self.open()
        rec = self.record()
        rec.update(state="answered", answer={"option": "grant", "alternate": None, "why": "w", "flag_jake": False},
                   steps={"reveal": "done", "stop": "attempting"})
        jsonstore.write_atomic(self.path, {"reads": {rec["id"]: rec}})
        self.reads = self.make()
        [note] = self.said("oc", "second_read_incomplete")
        self.assertIn("revw generation 4", note["body"])
        self.assertIn("op=cancel", note["body"])
        self.assertEqual([c for c in self.f.calls if c[1] == "stop"], [], "a restart never re-stops by itself")
        out = self.reads.cancel("oc", 7, {})
        self.assertEqual((out["state"], out["stopped"]), ("incomplete", 4))
        self.assertEqual(self.f.calls[-1], ("oc", "stop", {"name": "revw", "generation": 4, "force": True}))
        self.refused(409, "no read is active", self.reads.cancel, "oc", 7, {})

    def test_a_cancel_of_an_incomplete_read_whose_reviewer_is_gone_stops_nothing(self):
        self.open()
        rec = self.record()
        rec.update(state="incomplete", steps={"reveal": "attempting"})
        jsonstore.write_atomic(self.path, {"reads": {rec["id"]: rec}})
        self.f.refs["revw"] = Ref(9, "someone-else")
        self.assertEqual(self.reads.cancel("oc", 7, {})["stopped"], None)
        self.assertEqual([c for c in self.f.calls if c[1] == "stop"], [])

    def test_redaction_cuts_prefixed_secrets_plain_and_quoted_and_keeps_shas_and_long_names(self):
        sha, name = "4d09da3" + "e" * 33, "test_claude_wake_crosses_occupancy_and_real_shim_once"
        quoted = '{"token": "abc123", "api_key": "k-9"}'
        self.open(question=f"Is {sha} fine? token=hunter2", options=[name, f"refuse {sha}"], conclusion={
            "option": f"  {name} ", "why": f"{sha} {name} Bearer abc.def", "flag_jake": False},
            evidence=[{"source": "room:1", "text": f"{quoted} and {sha}"}])
        rec = self.record()
        self.assertEqual(rec["question"], f"Is {sha} fine? token=[redacted]")
        self.assertEqual(rec["options"], [name, f"refuse {sha}"])
        self.assertEqual(rec["conclusion"]["option"], name)
        self.assertEqual(rec["conclusion"]["why"], f"{sha} {name} Bearer [redacted]")
        text = rec["evidence"][0]["text"]
        self.assertIn(sha, text)
        for leaked in ("abc123", "k-9", "hunter2"):
            self.assertNotIn(leaked, json.dumps(rec))

    def test_a_pick_that_is_not_a_string_is_refused_by_name(self):
        self.refused(400, "option", lambda: self.open(conclusion={"option": 3, "why": "w"}))
        self.refused(400, "option", lambda: self.open(conclusion={"why": "w"}))


class Tool(unittest.TestCase):
    """The mcp tool's admission and the room-tool fence."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store, self.log = Store(), db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        chairs = mcp.Chairs(pathlib.Path(tmp.name) / "chair_tokens.json")
        chairs.mint("oc")                  # P49-40: the release bridge is off, so mail goes only to chairs the room has
        self.room = mcp.Room(self.store, self.log, ARC, chairs=chairs)
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        self.addCleanup(second_read._fence.clear)
        patch = mock.patch.object(steward, "is_steward_room", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.room.reads = mock.Mock()

    def test_start_and_cancel_are_the_current_ocs_and_packet_and_answer_go_to_reads(self):
        with self.assertRaisesRegex(mcp.ToolError, "current OC holder"):
            self.room.call("e1", "second_read", {"op": "start"})
        with self.assertRaisesRegex(mcp.ToolError, "op start takes"):
            self.room.call("oc", "second_read", {"op": "start", "option": "x"})
        self.room.call("x1", "second_read", {"op": "packet"})
        self.room.reads.packet.assert_called_once_with("x1", None, {})
        self.room.reads.answer.side_effect = second_read.ReadError(409, "no read is open for you")
        with self.assertRaisesRegex(mcp.ToolError, "second_read: no read is open"):
            self.room.call("x1", "second_read", {"op": "answer", "option": "a", "why": "w"})

    def test_no_other_room_has_the_tool(self):
        with mock.patch.object(steward, "is_steward_room", return_value=False):
            for op in ("start", "packet"):
                with self.subTest(op=op), self.assertRaisesRegex(mcp.ToolError, "Steward room"):
                    self.room.call("oc" if op == "start" else "x1", "second_read", {"op": op})

    def test_a_fenced_reviewer_keeps_say_inbox_and_second_read_and_nothing_else(self):
        second_read._fence["x1"] = ""
        for name, body in (("log", {}), ("rows", {}), ("board", {"op": "show"}), ("note", {"ruling": "r", "none": True})):
            with self.subTest(name=name), self.assertRaisesRegex(mcp.ToolError, "a second read is open for you"):
                self.room.call("x1", name, body)
        self.room.call("x1", "inbox", {})
        self.room.call("x1", "say", {"to": "oc", "body": "booted"})
        self.room.call("x1", "second_read", {"op": "packet"})
        self.room.call("e1", "log", {})                           # the control: another chair is unfenced
        second_read._fence.clear()
        self.room.call("x1", "log", {})


class RealSpawn(Rig):
    """x1, a real occupant on the fake app-server, as the Steward's reviewer: arrival, mail, batches and the stop are the room's."""

    def setUp(self):
        super().setUp()
        was = roomconfig.freeze(roomconfig.parse(TOML))
        self.addCleanup(roomconfig.freeze, was)
        for patch in (mock.patch.object(steward, "is_steward_room", return_value=True), mock.patch.object(steward, "REVIEWER", "x1"),
                      mock.patch.object(second_read, "REVIEWER", "x1")):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(second_read._fence.clear)
        self.origin = "http://127.0.0.1:1"

        def lifecycle(by, op, req):
            if op == "start":
                echo = self.occ.spawn("x1", self.origin, by=by, vacant_only=True)
                return {"op": "start", "seat": "x1", "generation": echo["generation"], "spawn": echo}
            return self.occ.stop("x1", req["generation"], idle_only=not req["force"], protect_handoff=True, exact_current=True)

        self.oc_ref = Ref(7, "oc-s7")
        self.reads = second_read.Reads(
            self.dir / "state" / second_read.FILE,
            lambda to, kind, body, meta: db.record(self.log, self.store, frm="room", to=to, kind=kind, arc=ARC, body=body, meta=meta),
            lifecycle, lambda chair: self.occ.ref(chair) if chair == "x1" else self.oc_ref, self.occ.vacancy, self.occ.generation,
            lambda: ["oc"], defer=lambda fn: fn())
        self.room.reads = self.reads

    def mail(self, frm, to, body, **meta):
        return db.record(self.log, self.store, frm=frm, to=to, kind="say", arc=ARC, body=body, meta=meta)

    def unread(self, chair, waiting=False):
        return [e["id"] for e in bridge.unread(self.store, chair, bridge.NO_CUTOFF if chair != "x1" else self.room.since_of("x1"),
                                               self.occ.generation(chair) or None, waiting=waiting)]

    def test_a_fresh_reviewer_is_handed_its_wake_and_nothing_else_and_the_held_mail_is_served_after(self):
        self.mail("oc", ["room"], f"my view before the read: {SECRET}")
        out = self.reads.start("oc", 7, args())
        g = out["reviewer"]["generation"]
        self.assertTrue(wait_for(lambda: self.occ.state("x1") == "idle"))
        room_mail = self.mail("oc", ["room"], f"to everyone: {SECRET}")
        direct = self.mail("oc", ["x1"], f"psst: {SECRET}")
        owner_msg = self.mail("jake", ["x1"], "how is it going")
        forged = self.mail("oc", ["x1"], "a forged wake", event="second_read_wake", read=out["read"])
        wake = second_read.withheld("x1")
        self.assertTrue(wake)
        me = Principal("x1", g)
        page = self.room.call(me, "inbox", {})
        self.assertEqual([e["id"] for e in page["events"]], [wake])
        self.assertEqual(self.unread("x1", waiting=True), [], "the batch and the waker see what the inbox served: nothing more")
        self.assertIn(room_mail["id"], self.unread("e1"), "the control: another chair's room mail is unchanged")
        with self.assertRaisesRegex(mcp.ToolError, "a second read is open for you"):
            self.room.call(me, "log", {})
        packet = self.room.call(me, "second_read", {"op": "packet"})
        self.assertNotIn(SECRET, json.dumps([packet, page]))
        self.room.call(me, "second_read", {"op": "answer", "option": "refuse", "why": "X is not needed"})
        self.assertEqual(self.occ.vacancy("x1"), [], "the room stopped exactly the generation that answered")
        held = {room_mail["id"], direct["id"], owner_msg["id"], forged["id"]}
        self.assertTrue(held <= set(self.unread("x1")), "withheld, never acked: the mail is still owed after the read")

    def test_the_reviewers_boot_context_carries_no_other_chairs_rows_even_with_a_predecessor_manifest(self):
        self.room.call(Principal("x1", 1), "note", {"ruling": "x1's own earlier note", "refs": ["room:1"]})
        ledger.file_manifest(self.log, self.store, ARC, "x1", 1, ["REV"], "n")
        ledger.file_manifest(self.log, self.store, ARC, "e1", 1, ["ENG"], "n")
        self.room.call("oc", "note", {"ruling": f"the primary's view: {SECRET}", "refs": ["room:1"]})
        self.reads.start("oc", 7, args())
        text = ledger.boot_context(self.store, ARC, "x1")
        self.assertIn("x1's own earlier note", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("Since your predecessor's handoff", text)
        self.assertIn(SECRET, ledger.boot_context(self.store, ARC, "e1"), "the control: an ENG successor still catches up")


if __name__ == "__main__":
    unittest.main()
