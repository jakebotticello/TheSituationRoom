"""P18-13 S3: the native mod's file control channel, room side (room/native_ctl.py).

    python -m unittest room.tests.test_native_ctl
"""
import json
import os
import tempfile
import unittest

from room import native_ctl
from room.native_ctl import Control
from room.writes import RoomError

NONCE = "a" * 32


class Rig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.gdir = os.path.join(self._tmp.name, "oc1", "g3")
        self.root = os.path.join(self.gdir, native_ctl.DIR)
        os.makedirs(self.root)
        self.calls, self.now = [], 1000.0
        self.control = Control(self.handle, clock=lambda: self.now)
        self.refuse = None

    def handle(self, op, chair, generation, body):
        self.calls.append((op, chair, generation, body))
        if self.refuse:
            raise RoomError(409, self.refuse)
        return {"echo": op}

    def req(self, seq, op="status", generation=3, body=None, raw=None):
        path = os.path.join(self.root, f"req-{NONCE}-{seq:08d}.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(raw if raw is not None else json.dumps(
                {"nonce": NONCE, "seq": seq, "generation": generation, "op": op, "body": body if body is not None else {"v": 1}}))
        return path

    def resp(self, seq):
        with open(os.path.join(self.root, f"resp-{NONCE}-{seq:08d}.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def scan(self):
        return self.control.scan("oc1", 3, self.gdir)


class Answering(Rig):
    def test_a_request_is_handled_once_answered_by_rename_and_removed(self):
        path = self.req(1, "claim", body={"session_id": "s", "epoch": 2})
        got = self.scan()
        self.assertEqual((got["answered"], got["bad"]), (1, 0))
        self.assertEqual(self.calls, [("claim", "oc1", 3, {"session_id": "s", "epoch": 2})])
        self.assertEqual(self.resp(1), {"ok": True, "result": {"echo": "claim"}})
        self.assertFalse(os.path.exists(path))
        self.assertEqual([n for n in os.listdir(self.root) if n.endswith(".tmp")], [])      # renamed into place

    def test_a_request_whose_response_is_already_there_is_not_handled_again(self):
        """A crash between the response write and the request delete must not run a claim twice."""
        path = self.req(1)
        with open(os.path.join(self.root, f"resp-{NONCE}-00000001.json"), "w", encoding="utf-8") as fh:
            json.dump({"ok": True, "result": {"echo": "first"}}, fh)
        self.scan()
        self.assertEqual(self.calls, [])
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.resp(1)["result"], {"echo": "first"})

    def test_a_refusal_is_answered_by_name_never_left_unanswered(self):
        self.refuse = "native/claim: wrong epoch 1, the room is at 2"
        self.req(1, "claim")
        self.scan()
        self.assertEqual(self.resp(1), {"ok": False, "error": self.refuse})

    def test_an_unknown_op_a_bad_body_and_a_foreign_generation_are_refused_and_not_handled(self):
        self.req(1, "mark_read")
        self.req(2, raw=json.dumps({"op": "status", "generation": 3, "body": []}))
        self.req(3, generation=2)
        self.scan()
        self.assertEqual(self.calls, [])
        for seq, words in ((1, "not a native request"), (2, "not a native request"), (3, "its directory is 3")):
            r = self.resp(seq)
            self.assertFalse(r["ok"])
            self.assertIn(words, r["error"])

    def test_a_handler_that_blows_up_is_named_not_silent(self):
        self.handle = lambda *a: 1 / 0
        self.control.handle = self.handle
        self.req(1)
        self.scan()
        self.assertIn("ZeroDivisionError", self.resp(1)["error"])

    def test_a_torn_request_waits_for_its_writer_then_is_refused_when_old(self):
        path = self.req(1, raw='{"op": "sta')
        os.utime(path, (self.now, self.now))
        self.assertEqual(self.scan()["bad"], 1)
        self.assertTrue(os.path.exists(path))
        self.now += native_ctl.RESP_KEEP_S + 1
        self.assertEqual(self.scan()["answered"], 1)
        self.assertIn("unreadable", self.resp(1)["error"])
        self.assertFalse(os.path.exists(path))

    def test_an_oversize_request_is_refused_unread(self):
        self.req(1, raw=" " * (native_ctl.REQ_MAX + 1))
        self.scan()
        self.assertIn("over", self.resp(1)["error"])
        self.assertEqual(self.calls, [])

    def test_a_pass_answers_at_most_per_pass_requests_and_names_the_rest(self):
        for i in range(1, native_ctl.PER_PASS + 4):
            self.req(i)
        got = self.scan()
        self.assertEqual((got["answered"], got["left"]), (native_ctl.PER_PASS, 3))
        self.assertEqual(self.scan()["answered"], 3)


class Tidy(Rig):
    def test_only_the_newest_response_of_a_load_stays_and_it_goes_when_old(self):
        for seq in (1, 2, 3):
            self.req(seq)
        self.scan()
        self.scan()
        left = sorted(n for n in os.listdir(self.root))
        self.assertEqual(left, [f"resp-{NONCE}-00000003.json"])
        for n in left:
            os.utime(os.path.join(self.root, n), (self.now - native_ctl.RESP_KEEP_S - 5, self.now - native_ctl.RESP_KEEP_S - 5))
        self.scan()
        self.assertEqual(os.listdir(self.root), [])

    def test_a_missing_dir_is_empty_and_nothing_is_created(self):
        gone = os.path.join(self._tmp.name, "oc2", "g1")
        self.assertEqual(self.control.scan("oc2", 1, gone)["state"], "missing")
        self.assertFalse(os.path.exists(gone))


class RunPass(Rig):
    def test_only_mod_on_chairs_with_a_runtime_dir_are_served_and_each_is_its_own_try(self):
        other = os.path.join(self._tmp.name, "oc3", "g1")
        os.makedirs(os.path.join(other, native_ctl.DIR))
        self.req(1)
        handles = {"oc1": {"dir": self.gdir}, "oc2": {"dir": other}, "cx": "not a dict", "oc4": {}}
        out = native_ctl.run_pass(self.control, handles, lambda chair: chair != "oc2")
        self.assertEqual((out["errors"], [c[1] for c in self.calls]), ([], ["oc1"]))
        boom = Control(lambda *a: 1 / 0)
        boom.scan = lambda *a: 1 / 0
        out = native_ctl.run_pass(boom, {"oc1": {"dir": self.gdir}}, lambda chair: True)
        self.assertIn("ZeroDivisionError", out["errors"][0])


if __name__ == "__main__":
    unittest.main()
