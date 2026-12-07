"""Frame MCP calls are approved for the verified occupant and never log image bytes."""
import base64
import pathlib
import struct
import tempfile
import types
import unittest
import zlib
from unittest import mock

from room import db, frame_client, mcp, occupancy
from room.store import Store


TARGET = {"hwnd": 11, "url": "http://127.0.0.1:8787/"}


def tiny_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    return base64.b64encode(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
                            + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00\xff"))
                            + chunk(b"IEND", b"")).decode("ascii")


PNG = tiny_png()


class Approvals:
    workspace_of = staticmethod(lambda chair: "C:/room/" + chair)

    def __init__(self):
        self.calls = []
        self.verdict = {"decision": "allow", "rung": "L1", "reason": "allowed"}
        self.on_decide = lambda: None

    def decide(self, chair, payload, generation):
        self.calls.append((chair, payload, generation))
        self.on_decide()
        return self.verdict


class Client:
    def __init__(self):
        self.calls = []

    def call(self, request):
        self.calls.append(request)
        if request["op"] == "screenshot":
            return {**TARGET, "png": PNG, "width": 100, "height": 80}
        if request["op"] in ("click", "type", "key"):
            return {**TARGET, "action": request["op"], "element": {"tag": "INPUT", "id": "box"},
                    **({"chars": len(request["text"])} if request["op"] == "type" else {})}
        return {"windows": [TARGET]}


class FrameMcp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(Store(), self.log, "T_arc")
        self.ref = types.SimpleNamespace(generation=3, session_id="session-3")
        self.occ = types.SimpleNamespace(ref=lambda chair: self.ref)
        self.room.occupancy = self.occ
        self.approvals = Approvals()
        self.room.frame_approvals = self.approvals
        self.client = Client()
        self.room.frame_client = self.client
        self.who = occupancy.Principal("cxe1", 3)

    def call(self, name, args, who=None):
        return mcp.handle(self.room, who or self.who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                        "params": {"name": name, "arguments": args}})["result"]

    def test_screenshot_uses_approval_then_image_content_without_logging_png(self):
        response = self.call("frame_screenshot", {"target": TARGET})
        self.assertFalse(response["isError"], response)
        self.assertEqual(response["content"][1], {"type": "image", "data": PNG, "mimeType": "image/png"})
        self.assertEqual(self.approvals.calls[0][1]["tool_name"], "FrameScreenshot")
        self.assertEqual(self.approvals.calls[0][1]["session_id"], "session-3")
        self.assertEqual(self.approvals.calls[0][2], 3)
        self.assertEqual(self.client.calls, [{"op": "screenshot", "target": TARGET}])
        self.assertNotIn(PNG, str(self.log.since(0)))
        self.assertNotIn("png", response["structuredContent"])

    def test_malformed_image_has_no_success_receipt(self):
        self.client.call = lambda request: {**TARGET, "png": "cG5n"}
        response = self.call("frame_screenshot", {"target": TARGET})
        self.assertTrue(response["isError"])
        self.assertIn("no valid PNG", response["content"][0]["text"])
        self.assertEqual(self.log.since(0), [])

    def test_denied_or_replaced_occupant_never_calls_frame(self):
        self.approvals.verdict = {"decision": "deny", "rung": "L2", "reason": "no"}
        self.assertTrue(self.call("frame_click", {"target": TARGET, "x": 1, "y": 1})["isError"])
        self.approvals.verdict = {"decision": "allow", "rung": "L2", "reason": "yes"}
        self.approvals.on_decide = lambda: setattr(self, "ref", types.SimpleNamespace(generation=3,
                                                                                        session_id="session-3"))
        self.assertIn("occupant changed", self.call("frame_windows", {})["content"][0]["text"])
        self.assertEqual(self.client.calls, [])

    def steward(self):
        patch = mock.patch.object(mcp.steward, "is_steward_room", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)

    def owner_says(self, body="go look at Settings"):
        return db.record(self.log, self.room.store, frm="jake", to=["room"], kind="say", body=body, arc="T_arc")["id"]

    def frames(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "frame_action"]

    def test_type_and_key_are_the_steward_rooms_only(self):
        for name, args in (("frame_type", {"target": TARGET, "text": "x", "why": "w", "ref": "room:1"}),
                           ("frame_key", {"target": TARGET, "key": "Enter", "why": "w", "ref": "room:1"})):
            with self.subTest(name=name):
                response = self.call(name, args)
                self.assertTrue(response["isError"])
                self.assertIn("Steward room's only", response["content"][0]["text"])
        self.assertEqual((self.client.calls, self.approvals.calls), ([], []))
        self.assertEqual({e["meta"]["result"] for e in self.frames()}, {"refused"})

    def test_why_and_ref_are_refused_by_name_outside_the_steward_room(self):
        response = self.call("frame_click", {"target": TARGET, "x": 1, "y": 1, "why": "w", "ref": "room:1"})
        self.assertIn("Steward room only", response["content"][0]["text"])
        self.assertEqual(self.client.calls, [])
        self.assertFalse(self.call("frame_click", {"target": TARGET, "x": 1, "y": 1})["isError"])   # no why/ref: as before

    def test_steward_room_input_needs_why_and_a_ref_that_is_an_owner_message_in_this_log(self):
        self.steward()
        owner_msg = self.owner_says()
        seat = db.record(self.log, self.room.store, frm="cxe1", to=["room"], kind="say", body="hi", arc="T_arc")["id"]
        base = {"target": TARGET, "x": 1, "y": 1}
        for label, extra, fragment in (("no why, no ref", {}, "why is required"),
                                       ("blank why", {"why": "  ", "ref": owner_msg}, "why is required"),
                                       ("long why", {"why": "w" * 301, "ref": owner_msg}, "why is required"),
                                       ("no ref", {"why": "look"}, "ref is required"),
                                       ("unknown id", {"why": "look", "ref": "room:99999999"}, "ref is required"),
                                       ("not a message id", {"why": "look", "ref": "yesterday"}, "ref is required"),
                                       ("a seat's message", {"why": "look", "ref": seat}, "ref is required")):
            with self.subTest(label):
                response = self.call("frame_click", {**base, **extra})
                self.assertTrue(response["isError"])
                self.assertIn(fragment, response["content"][0]["text"])
        self.assertEqual((self.client.calls, self.approvals.calls), ([], []))      # refused before the gate and the broker
        self.assertEqual(len([e for e in self.frames() if e["meta"]["result"] == "refused"]), 7)

    def test_steward_type_reaches_the_broker_without_why_and_ref_and_the_receipt_never_holds_the_text(self):
        self.steward()
        owner_msg = self.owner_says()
        secret = "tuesday-bagel-7731"
        response = self.call("frame_type", {"target": TARGET, "text": secret, "why": "fill the filter", "ref": owner_msg})
        self.assertFalse(response["isError"], response)
        self.assertEqual(self.client.calls, [{"op": "type", "target": TARGET, "text": secret}])   # the broker gets only its fields
        done = response["structuredContent"]
        self.assertEqual((done["chars"], done["why"], done["direction_ref"]), (len(secret), "fill the filter", owner_msg))
        self.assertIn("standing G90", done["authority"])
        self.assertNotIn(secret, str(self.log.since(0)))                     # not in the receipt row, nor anywhere in the log
        self.assertNotIn(secret, str(self.approvals.calls))                  # nor in the approval record
        self.assertEqual(self.approvals.calls[0][1]["tool_input"]["chars"], len(secret))
        self.assertNotIn("text", self.approvals.calls[0][1]["tool_input"])
        self.assertEqual(self.approvals.calls[0][1]["tool_name"], "FrameType")
        row = self.frames()[-1]
        self.assertIn(owner_msg, row["body"])
        self.assertIn("standing G90", row["body"])
        self.assertEqual(row["meta"]["direction_ref"], owner_msg)

    def test_steward_key_and_click_pass_with_a_ref_and_a_broker_refusal_is_logged_with_its_reason(self):
        self.steward()
        owner_msg = self.owner_says()
        self.assertFalse(self.call("frame_key", {"target": TARGET, "key": "Enter", "why": "submit", "ref": owner_msg})["isError"])
        self.assertFalse(self.call("frame_click", {"target": TARGET, "x": 1, "y": 1, "why": "open", "ref": int(owner_msg[5:])})["isError"])

        def refuse(request):
            raise frame_client.FrameUnavailable("input refused: a password or one-time-code field")
        self.client.call = refuse
        response = self.call("frame_click", {"target": TARGET, "x": 1, "y": 1, "why": "open", "ref": owner_msg})
        self.assertIn("password or one-time-code", response["content"][0]["text"])
        last = self.frames()[-1]["meta"]
        self.assertEqual((last["result"], last["why"], last["direction_ref"]), ("refused", "open", owner_msg))
        self.assertIn("password or one-time-code", last["reason"])

    def test_steward_room_reads_need_neither_why_nor_ref_and_refuse_them(self):
        self.steward()
        self.assertFalse(self.call("frame_windows", {})["isError"])
        self.assertIn("does not take ['why']", self.call("frame_screenshot", {"target": TARGET, "why": "x"})["content"][0]["text"])

    def test_unverified_principal_or_missing_gate_refuses(self):
        self.assertIn("verified current occupant", self.call("frame_windows", {}, who="cxe1")["content"][0]["text"])
        self.room.frame_approvals = None
        self.assertIn("approval gate", self.call("frame_windows", {})["content"][0]["text"])
        self.assertEqual(self.client.calls, [])


if __name__ == "__main__":
    unittest.main()
