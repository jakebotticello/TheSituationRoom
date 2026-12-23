"""The activity stream and the owner's Stop (oc room:5088/5100): the Claude tailer over a temp transcript, the Codex feed, the
OC chair's final response to the Conversation, GET /api/activity, POST /api/chair/interrupt and the Claude pane's
interrupt. No live chair, pane or daemon is touched.

    python -m unittest room.tests.test_activity
"""
import ast
import json
import pathlib
import queue
import tempfile
import threading
import types
import unittest
import urllib.error
from unittest import mock
import urllib.request

from room import activity, config, db, mcp, roles, roomconfig
from room.tests import ny_clock
from room.adapter import AdapterError, ClaudeAdapter
from room.occupancy import Occupancy, OccupantRef, Principal, Refused, Stale
from room.seating import Seating
from room.server import make_server
from room.store import Store

ARC = "T_arc"


def user(text):
    return {"type": "user", "timestamp": "t", "message": {"role": "user", "content": text}}


def said(*blocks, ts="t"):
    return {"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": list(blocks)}}


def text(s):
    return {"type": "text", "text": s}


def tool(name, **args):
    return {"type": "tool_use", "id": "tu", "name": name, "input": args}


def result(s, error=False):
    return {"type": "user", "timestamp": "t", "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "tu", "content": s, "is_error": error}]}}


END = {"type": "system", "subtype": "turn_duration", "timestamp": "t"}


def setUpModule():
    ny_clock.pin()          # the spawned_at fixtures are New York stamps (P49-23)


class ClaudeRow:
    vendor = "claude"

    def __init__(self, path):
        self.path = path

    def transcript_of(self, row, store):
        return str(self.path)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.path = self.dir / "s.jsonl"
        self.path.write_text("", encoding="utf-8")
        self.store = Store()
        self.store.set_roster([{"origin": "room", "chair": "oc", "session_id": "s", "state": "busy", "generation": 4}])
        self.ended = []
        self.act = activity.Activity(self.store, {"oc": ClaudeRow(self.path)},
                                     lambda *a: self.ended.append(a))

    def write(self, *lines, partial=b""):
        with open(self.path, "ab") as fh:
            for d in lines:
                fh.write((json.dumps(d) + "\n").encode("utf-8"))
            fh.write(partial)

    def items(self, chair=None):
        return [(i["kind"], i["body"]) for i in self.act.since(0, chair)["items"]]


class Claude(Base):
    def test_text_tool_calls_and_results_stream_and_thinking_does_not(self):
        self.act.pass_()                                         # it starts looking at an empty file
        self.write(user("fix the bug"),
                   said({"type": "thinking", "thinking": "secret"}, text("Looking."), tool("Bash", command="git status")),
                   result("On branch main"), said(tool("Read", file_path="C:/x/y.py")), result("boom", error=True),
                   said(text("Done: fixed.")), END)
        self.act.pass_()
        self.assertEqual(self.items(), [("text", "Looking."), ("tool", "Bash git status"), ("result", "ok: On branch main"),
                                        ("tool", "Read C:/x/y.py"), ("result", "error: boom"), ("text", "Done: fixed.")])
        item = self.act.since(0)["items"][0]
        self.assertEqual((item["chair"], item["generation"], item["turn"], item["ts"]), ("oc", 4, 1, "t"))
        self.assertEqual(self.ended, [("oc", 4, 1, "Done: fixed.")], "the turn's LAST text block, once")

    def test_a_turn_with_no_text_posts_nothing(self):
        self.act.pass_()
        self.write(user("go"), said(tool("Bash", command="ls")), result("a"), END)
        self.act.pass_()
        self.assertEqual(self.ended, [])

    def test_what_was_there_before_it_looked_fills_the_ring_but_is_never_posted(self):
        self.write(user("old"), said(text("old answer")), END)
        self.act.pass_()                                         # a restart, or a resume: the tail is read quietly
        self.assertEqual(self.items(), [("text", "old answer")])
        self.assertEqual(self.ended, [])
        self.write(user("new"), said(text("new answer")), END)
        self.act.pass_()
        self.assertEqual(self.ended, [("oc", 4, 2, "new answer")])

    def test_a_line_split_across_passes_is_read_once_whole(self):
        self.act.pass_()
        line = json.dumps(said(text("half and half"))).encode()
        self.write(user("go"), partial=line[:20])
        self.act.pass_()
        self.assertEqual(self.items(), [])
        with open(self.path, "ab") as fh:
            fh.write(line[20:] + b"\n")
        self.act.pass_()
        self.assertEqual(self.items(), [("text", "half and half")])

    def test_a_subagent_and_an_interrupt_marker_are_not_the_chairs_turns(self):
        self.act.pass_()
        self.write(user("go"), dict(said(text("sub")), isSidechain=True), said(text("mine")),
                   user("[Request interrupted by user]"), END)
        self.act.pass_()
        self.assertEqual(self.items(), [("text", "mine")])
        self.assertEqual(self.ended, [("oc", 4, 1, "mine")])

    # P54-3c: every finished turn's elapsed time reaches on_turn_time, from the transcript's own turn_duration line.
    def timed(self):
        self.times = []
        self.act = activity.Activity(self.store, {"oc": ClaudeRow(self.path)}, lambda *a: self.ended.append(a),
                                     on_turn_time=lambda *a: self.times.append(a))

    def test_a_live_turn_duration_reports_its_elapsed_time_text_or_not(self):
        self.timed()
        self.act.pass_()
        self.write(user("go"), said(tool("Bash", command="ls")), result("a"),
                   dict(END, durationMs=2500, timestamp="T1", uuid="u1"),                                          # no text
                   user("again"), said(text("done")), dict(END, durationMs=100, timestamp="T2", uuid="u2"))
        self.act.pass_()
        # the line's own time and uuid, and the session it was read under, are the turn's identity
        self.assertEqual(self.times, [("oc", 4, 1, 2500, "T1", "u1", "s"), ("oc", 4, 2, 100, "T2", "u2", "s")])
        self.assertEqual(self.ended, [("oc", 4, 2, "done")], "the text path is as before")

    def test_a_turn_already_in_the_file_when_it_looked_and_a_subagent_or_missing_duration_report_nothing(self):
        self.timed()
        self.write(user("old"), said(text("old answer")), dict(END, durationMs=999))
        self.act.pass_()                                         # a restart or resume: read quietly, the red control for replay
        self.assertEqual(self.times, [])
        self.write(user("go"), dict(END, durationMs=7, isSidechain=True), said(text("mine")), END)     # a subagent's; no figure
        self.act.pass_()
        self.assertEqual(self.times, [])
        self.write(user("next"), dict(END, durationMs=42, uuid="u3"))
        self.act.pass_()
        self.assertEqual(self.times, [("oc", 4, 3, 42, "t", "u3", "s")])

    def test_the_ring_is_bounded_and_since_pages_by_cursor_and_chair(self):
        self.act.ring = 3
        self.act.pass_()
        self.write(user("go"), *[said(text(f"t{n}")) for n in range(5)])
        self.act.pass_()
        out = self.act.since(0)
        self.assertEqual([i["body"] for i in out["items"]], ["t2", "t3", "t4"])
        self.assertEqual(self.act.since(out["items"][1]["id"])["items"][0]["body"], "t4")
        self.assertEqual(self.act.since(0, "nobody")["items"], [])

    def test_an_unreadable_transcript_is_a_named_failure_never_an_empty_stream(self):
        # it has shown activity, so its missing transcript is a real dark stream
        self.store.set_roster(self.store.roster + [{"origin": "room", "chair": "cc9", "session_id": "x", "state": "idle",
                                                    "last_active_at": "2026-10-07T12:00:00Z"}])
        self.act.adapters["cc9"] = ClaudeRow(self.dir / "missing.jsonl")
        self.write(user("go"), said(text("still read")))
        with self.assertRaises(RuntimeError) as c:
            self.act.pass_()
        self.assertIn("cc9", str(c.exception))
        self.assertEqual(self.items("oc"), [("text", "still read")], "one dark chair does not darken the others")

    def test_a_seat_with_no_turn_yet_has_no_transcript_and_that_is_not_an_error(self):
        # oc#231: a booted seat writes no transcript until its first prompt (eng_cc7 never had one)
        self.store.set_roster(self.store.roster + [{"origin": "room", "chair": "cc9", "session_id": "x", "state": "idle"}])
        self.act.adapters["cc9"] = ClaudeRow(self.dir / "missing.jsonl")
        self.write(user("go"), said(text("still read")))
        self.act.pass_()                                         # no raise
        self.assertEqual(self.items("cc9"), [])
        self.assertEqual(self.items("oc"), [("text", "still read")])

    def test_a_transcript_that_goes_missing_after_a_good_read_is_still_an_error(self):
        # no last_active_at on the row, but the chair was read once: the file has been lost, not never written
        self.store.set_roster(self.store.roster + [{"origin": "room", "chair": "cc9", "session_id": "x", "state": "idle"}])
        gone = self.dir / "cc9.jsonl"
        gone.write_text("", encoding="utf-8")
        self.act.adapters["cc9"] = ClaudeRow(gone)
        self.act.pass_()
        gone.unlink()
        with self.assertRaises(RuntimeError) as c:
            self.act.pass_()
        self.assertIn("cc9", str(c.exception))

    def _successor(self, **row):
        """cc9 session x reads well; then session y takes the chair, no transcript yet. The roster's last_active_at is the
        CHAIR's newest event, so y's row carries x's (seats.py): `row` gives y's last_active_at and spawned_at."""
        self.store.set_roster(self.store.roster + [{"origin": "room", "chair": "cc9", "session_id": "x", "state": "idle"}])
        first = self.dir / "cc9.jsonl"
        first.write_text("", encoding="utf-8")
        self.act.adapters["cc9"] = ClaudeRow(first)
        self.act.pass_()                                         # session x: a good read
        self.store.set_roster([r for r in self.store.roster if r["chair"] != "cc9"]
                              + [dict({"origin": "room", "chair": "cc9", "session_id": "y", "state": "idle"}, **row)])
        self.act.adapters["cc9"] = ClaudeRow(self.dir / "y.jsonl")   # no prompt yet: no file

    def test_a_successor_with_no_turn_yet_is_not_an_error_though_it_inherits_its_predecessors_activity(self):
        self._successor(last_active_at="2026-10-07T12:00:00Z", spawned_at="2026-10-07 09:00:00 ET   [WH clock]")  # 13:00Z
        self.act.pass_()                                         # no raise

    def test_a_successor_with_activity_since_it_spawned_and_no_transcript_is_an_error(self):
        self._successor(last_active_at="2026-10-07T14:00:00Z", spawned_at="2026-10-07 09:00:00 ET   [WH clock]")
        with self.assertRaises(RuntimeError) as c:
            self.act.pass_()
        self.assertIn("cc9", str(c.exception))

    def test_a_successor_with_inherited_activity_and_no_spawn_stamp_is_an_error(self):
        self._successor(last_active_at="2026-10-07T12:00:00Z")   # cannot tell whose activity it is: stay loud
        with self.assertRaises(RuntimeError):
            self.act.pass_()

    def test_vacant_chairs_are_not_read_and_nothing_is_logged_or_mailed(self):
        self.store.set_roster([{"origin": "room", "chair": "oc", "session_id": "s", "state": "vacant"}])
        self.write(user("go"), said(text("x")))
        self.act.pass_()
        self.assertEqual(self.items(), [])
        self.assertEqual(self.store.events, {}, "the activity stream is never the room log")

    def test_each_item_is_published_live(self):
        sub = self.store.subscribe()
        self.act.pass_()
        self.write(user("go"), said(text("live")))
        self.act.pass_()
        name, data = sub.get(timeout=1)
        self.assertEqual((name, data["body"]), ("activity", "live"))


class Turns(Base):
    """oc room:4945: turn = the prompts in the chair's live session, from 1; unknown is None, never 0 or a guess."""

    def test_prompts_count_and_results_meta_and_synthetic_lines_do_not(self):
        self.act.pass_()
        self.assertIsNone(self.act.turn("oc"), "no prompt yet: unknown, never 0")
        self.write(user("first"), said(tool("Bash", command="ls")), result("a"),
                   dict(user("meta"), isMeta=True), user("[Request interrupted by user]"),
                   user("<command-name>/compact</command-name>"), dict(user("summary"), isCompactSummary=True),
                   {"type": "user", "message": {"role": "user", "content": [text("second, as blocks")]}})
        self.act.pass_()
        self.assertEqual(self.act.turn("oc"), 2)
        self.assertIsNone(self.act.turn("nobody"))

    def test_the_last_good_read_outlives_a_dropped_tail_and_a_failed_read_refreshes_nothing(self):
        """The OC cap's input (oc g62 room:44328): a roster pass without the chair drops its tail but keeps its last good
        read, so a brief gap is a known turn a moment old, never unknown. A failed read is not a good read."""
        self.assertIsNone(self.act.last_read("oc"))
        self.write(user("first"), user("second"))
        roster = self.store.roster
        with mock.patch("room.activity.time.time", return_value=1000.0):
            self.act.pass_()
            self.store.set_roster([])                                  # a pass without the chair: its tail is dropped
            self.act.pass_()
        self.assertIsNone(self.act.turn("oc", "s"))                    # the drop really happened (the control)
        with mock.patch("room.activity.time.time", return_value=1004.0):
            self.assertEqual(self.act.last_read("oc"), ("s", 2, 4.0))
        self.store.set_roster(roster)
        self.path.unlink()
        with mock.patch("room.activity.time.time", return_value=1100.0):
            with self.assertRaises(RuntimeError):
                self.act.pass_()
            self.assertEqual(self.act.last_read("oc"), ("s", 2, 100.0))   # 100 s old: the cap's stale limit applies

    def test_the_count_is_the_whole_sessions_even_when_the_ring_reads_only_its_tail(self):
        pad = "x" * 4000
        self.write(*[user(f"p{n} {pad}") for n in range(100)])          # ~400 KB: past PRIME_BYTES
        self.assertGreater(self.path.stat().st_size, activity.PRIME_BYTES)
        self.act.pass_()
        self.assertEqual(self.act.turn("oc"), 100)
        self.write(user("one more"))
        self.act.pass_()
        self.assertEqual(self.act.turn("oc"), 101)

    def primed_at(self, target, into=0):
        """Write p0..p4, each prompt followed by its answer; prime the tail so it starts `into` bytes past the first byte
        of line `target` (0-based over all ten lines). -> the items and the turn after one pass."""
        lines = [d for n in range(5) for d in (user(f"p{n}"), said(text(f"a{n}")))]
        self.write(*lines)
        raw = self.path.read_bytes()
        starts = [0] + [i + 1 for i, b in enumerate(raw) if b == 0x0A][:-1]
        start = starts[target] + into
        with mock.patch.object(activity, "PRIME_BYTES", len(raw) - start):
            self.act.pass_()
        return self.items(), self.act.turn("oc")

    def test_a_tail_primed_exactly_on_a_prompt_line_still_counts_it(self):
        """Fable F5 on beddc1d: a tail whose start is a line's first byte dropped that line as partial, and count_prompts
        (lines starting BEFORE start) never counted it either, so the turn stayed one low for the session."""
        self.assertEqual(self.primed_at(4)[1], 5)                  # line 4 is p2

    def test_a_tail_primed_one_byte_into_a_prompt_line_still_counts_it(self):
        """The mid-line case, which stepping start back a byte would turn into the boundary case one line earlier."""
        self.assertEqual(self.primed_at(4, into=1)[1], 5)

    def test_a_tail_primed_exactly_on_an_answer_line_shows_it(self):
        items, turn = self.primed_at(5)                            # line 5 is a2
        self.assertEqual(items, [("text", "a2"), ("text", "a3"), ("text", "a4")])
        self.assertEqual(turn, 5)

    def test_items_are_stamped_with_the_generation_turn_reads(self):
        """Fable F2: _read and _current read a row's generation the same way (the row's own field; a room row never
        carries it only under runtime), so an item's generation and turn()'s occupant can never disagree."""
        self.store.set_roster([{"origin": "room", "chair": "oc", "session_id": "s", "state": "busy", "generation": 4,
                                "runtime": {"generation": 9}}])
        self.act.pass_()
        self.write(user("go"), said(text("x")))
        self.act.pass_()
        self.assertEqual(self.act.since(0)["items"][0]["generation"], self.act._current("oc")[1])

    def test_a_codex_chair_counts_turns_per_occupant(self):
        self.act.codex("x1", "turn/started", {}, generation=1)
        self.act.codex("x1", "turn/started", {}, generation=1)
        self.assertEqual(self.act.turn("x1", generation=1), 2)
        self.act.codex("x1", "item/completed", {"item": {"type": "agentMessage", "text": "hi"}}, generation=2)
        self.assertIsNone(self.act.turn("x1", generation=2), "a new generation starts over")
        self.assertIsNone(self.act.turn("x1", generation=1), "and the old count is nobody's now")

    def test_a_handoff_never_hands_the_successor_its_predecessors_count(self):
        """room:5616/5638: oc g5 was ordered to hand off at "turn 116" within 5 s of ignition, because for one roster pass
        its row was paired with g4's count. The count belongs to the session it was counted for."""
        self.act.pass_()
        self.write(*[user(f"g4 prompt {n}") for n in range(116)])
        self.act.pass_()
        self.assertEqual(self.act.turn("oc"), 116)
        g5 = self.dir / "s5.jsonl"
        g5.write_text("", encoding="utf-8")
        # The handoff: the roster row names g5 before the tailer has opened g5's transcript (the race window).
        self.store.set_roster([{"origin": "room", "chair": "oc", "session_id": "s5", "state": "busy", "generation": 5}])
        rows = [{"origin": "room", "chair": "oc", "session_id": "s5", "generation": 5}]
        activity.annotate(rows, self.act, lambda sid: None)
        self.assertIsNone(rows[0]["turn"], "never g4's 116 on g5's row")
        self.assertIsNone(self.act.turn("oc"), "nor on g5's messages")
        self.assertEqual(self.act.turn("oc", "s", 4), 116, "g4's count is still g4's")
        # Once the tailer has read g5's own transcript, g5 has its own count.
        self.act.adapters["oc"] = ClaudeRow(g5)
        with open(g5, "ab") as fh:
            fh.write((json.dumps(user("ignition")) + "\n").encode("utf-8"))
        self.act.pass_()
        activity.annotate(rows, self.act, lambda sid: None)
        self.assertEqual(rows[0]["turn"], 1)

    def test_the_roster_row_carries_turn(self):
        self.act.pass_()
        self.write(user("go"))
        self.act.pass_()
        rows = [{"origin": "room", "chair": "oc", "session_id": "s"}, {"origin": "room", "chair": "cc9", "session_id": None},
                {"chair": "cc1", "vendor": "claude", "session_id": "v1"}, {"chair": "cxw", "vendor": "codex", "session_id": "t"}]
        activity.annotate(rows, self.act, lambda sid: {"v1": 42}.get(sid))
        self.assertEqual([r["turn"] for r in rows], [1, None, 42, None])

    def test_a_chairs_message_is_stamped_with_its_turn_and_the_owners_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, log = Store(), db.Log(pathlib.Path(tmp) / "room.db")
            try:
                chairs = mcp.Chairs(pathlib.Path(tmp) / "chair_tokens.json")
                chairs.mint("oc")
                chairs.mint("cc6")                        # the bridge is off by default: a say or ask reaches only a recipient the room itself holds
                room = mcp.Room(store, log, ARC, chairs=chairs)
                room.turn_of = {"oc": 7}.get
                call = lambda chair, name, args: mcp.handle(room, chair, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                                         "params": {"name": name, "arguments": args}})["result"]
                self.assertFalse(call("oc", "say", {"to": "cc6", "body": "hi"})["isError"])
                ask = call("cc6", "ask", {"to": "oc", "items": ["D1: ok?"]})["structuredContent"]["id"]
                call("oc", "answer", {"ref": ask, "disposition": "approve"})
                evs = log.since(0)
                self.assertEqual([(e["from"], e["kind"], e.get("turn", "absent")) for e in evs],
                                 [("oc", "say", 7), ("cc6", "ask", "absent"), ("oc", "answer", 7)])
                self.assertEqual(store.events[evs[0]["id"]]["turn"], 7, "on the stream, beside ts")
                owner_msg = db.record(log, store, frm="jake", to=["oc"], kind="say", body="x", arc=ARC)
                self.assertNotIn("turn", owner_msg, "an event with no turn has no key: null")
                box = call("cc6", "inbox", {})["structuredContent"]["events"]
                self.assertEqual(box[0]["turn"], 7)
            finally:
                log.close()

    def test_a_message_carries_the_generation_of_the_principal_that_sent_it(self):
        """P54-42: the cockpit header's Generation is the verified principal's own, never an occupancy lookup: a bare chair
        name, which carries no generation, stamps none."""
        with tempfile.TemporaryDirectory() as tmp:
            store, log = Store(), db.Log(pathlib.Path(tmp) / "room.db")
            try:
                chairs = mcp.Chairs(pathlib.Path(tmp) / "chair_tokens.json")
                chairs.mint("oc")
                chairs.mint("cc6")                        # as its sibling above: the bridge is off by default, a say or ask reaches only a held recipient
                room = mcp.Room(store, log, ARC, chairs=chairs)
                room.call(Principal("oc", 5), "say", {"to": "cc6", "body": "hi"})
                ask = room.call(Principal("cc6", 2), "ask", {"to": "oc", "items": ["D1: ok?"]})["id"]
                room.call(Principal("oc", 5), "answer", {"ref": ask, "disposition": "approve"})
                room.call("oc", "say", {"to": "cc6", "body": "bare name"})
                room.call(Principal("oc", True), "say", {"to": "cc6", "body": "not an integer generation"})
                self.assertEqual([(e["from"], e["kind"], e["meta"].get("generation", "absent")) for e in log.since(0)],
                                 [("oc", "say", 5), ("cc6", "ask", 2), ("oc", "answer", 5), ("oc", "say", "absent"), ("oc", "say", "absent")])
            finally:
                log.close()


class Codex(Base):
    def test_items_and_the_turns_last_text(self):
        c = lambda m, **p: self.act.codex("x1", m, p, generation=2)
        c("turn/started", turn={"id": "t1"})
        c("item/completed", item={"type": "agentMessage", "text": "On it."})
        c("item/completed", item={"type": "commandExecution", "command": "pytest", "status": "completed", "exitCode": 1,
                                  "aggregatedOutput": "1 failed"})
        c("item/completed", item={"type": "fileChange", "changes": [{"path": "a.py"}], "status": "completed"})
        c("item/completed", item={"type": "agentMessage", "text": "Fixed."})
        c("turn/completed", turn={"id": "t1", "status": "completed"})
        self.assertEqual(self.items("x1"), [("text", "On it."), ("tool", "Shell pytest"), ("result", "error: 1 failed"),
                                            ("tool", "Edit a.py"), ("result", "ok: completed"), ("text", "Fixed.")])
        self.assertEqual(self.ended, [("x1", 2, 1, "Fixed.")])


class FinalResponse(unittest.TestCase):
    def test_only_the_oc_holder_s_final_text_reaches_the_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, log = Store(), db.Log(pathlib.Path(tmp) / "room.db")
            try:
                post = activity.final_responses(log, store, ARC, lambda: ["oc"])
                ev = post("oc", 4, 7, "Here is where we are.")
                self.assertIsNone(post("cc6", 1, 3, "not for the owner"))
                self.assertIsNone(post("oc", 4, 8, "   "))
                self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["body"], ev["meta"]["auto"], ev["meta"]["turn"]),
                                 ("oc", ["jake"], "say", "Here is where we are.", True, 7))
                self.assertEqual(len(log.since(0)), 1)
            finally:
                log.close()

    def test_each_oc_final_response_uses_its_chair_arc(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, log = Store(), db.Log(pathlib.Path(tmp) / "room.db")
            try:
                post = activity.final_responses(log, store, lambda chair: {"oc": ARC, "oc_b": "PROJECT_B"}[chair],
                                                lambda: ["oc", "oc_b"])
                post("oc", 1, 1, "A's answer")
                post("oc_b", 1, 1, "B's answer")
                self.assertEqual([e["body"] for e in store.events_since(0, arc="PROJECT_B")], ["B's answer"])
                self.assertEqual([e["body"] for e in store.events_since(0, arc=ARC)], ["A's answer"])
            finally:
                log.close()


class DaemonConversation(unittest.TestCase):
    def callbacks(self, **namespace):
        path = pathlib.Path(activity.__file__).with_name("runtime.py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_boot")
        names = {"boot_notes", "conversation_holders", "owner_holders"}
        nodes = [n for n in main.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in nodes}, names)
        namespace.update(role_table=roles, roomconfig=roomconfig, config=config)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
        return namespace

    def moved_flags(self):
        flags = ("owns_conversation", "owner_tools")
        table = {k: dict(row, behaviors=tuple(f for f in row["behaviors"] if f not in flags))
                 for k, row in roles.ROLE_TABLE.items()}
        for key in ("ENG", "REV"):
            table[key]["behaviors"] += flags
        return table

    def registry(self):
        return roomconfig.RoomConfig(chairs={
            "reader_a": roomconfig.Chair("claude", roles=("ENG", "REV"), arc="A_arc"),
            "reader_b": roomconfig.Chair("codex", roles=("REV", "ENG"), arc="B_arc"),
            "reader_default": roomconfig.Chair("claude", roles=("ENG",)),
            "old_owner": roomconfig.Chair("claude", roles=("OC",), arc="A_arc")})

    def test_boot_projection_uses_the_chair_arc_and_all_held_roles(self):
        cfg = self.registry()
        ledger = mock.Mock()
        rules = types.SimpleNamespace(roles=lambda c: tuple(roles.ROLE_TABLE[r]["name"].lower() for r in cfg.roles_of(c)))
        log, store = object(), object()
        ns = self.callbacks(approvals=types.SimpleNamespace(rules=rules),
                            ledger=ledger, log=log, store=store, arc_of=cfg.arc_of)
        with mock.patch.object(roles, "ROLE_TABLE", self.moved_flags()):
            for chair, arc in (("reader_a", "A_arc"), ("reader_b", "B_arc")):
                ns["boot_notes"](chair)
                ledger.boot_context.assert_called_with(store, arc, log=log)
            ns["boot_notes"]("old_owner")
            ledger.boot_context.assert_called_with(store, "A_arc", "old_owner", log=log)

    def test_owner_callback_is_room_arc_local_and_conversation_callback_spans_arcs_once(self):
        cfg = self.registry()
        ns = self.callbacks()
        with mock.patch.object(roomconfig, "current", return_value=cfg), \
                mock.patch.object(config, "ROOM_ARC", "A_arc"), \
                mock.patch.object(roles, "ROLE_TABLE", self.moved_flags()):
            self.assertEqual(ns["owner_holders"](), ("reader_a", "reader_default"))
            self.assertCountEqual(ns["conversation_holders"](), ("reader_a", "reader_b", "reader_default"))
            self.assertEqual(len(ns["conversation_holders"]()), 3)
            with mock.patch.object(roomconfig, "current", return_value=roomconfig.RoomConfig()):
                self.assertEqual(ns["owner_holders"](), ())
                self.assertEqual(ns["conversation_holders"](), ())

    def test_main_membership_callback_drives_actual_final_events_and_tracks_registry_changes(self):
        cfg = self.registry()
        ns = self.callbacks()
        with tempfile.TemporaryDirectory() as tmp:
            store, log = Store(), db.Log(pathlib.Path(tmp) / "room.db")
            try:
                post = activity.final_responses(log, store, cfg.arc_of, ns["conversation_holders"])
                with mock.patch.object(roomconfig, "current", return_value=cfg), \
                        mock.patch.object(roles, "ROLE_TABLE", self.moved_flags()):
                    for chair, arc in (("reader_a", "A_arc"), ("reader_b", "B_arc")):
                        ev = post(chair, 4, 7, "answer " + chair)
                        self.assertEqual((ev["from"], ev["to"], ev["arc"], ev["kind"], ev["meta"]),
                                         (chair, ["jake"], arc, "say", {"auto": True, "event": "final_response",
                                                                      "generation": 4, "turn": 7}))
                    self.assertIsNone(post("old_owner", 4, 7, "excluded"))
                    self.assertIsNone(post("reader_a", 4, 8, "   "))
                    with mock.patch.object(roomconfig, "current", return_value=roomconfig.RoomConfig()):
                        self.assertIsNone(post("reader_a", 4, 9, "no longer owns conversation"))
                self.assertEqual([e["body"] for e in log.since(0)], ["answer reader_a", "answer reader_b"])
            finally:
                log.close()


class Routes(Base):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def req(self, path, body=None, origin=True):
        headers = {"X-Room-Token": "tok", "Content-Type": "application/json", **({"Origin": self.url} if origin else {})}
        r = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET", headers=headers,
                                   data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_activity_route(self):
        self.assertEqual(self.req("/api/activity")[0], 503)
        self.srv.activity = self.act
        self.act.pass_()
        self.write(user("go"), said(text("hello")))
        self.act.pass_()
        code, out = self.req("/api/activity?since=0&chair=oc")
        self.assertEqual((code, [i["body"] for i in out["items"]], out["ring"]), (200, ["hello"], activity.RING))
        self.assertEqual(self.req("/api/activity?chair=a%3Bb")[0], 400)

    def test_interrupt_route(self):
        calls = []

        class Occ:
            def interrupt(self, chair, generation, by):
                calls.append((chair, generation, by))
                if generation != 4:
                    raise Stale(f"{chair} is at generation 4, not {generation}: not interrupted")
                return {"chair": chair, "generation": generation, "echo": {"bytes": 1}, "event": "room:9"}
        self.srv.occupancy = Occ()
        self.assertEqual(self.req("/api/chair/interrupt", {"chair": "oc", "generation": 4}),
                         (200, {"chair": "oc", "generation": 4, "echo": {"bytes": 1}, "event": "room:9"}))
        self.assertEqual(self.req("/api/chair/interrupt", {"chair": "oc", "generation": 3})[0], 409)
        self.assertEqual(self.req("/api/chair/interrupt", {"chair": "oc", "generation": 4, "keys": "x"})[0], 400)
        self.assertEqual(self.req("/api/chair/interrupt", {"chair": "oc", "generation": 4}, origin=False)[0], 403)
        self.assertEqual(calls, [("oc", 4, "jake"), ("oc", 3, "jake")])


class Interrupt(unittest.TestCase):
    def test_the_claude_pane_gets_the_interrupt_keys_and_nothing_else(self):
        sent = []
        a = ClaudeAdapter("oc", keys=lambda h, raw: sent.append((h, raw)) or {"bytes": len(raw)})
        self.assertEqual(a.interrupt({"key": "oc.g4"}), {"bytes": 1})
        self.assertEqual(sent, [({"key": "oc.g4"}, "\x1b")])
        self.assertEqual(a.capabilities()["interrupt"], "supported")

    def test_occupancy_interrupts_only_the_named_generation_and_logs_who(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            store, log = Store(), db.Log(tmp / "room.db")
            try:
                room = mcp.Room(store, log, ARC, chairs=mcp.Chairs(tmp / "t.json"))
                got = []

                class A:
                    def interrupt(self, h):
                        got.append(h)
                        return {"interrupted": "turn-1"}
                occ = Occupancy(Seating(tmp / "seating.json", chairs=("x1",), arc=ARC), {"x1": A()}, room.chairs, room)
                with self.assertRaises(Refused):
                    occ.interrupt("x1", 1)
                occ._set("x1", "current", OccupantRef("x1", 2, "s2", "H2", {}))
                with self.assertRaises(Stale):
                    occ.interrupt("x1", 1)
                out = occ.interrupt("x1", 2, by="jake")
                self.assertEqual((got, out["echo"]), (["H2"], {"interrupted": "turn-1"}))
                ev = store.events[out["event"]]
                self.assertEqual((ev["meta"]["event"], ev["meta"]["by"], ev["body"]),
                                 ("interrupted", "jake", "jake stopped x1's turn (generation 2)"))
            finally:
                log.close()


if __name__ == "__main__":
    unittest.main()
