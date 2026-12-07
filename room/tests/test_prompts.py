"""oc#96 slice 2: The owner's words that reach an OC pane without the cockpit (room/prompts.py).

Plan cc8 room:43523, cxc2 43572/43580, oc g61 43588, cc8 43599/43622, oc g66 49424. The transcript shapes below are
the live ones (5ade96c9 and 111d4beb, 9-26): a prompt is a `type: user` record with string content and a promptSource;
a queued input is an `enqueue` row with its content, then either a `dequeue` (no content) and a `queued` prompt, or a
`remove` with reason absorbed_mid_turn and no prompt at all; a long injection lands inside a pasted_content wrapper.

The room is real (Store, Log, Occupancy, the Waker) in a temp root, on a fake Claude pane; nothing touches live state.
"""
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

from room import bridge, conversation, db, ledger, prompts, roles, roomconfig
from room.adapter import AdapterError
from room.bridge import Waker
from room.occupancy import Occupancy, OccupantRef
from room.store import Store

ARC = "T_arc"
OC = "oc"
SID = "5ade96c9-0000-0000-0000-000000000001"
WAKE = "#room: 1 new, below. (Nothing below? Call mcp__room__inbox.)"


class Pane:
    """A Claude pane: takes a line, or refuses it when `refuse` is set."""
    vendor = "claude"

    def __init__(self):
        self.typed, self.refuse = [], None

    def deliver(self, handle, text):
        if self.refuse:
            raise AdapterError(self.refuse)
        self.typed.append(text)
        return {"chair": OC, "bytes": len(text) + 1}

    def state(self, handle):
        return "idle"


def at(s=0.0):
    """A transcript timestamp `s` seconds from now, in Claude Code's own shape (ms, Z)."""
    t = datetime.now(timezone.utc) + timedelta(seconds=s)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def prompt(text, source="typed", ts=None, uuid=None):
    ts = ts or at(1)
    return {"type": "user", "message": {"role": "user", "content": text}, "uuid": uuid or f"u-{abs(hash((text, ts)))}",
            "timestamp": ts, "promptSource": source, "sessionId": SID}


def enqueue(text, ts=None):
    return {"type": "queue-operation", "operation": "enqueue", "timestamp": ts or at(1), "sessionId": SID, "content": text}


def dequeue(ts=None):
    return {"type": "queue-operation", "operation": "dequeue", "timestamp": ts or at(1), "sessionId": SID}


def absorbed(text, ts=None):
    return {"type": "queue-operation", "operation": "remove", "timestamp": ts or at(1), "sessionId": SID,
            "content": text, "reason": "absorbed_mid_turn"}


def pasted(text, pid="7cfd"):
    """How the pane records a long burst (the room's ignition, 111d4beb line 7)."""
    return f'\n\n<pasted_content id="{pid}">\n{text}\n</pasted_content id="{pid}">\n'


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.dir / "room.db")
        self.room = types.SimpleNamespace(
            log=self.log, store=self.store, arc=ARC,
            _arc=lambda chair: getattr(roomconfig.current().chairs.get(chair), "arc", None) or ARC)
        self.pane = Pane()
        self.occ = Occupancy(None, {OC: self.pane}, None, self.room)
        self.occ._set(OC, "current", OccupantRef(OC, 3, SID, handle={}, echo={}))
        self.waker = Waker(lambda address, text: self.occ.deliver(address, text))
        self.path = self.dir / f"{SID}.jsonl"
        self.path.write_text("", encoding="utf-8")
        self.tailer = self.new_tailer()

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def new_tailer(self):
        return prompts.Tailer(self.log, self.store, ARC, typing=lambda: self.occ.typing)

    def write(self, *records, raw=""):
        with open(self.path, "a", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r) + "\n")
            fh.write(raw)

    def run_pass(self, tailer=None):
        (tailer or self.tailer).pass_([(OC, SID, str(self.path))])

    def events(self, name):
        return [e for e in self.store.all_events() if (e.get("meta") or {}).get("event") == name]

    def filed(self):
        return self.events(prompts.EVENT)

    def owner(self):
        return [e for e in self.filed() if e["from"] == "jake"]

    def seat(self):
        """The session's first injection: the floor it is read from."""
        self.occ.deliver(OC, "IGNITION oc")
        self.write(prompt("IGNITION oc"))


class ConversationOwners(unittest.TestCase):
    def test_moved_flag_keeps_current_session_and_claude_conjunction(self):
        cfg = roomconfig.RoomConfig(chairs={
            "a": roomconfig.Chair("claude", roles=("ENG", "REV"), arc="A_arc"),
            "b": roomconfig.Chair("codex", roles=("REV",), arc="B_arc"),
            "old": roomconfig.Chair("claude", roles=("OC",), arc="A_arc"),
            "missing": roomconfig.Chair("claude", roles=("REV",), arc="B_arc")})
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "owns_conversation"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("owns_conversation",)
        occ = types.SimpleNamespace(
            ref=lambda c: None if c == "missing" else types.SimpleNamespace(session_id="sid-" + c),
            adapters={c: types.SimpleNamespace(vendor=row.vendor) for c, row in cfg.chairs.items()},
            seating=types.SimpleNamespace(last=lambda c: {}, workspace=lambda c: "C:/fixture/" + c))
        with mock.patch.object(roomconfig, "current", return_value=cfg), mock.patch.object(roles, "ROLE_TABLE", table):
            rows = list(prompts.oc_sessions(occ))
        self.assertEqual([(chair, sid) for chair, sid, path in rows], [("a", "sid-a")])


class TheInjectionRecord(Rig):
    def test_deliver_records_inject_then_inject_done_with_a_digest_and_never_the_text(self):
        self.occ.deliver(OC, WAKE)
        inj, done = self.events("inject"), self.events("inject_done")
        self.assertEqual(len(inj), 1)
        m = inj[0]["meta"]
        self.assertEqual((m["chair"], m["generation"], m["session_id"], m["why"]), (OC, 3, SID, "wake"))
        self.assertEqual(m["sha256"], prompts.digest(WAKE))
        self.assertNotIn(WAKE, json.dumps(inj + done), "the log holds the digest, never the typed text (cxc2 43572)")
        self.assertEqual((done[0]["meta"]["inj"], done[0]["meta"]["outcome"]), (inj[0]["id"], "ok"))
        self.assertEqual(self.occ.typing, set(), "nothing is in flight once deliver returns")

    def test_the_waker_s_woke_event_carries_the_inject_id(self):
        db.record(self.log, self.store, frm="jake", to=[OC], kind="say", arc=ARC, body="from the cockpit")
        self.waker.pass_(self.store, self.log, OC, ARC, idle=True, since=bridge.NO_CUTOFF)
        woke = self.events("woke")
        self.assertEqual(woke[0]["meta"]["inj"], self.events("inject")[0]["id"])

    def test_the_ignition_is_an_injection_too(self):
        self.occ._refs[OC]["current"].pending_ignition = "IGNITION oc"
        self.occ.ignite(OC)
        self.assertEqual([e["meta"]["why"] for e in self.events("inject")], ["ignition"])
        self.assertEqual(self.events("inject_done")[0]["meta"]["outcome"], "ok")

    def test_a_refused_delivery_records_its_error_outcome(self):
        self.pane.refuse = "the pane refused"
        with self.assertRaises(AdapterError):
            self.occ.deliver(OC, WAKE)
        self.assertEqual(self.events("inject_done")[0]["meta"]["outcome"], "error")
        self.assertEqual(self.occ.typing, set())


class RedControls(Rig):
    def test_an_absorbed_room_wake_is_not_filed(self):
        self.seat()
        self.occ.deliver(OC, WAKE)
        self.write(enqueue(WAKE), absorbed(WAKE))
        self.run_pass()
        self.assertEqual(self.filed(), [])

    def test_a_cockpit_send_is_not_filed_twice(self):
        self.seat()
        db.record(self.log, self.store, frm="jake", to=[OC], kind="say", arc=ARC, body="from the cockpit")
        self.waker.pass_(self.store, self.log, OC, ARC, idle=True, since=bridge.NO_CUTOFF)
        self.write(prompt(WAKE))
        self.run_pass()
        self.assertEqual(self.filed(), [])
        self.assertEqual(len([e for e in self.store.all_events() if e["from"] == "jake"]), 1)

    def test_an_absorbed_phone_prompt_is_filed_as_the_owners(self):
        self.seat()
        text = "I also want them as toggles on the roster cards."
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        [ev] = self.owner()
        self.assertEqual((ev["to"], ev["kind"], ev["body"], ev["arc"]), ([OC], "say", text, ARC))
        self.assertTrue(ev["meta"]["absorbed"])
        self.assertTrue(conversation.selects(ev, OC, ARC), "the Conversation pane takes it unchanged")
        self.assertIn(ev["id"], [j["id"] for j in ledger.project(self.store, ARC)["jake"]], "and so does the ledger")

    def test_a_project_oc_phone_prompt_stays_on_its_arc(self):
        was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            OC: roomconfig.Chair("claude", roles=("OC",), arc="PROJECT_B")}))
        self.addCleanup(roomconfig.freeze, was)
        self.seat()
        self.write(prompt("B's words"))
        self.run_pass()
        [ev] = self.owner()
        self.assertEqual(ev["arc"], "PROJECT_B")
        self.assertFalse(conversation.selects(ev, OC, ARC))
        self.assertTrue(conversation.selects(ev, OC, "PROJECT_B"))

    def test_a_filed_prompt_never_wakes_the_oc_to_read_it_again(self):
        self.seat()
        self.write(enqueue("phone"), absorbed("phone"))
        self.run_pass()
        self.assertEqual(len(self.owner()), 1)
        self.assertEqual(bridge.unread(self.store, OC, bridge.NO_CUTOFF), [], "it came through the pane: already delivered")
        self.assertIsNone(self.waker.pass_(self.store, self.log, OC, ARC, idle=True, since=bridge.NO_CUTOFF))

    def test_a_dequeued_prompt_is_one_input_not_two(self):
        self.seat()
        self.write(enqueue("queued words"), dequeue(), prompt("queued words", "queued"))
        self.run_pass()
        [ev] = self.owner()
        self.assertFalse(ev["meta"]["absorbed"])

    def test_two_identical_the_owner_prompts_within_ten_seconds_are_two_events(self):
        self.seat()
        self.write(enqueue("yes", at(1)), dequeue(at(2)), prompt("yes", "queued", at(2)),
                   enqueue("yes", at(3)), absorbed("yes", at(4)),
                   prompt("go", ts=at(5)), prompt("go", ts=at(6)))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["yes", "yes", "go", "go"])
        self.assertEqual(len({e["meta"]["key"] for e in self.owner()}), 4)

    def test_two_identical_injections_pair_one_to_one(self):
        self.seat()
        self.occ.deliver(OC, WAKE)
        self.occ.deliver(OC, WAKE)
        self.write(prompt(WAKE, ts=at(1)), enqueue(WAKE, at(2)), absorbed(WAKE, at(3)))
        self.run_pass()
        self.assertEqual(self.filed(), [], "two injections, two inputs: both the room's (oc g66 49424 #2)")

    def test_one_injection_and_two_identical_inputs_files_the_second_as_the_owners(self):
        self.seat()
        self.occ.deliver(OC, WAKE)
        self.write(prompt(WAKE, ts=at(1)), prompt(WAKE, ts=at(2)))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], [WAKE])

    def test_a_failed_delivery_that_matches_is_ambiguous_never_subtracted(self):
        self.seat()
        self.pane.refuse = "the pane refused"
        with self.assertRaises(AdapterError):
            self.occ.deliver(OC, WAKE)
        self.write(prompt(WAKE))
        self.run_pass()
        [ev] = self.filed()
        self.assertEqual((ev["from"], ev["kind"], ev["meta"]["attribution"]), ("room", "system", "unknown"))
        self.assertEqual(self.owner(), [])

    def test_an_unknown_outcome_after_a_crash_is_ambiguous(self):
        self.seat()
        # The daemon died between inject and inject_done: an inject with no outcome, and no delivery in flight.
        db.record(self.log, self.store, frm="room", to=[OC], kind="system", arc=ARC, body="typed a wake",
                  meta={"event": "inject", "chair": OC, "generation": 3, "session_id": SID,
                        "sha256": prompts.digest(WAKE), "why": "wake"})
        self.write(prompt(WAKE))
        self.run_pass()
        [ev] = self.filed()
        self.assertEqual(ev["meta"]["attribution"], "unknown")

    def test_an_input_matching_a_delivery_in_flight_is_held_not_judged(self):
        self.seat()
        inj = db.record(self.log, self.store, frm="room", to=[OC], kind="system", arc=ARC, body="typed a wake",
                        meta={"event": "inject", "chair": OC, "generation": 3, "session_id": SID,
                              "sha256": prompts.digest(WAKE), "why": "wake"})["id"]
        self.occ.typing.add(inj)
        self.write(prompt(WAKE), prompt("after it"))
        self.run_pass()
        self.assertEqual(self.filed(), [], "held, and what follows it waits behind it")
        db.record(self.log, self.store, frm="room", to=[OC], kind="system", arc=ARC, body="done",
                  meta={"event": "inject_done", "chair": OC, "inj": inj, "outcome": "ok"})
        self.occ.typing.discard(inj)
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["after it"])

    def test_a_partial_last_line_is_read_once_it_is_whole(self):
        self.seat()
        line = json.dumps(prompt("half a line"))
        self.write(raw=line[:20])
        self.run_pass()
        self.assertEqual(self.filed(), [])
        self.write(raw=line[20:] + "\n")
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["half a line"])

    def test_a_shrunk_transcript_is_rescanned_with_no_double(self):
        self.seat()
        before = prompt("before", uuid="u1")
        self.write(prompt("x" * 400, uuid="u9"), before)
        self.run_pass()
        self.path.write_text(json.dumps(before) + "\n", encoding="utf-8")     # shorter than the offset
        self.run_pass()
        self.write(prompt("after", uuid="u2"))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["x" * 400, "before", "after"])

    def test_a_transcript_replaced_by_a_new_file_is_rescanned_with_no_double(self):
        self.seat()
        before = prompt("before", uuid="u1")
        self.write(before)
        self.run_pass()
        new = self.dir / "new.jsonl"          # a new file, longer than the old offset: only its identity says so
        new.write_text(json.dumps(prompt("IGNITION oc", uuid="u0")) + "\n" + json.dumps(before) + "\n"
                       + json.dumps(prompt("after", uuid="u2")) + "\n", encoding="utf-8")
        os.replace(new, self.path)
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["before", "after"])

    def test_a_restart_files_nothing_twice(self):
        self.seat()
        self.occ.deliver(OC, WAKE)
        self.write(prompt(WAKE), enqueue("phone"), absorbed("phone"))
        self.run_pass()
        self.run_pass(self.new_tailer())                        # a new daemon: no memory, the same log
        self.assertEqual([e["body"] for e in self.owner()], ["phone"])


class TheEdges(Rig):
    def test_a_pasted_ignition_matches_its_injection(self):
        long = "ROOM IGNITION. You are chair oc on arc T_arc. " * 20
        self.occ.deliver(OC, long)
        self.write(prompt(pasted(long)))
        self.run_pass()
        self.assertEqual(self.filed(), [])

    def test_only_one_complete_outer_wrapper_with_a_matching_id_is_stripped(self):
        """cxc2 49504 as ruled by oc g66 49516 #1: never an embedded or unmatched tag."""
        self.assertEqual(prompts.normal(pasted("x")), "x")
        self.assertEqual(prompts.normal("x"), prompts.normal(" x\n"), "the inject payload is canonicalized the same way")
        for text in ('<pasted_content id="a">\nx\n</pasted_content id="b">',          # the close tag's id differs
                     'said: <pasted_content id="a">\nx\n</pasted_content id="a">',    # embedded, not outer
                     '<pasted_content id="a">\nx\n',                                  # never closed
                     pasted(pasted("x", "b"), "a").replace('id="b"', 'id="c"', 1)):   # the inner pair is unmatched
            self.assertNotEqual(prompts.normal(text), "x", text)
        self.assertEqual(prompts.normal(pasted(pasted("x", "b"), "a")), pasted("x", "b").strip(), "one wrapper, the outer")

    def test_prompt_seen_counts_only_a_whole_line_past_the_offset_with_the_digest(self):
        """oc#270: the witness that a typed ignition was submitted."""
        path = self.dir / "t.jsonl"
        old = json.dumps(prompt(WAKE)) + "\n"
        path.write_text(old, encoding="utf-8")
        sha = prompts.digest(WAKE)
        self.assertFalse(prompts.prompt_seen(str(path), len(old.encode()), sha), "an older line never counts")
        self.assertTrue(prompts.prompt_seen(str(path), 0, sha))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(prompt(pasted(WAKE))))               # whole lines only: no newline yet
        self.assertFalse(prompts.prompt_seen(str(path), len(old.encode()), sha))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n")
        self.assertTrue(prompts.prompt_seen(str(path), len(old.encode()), sha), "a pasted wrapper digests the same")
        self.assertFalse(prompts.prompt_seen(str(self.dir / "absent.jsonl"), 0, sha))

    def test_activity_seen_is_an_assistant_line_or_an_enqueue_past_the_offset_whole_lines_only(self):
        """G11: the mid-turn witness for a typed wake."""
        path = self.dir / "a.jsonl"
        lines = {"assistant": {"type": "assistant", "message": {}}, "enqueue": {"type": "queue-operation", "operation": "enqueue"}}
        for name, record in lines.items():
            old = json.dumps(record) + "\n"
            path.write_text(old, encoding="utf-8")
            self.assertFalse(prompts.activity_seen(str(path), len(old.encode())), f"an older {name} never counts")
            self.assertTrue(prompts.activity_seen(str(path), 0), name)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record))                                    # no newline yet
            self.assertFalse(prompts.activity_seen(str(path), len(old.encode())), f"a partial {name} line")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("\n")
            self.assertTrue(prompts.activity_seen(str(path), len(old.encode())), name)
        path.write_text("".join(json.dumps(r) + "\n" for r in ({"type": "queue-operation", "operation": "dequeue"},
                        {"type": "queue-operation", "operation": "remove"}, {"type": "queue-operation"}, "junk",
                        {"type": "user", "message": {"content": [{"type": "tool_result"}]}})), encoding="utf-8")
        self.assertFalse(prompts.activity_seen(str(path), 0))
        self.assertFalse(prompts.activity_seen(str(self.dir / "absent.jsonl"), 0))

    def test_an_unmatched_wrapper_around_an_injection_is_the_owners(self):
        self.seat()
        self.occ.deliver(OC, WAKE)
        self.write(prompt(f'<pasted_content id="a">\n{WAKE}\n</pasted_content id="b">'))
        self.run_pass()
        self.assertEqual(len(self.owner()), 1)

    def test_a_session_with_no_injection_is_not_read(self):
        self.write(prompt("history"))
        self.run_pass()
        self.assertEqual(self.filed(), [], "the room typed nothing into it yet, so 'unmatched = the owner' has no floor")

    def test_inputs_before_the_first_injection_are_skipped(self):
        self.write(prompt("history", ts=at(-60)))
        self.seat()
        self.write(prompt("now"))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["now"])

    def test_an_injection_older_than_the_window_does_not_match(self):
        self.seat()
        self.occ.deliver(OC, WAKE)
        self.write(prompt(WAKE, ts=at(prompts.WINDOW_S + 5)))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], [WAKE])

    def test_another_session_s_injection_does_not_match(self):
        self.seat()
        db.record(self.log, self.store, frm="room", to=[OC], kind="system", arc=ARC, body="typed a wake",
                  meta={"event": "inject", "chair": OC, "generation": 2, "session_id": "other",
                        "sha256": prompts.digest(WAKE), "why": "wake"})
        self.write(prompt(WAKE))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], [WAKE])

    def test_a_prompt_in_list_form_is_filed_with_its_text_blocks_joined(self):
        """0b5d6b68 line 3/209's shape: content [{type: text}], promptSource sdk."""
        self.seat()
        rec = prompt("", source="sdk")
        rec["message"]["content"] = [{"type": "text", "text": "look at"}, {"type": "text", "text": "this"}]
        self.write(rec)
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["look at\nthis"])

    def test_an_image_only_prompt_is_filed_with_a_marker_never_dropped(self):
        """0b5d6b68 line 227's shape: content [{type: image, source: {type: base64, ...}}], promptSource sdk."""
        self.seat()
        rec = prompt("", source="sdk")
        rec["message"]["content"] = [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA"}}]
        self.write(rec)
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], [prompts.IMAGE])

    def test_a_meta_record_is_not_an_input(self):
        """0b5d6b68 lines 29/181/229: a skill load or an image note, list content, isMeta."""
        self.seat()
        rec = prompt("", source="system")
        rec["message"]["content"], rec["isMeta"] = [{"type": "text", "text": "Base directory for this skill"}], True
        self.write(rec)
        self.run_pass()
        self.assertEqual(self.filed(), [])

    def test_background_task_notification_is_not_filed_as_the_owners_prompt(self):
        self.seat()
        notice = "<task-notification>\n<task-id>bd7gm14gg</task-id>\n</task-notification>"
        for provenance in ({"origin": {"kind": "task-notification"}},
                           {"turnOrigin": "task_notification"}):
            with self.subTest(provenance=provenance):
                self.write(enqueue(notice), dict(prompt(notice, source="system"), **provenance))
                self.run_pass()
                self.assertEqual(self.filed(), [])
                session = self.tailer._sessions[(OC, SID, str(self.path))]
                self.assertEqual(session.waiting, [])
        self.write(prompt("real phone input", source="sdk"))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], ["real phone input"])

    def test_non_prompts_are_not_inputs(self):
        self.seat()
        self.write({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]},
                    "timestamp": at(1)},
                   {"type": "user", "message": {"role": "user", "content": "a summary"}, "timestamp": at(1)},
                   {"type": "queue-operation", "operation": "remove", "timestamp": at(1), "content": "pulled back"},
                   raw="not json\n")
        self.run_pass()
        self.assertEqual(self.filed(), [])


def envelope(body, name="OC_cc.g7", extra=""):
    """A peer's message as the queue rows carry it (0ba14945 lines 638/654, 2b72b887 lines 446/925, 10-7 and 10-8)."""
    return (f'<cross-session-message from="uds:\\\\.\\pipe\\LOCAL\\cc-msg-5d52db85" {extra}from-name="{name}" '
            f'from-mode="prompting">\n{body}\n</cross-session-message>')


PEER_ORIGIN = {"kind": "peer", "from": "uds:x", "msg_id": "m1", "name": "OC_cc.g42", "hopChain": ["687c"],
               "fromMode": "prompting", "body": "ok: restart"}


class PeerMessages(Rig):
    """oc#288: another Claude session's message is not the owner's words."""

    def peers(self):
        return [e for e in self.filed() if e["meta"]["attribution"] in ("peer", "unknown")]

    def test_an_absorbed_peer_message_is_filed_as_the_peer_not_the_owner(self):
        self.seat()
        text = envelope("Report from the kestrel OC (g7): every chrome action asks.")
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.assertEqual(self.owner(), [])
        [ev] = self.peers()
        self.assertEqual((ev["from"], ev["kind"], ev["to"], ev["meta"]["attribution"]), ("room", "system", [OC], "peer"))
        self.assertEqual((ev["meta"]["peer"]["name"], ev["meta"]["peer"]["mode"]), ("OC_cc.g7", "prompting"))
        self.assertIn("OC_cc.g7 (a peer Claude session, not the owner): Report from the kestrel OC (g7)", ev["body"])
        self.assertEqual(ev["meta"]["envelope"], text, "the raw envelope stays beside the extracted body")
        self.assertEqual(ledger.project(self.store, ARC)["jake"], [])

    def test_a_sender_named_the_owner_is_still_a_peer_and_hop_chain_is_kept(self):
        self.seat()
        text = envelope("yes", name="jake", extra='hop-chain="687cc1b6" ')
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.assertEqual(self.owner(), [])
        [ev] = self.peers()
        self.assertEqual(ev["meta"]["peer"]["name"], "jake")
        self.assertEqual(ev["meta"]["peer"]["attrs"]["hop-chain"], "687cc1b6")

    def test_the_envelope_inside_a_pasted_wrapper_is_still_a_peer(self):
        self.seat()
        text = pasted(envelope("x"))
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.assertEqual((len(self.owner()), len(self.peers())), (0, 1))

    def test_a_twice_wrapped_envelope_with_no_provenance_stays_the_owners(self):
        """normal() strips ONE wrapper, once: the tailer normalizes, and peer() takes that text as it is."""
        self.seat()
        text = pasted(pasted(envelope("x"), "b"), "a")
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.assertEqual((len(self.owner()), len(self.peers())), (1, 0))
        self.assertIsNone(prompts.peer(prompts.normal(text)))

    def test_an_envelope_quoted_inside_the_owners_prose_stays_the_owners(self):
        self.seat()
        text = "he sent this: " + envelope("x") + " and I disagree"
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.assertEqual([e["body"] for e in self.owner()], [text])
        self.assertEqual(self.peers(), [])

    def test_a_human_origin_prompt_quoting_a_whole_envelope_is_the_owners(self):
        self.seat()
        text = envelope("x")
        self.write(dict(prompt(text), origin={"kind": "human"}))
        self.run_pass()
        [ev] = self.owner()
        self.assertEqual((ev["body"], ev["meta"]["origin_kind"]), (text, "human"))
        self.assertIn(ev["id"], [j["id"] for j in ledger.project(self.store, ARC)["jake"]])

    def test_a_malformed_envelope_is_unknown_never_the_owners(self):
        self.seat()
        for label, text in (("no close", '<cross-session-message from="u" from-name="a">\nbody'),
                            ("a second close", envelope("a\n</cross-session-message>\nb"))):
            with self.subTest(label):
                self.write(enqueue(text), absorbed(text))
                self.run_pass()
                self.assertEqual(self.owner(), [])
        self.assertEqual([e["meta"]["attribution"] for e in self.peers()], ["unknown", "unknown"])

    def test_peer_origin_outranks_the_text_with_no_envelope_and_when_queued(self):
        self.seat()
        self.write(enqueue("ok: restart"), dequeue(), dict(prompt("ok: restart", "queued"), origin=PEER_ORIGIN),
                   dict(prompt("and another", "sdk"), turnOrigin="peer"))
        self.run_pass()
        self.assertEqual(self.owner(), [])
        names = [e["meta"]["peer"]["name"] for e in self.peers()]
        self.assertEqual(names, ["OC_cc.g42", ""])

    def test_the_idle_chair_peer_record_is_meta_and_stays_unfiled(self):
        """2b72b887 lines 925-927: enqueue, dequeue, then an isMeta user record, promptSource system, origin peer."""
        self.seat()
        text = envelope("ok: restart")
        lead = "Another Claude session sent a message:\n" + text + "\n\nThis came from another Claude session."
        self.write(enqueue(text), dequeue(), dict(prompt(lead, "system"), isMeta=True, origin=PEER_ORIGIN, turnOrigin="peer"))
        self.run_pass()
        self.assertEqual(self.filed(), [])

    def test_a_second_pass_files_the_peer_once(self):
        self.seat()
        text = envelope("x")
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.run_pass(self.new_tailer())
        self.assertEqual(len(self.peers()), 1)

    def test_a_peer_message_the_room_typed_is_still_subtracted(self):
        self.seat()
        text = envelope("x")
        self.occ.deliver(OC, text)
        self.write(enqueue(text), absorbed(text))
        self.run_pass()
        self.assertEqual(self.filed(), [])


class TheLedgerReadsPeersAsNotTheOwner(Rig):
    def history(self, body, **meta):
        return db.record(self.log, self.store, frm="jake", to=[OC], kind="say", arc=ARC, body=body,
                         meta=dict({"event": prompts.EVENT, "key": f"k{body[:6]}{len(meta)}"}, **meta))

    def test_a_row_filed_before_the_fix_is_screened_by_its_envelope_and_a_plain_one_is_not(self):
        old = self.history(envelope("old peer"), attribution="jake")
        plain = self.history("The owner typed this", attribution="jake")
        cockpit = db.record(self.log, self.store, frm="jake", to=[OC], kind="say", arc=ARC, body=envelope("cockpit quoting"))
        ids = [j["id"] for j in ledger.project(self.store, ARC)["jake"]]
        self.assertEqual(ids, [plain["id"], cockpit["id"]], "only the vendor_prompt envelope row leaves; the cockpit's own say stays")
        self.assertNotIn(old["id"], ids)
        words = "\n".join(ledger._words(ledger.project(self.store, ARC), 10, 10000))
        self.assertNotIn("old peer", words)


class WitnessSnapshot(unittest.TestCase):
    """G11 diagnostic: prompts.witness_snapshot is one read past an offset, counted by the rules prompt_seen and activity_seen use,
    with no record content, None for what could not be read, and a named read category."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "proj-slug", "s.jsonl")
        os.makedirs(os.path.dirname(self.path))

    def write(self, *records, tail=b""):
        with open(self.path, "wb") as fh:
            fh.write(b"".join(json.dumps(r).encode() + b"\n" for r in records) + tail)

    def test_counts_use_the_same_rules_as_the_witnesses_and_agree_with_them(self):
        old = {"type": "user", "promptSource": "typed", "timestamp": "T0", "message": {"content": "before the offset"}}
        self.write(old)
        offset = os.path.getsize(self.path)
        self.write(old, {"type": "user", "promptSource": "typed", "timestamp": "T1", "message": {"content": "SECRET one"}},
                   {"type": "user", "message": {"content": [{"type": "tool_result"}]}},          # not an input
                   {"type": "assistant", "message": {"content": []}},
                   {"type": "queue-operation", "operation": "enqueue", "content": "queued", "timestamp": "T2"},
                   tail=b'{"type": "assis')
        s = prompts.witness_snapshot(self.path, offset)
        self.assertEqual((s["read"], s["inputs"], s["assistant"], s["enqueue"], s["first_input_ts"]), ("ok", 1, 1, 1, "T1"))
        self.assertEqual((s["partial_tail"], s["bytes_sampled"], s["offset"]), (len(b'{"type": "assis'), os.path.getsize(self.path) - offset, offset))
        self.assertEqual((s["prompt_seen"], s["activity_seen"]), (prompts.prompt_seen(self.path, offset, None), prompts.activity_seen(self.path, offset)))
        self.assertNotIn("SECRET", json.dumps(s))

    def test_a_missing_file_is_named_and_its_counts_are_unavailable_not_zero(self):
        s = prompts.witness_snapshot(self.path, 5)
        self.assertEqual((s["read"], s["inputs"], s["partial_tail"], s["prompt_seen"], s["bytes_sampled"]), ("missing", None, None, None, None))
        self.assertEqual(s["path_slug"], "proj-slug")
        self.assertEqual(len(s["path_digest"]), 16)

    def test_another_oserror_is_named_error_and_an_offset_past_the_end_reads_nothing(self):
        self.write({"type": "assistant"})
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            self.assertEqual(prompts.witness_snapshot(self.path, 0)["read"], "error")
        s = prompts.witness_snapshot(self.path, os.path.getsize(self.path) + 50)
        self.assertEqual((s["read"], s["bytes_sampled"], s["inputs"], s["size_now"] < s["offset"]), ("ok", 0, 0, True))


if __name__ == "__main__":
    unittest.main()
