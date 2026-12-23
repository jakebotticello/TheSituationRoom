"""Slice 6: the chair's librarian, against a STUB stdio MCP process.

🔴 No live `boot` anywhere here: a real one mints a session and pollutes pairs(). The stub speaks the
same JSON-RPC, and the refusal parser is tested against the librarian's REAL text, captured 2026-09-20
by canon/evidence/declare_probe.py.

    python -m unittest discover -s room/tests -t .
"""
import io
import json
import pathlib
import sys
import tempfile
import types
import unittest
import unittest.mock

from room import librarian
from room.librarian import Librarian, LibrarianError, seat_chair

# The real refusal, verbatim from the probe run at 22:39 on 2026-09-20: an unknown sid, returned with
# isError FALSE and an ERROR: prefix. Shortened only at the end.
REAL_REFUSAL = ("ERROR: unknown session id 's-00000000'. declare() takes the id from your boot return "
                "('===== SESSION ID: s-xxxxxxxx =====').")
STUB = r'''
import json, sys
BOOT1 = ("===== PART 1 OF 2 · boot · chars 1-10 of 20 · payload hash abc =====\n"
         "Next: boot('tsar', sid='s-11112222', part=2)\n"
         "⚠ You have not read this result until you have read every part.\n"
         "body one\n\n===== SESSION ID: s-11112222 =====\nCarry this id for the whole session.")
BOOT2 = "===== PART 2 OF 2 · boot · chars 11-20 of 20 · payload hash abc =====\nbody two"
CALLS = []

def reply(i, text, is_error=False):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": i,
                                 "result": {"content": [{"type": "text", "text": text}], "isError": is_error}}) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    m, i = msg.get("method"), msg.get("id")
    if m == "initialize":
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": i, "result": {"serverInfo": {"name": "stub", "version": "0"}}}) + "\n")
        sys.stdout.flush()
    elif m == "tools/call":
        name = msg["params"]["name"]
        args = msg["params"].get("arguments", {})
        CALLS.append((name, args))
        if name == "boot":
            reply(i, BOOT2 if args.get("part") == 2 else BOOT1)
        elif name == "declare":
            if MODE == "refuse":
                reply(i, "ERROR: unknown session id 's-11112222'.")          # isError stays FALSE
            else:
                sys.stderr.write(json.dumps(args) + "\n"); sys.stderr.flush()
                reply(i, "===== DECLARED · " + str(args.get("sid")) + " =====")
        else:
            reply(i, "ERROR: no tool " + name)
'''


def stub_entry(tmp, mode="ok", head=""):
    p = pathlib.Path(tmp) / f"stub_{mode}{'x' if head else ''}.py"
    p.write_text(f'MODE = {mode!r}\n{head}\n{STUB}', encoding="utf-8")
    return {"command": sys.executable, "args": [str(p)]}


class Parsing(unittest.TestCase):
    def test_the_real_refusal_is_a_failure_despite_isError_false(self):
        self.assertTrue(librarian.is_refusal(REAL_REFUSAL))
        self.assertTrue(librarian.is_refusal("  " + REAL_REFUSAL))
        self.assertFalse(librarian.is_refusal("===== DECLARED · s-1 =====\nan ERROR: in the body"))
        self.assertFalse(librarian.is_refusal(None))

    def test_the_session_id_is_read_off_the_boot_header(self):
        self.assertEqual(librarian.parse_sid("x\n===== SESSION ID: s-09ad9591 =====\ny"), "s-09ad9591")
        self.assertEqual(librarian.parse_sid("=====  session id:  s-abc123  ====="), "s-abc123")
        self.assertIsNone(librarian.parse_sid("no id here"))


class Replies(unittest.TestCase):
    """P55-16 F6: each stdout line is parsed once, however many calls and ticks wait on the same process."""

    @staticmethod
    def lib(*lines):
        lib = Librarian({"command": "stub"})
        lib.proc = types.SimpleNamespace(poll=lambda: None, stdin=io.StringIO())
        lib._lines.extend(lines)
        return lib

    @staticmethod
    def answer(i, **body):
        return json.dumps({"jsonrpc": "2.0", "id": i, **body}) + "\n"

    def test_every_line_is_parsed_once_across_calls_and_out_of_order_replies_are_found(self):
        lib = self.lib("not json\n", self.answer(2, result={"n": 2}), '{"method": "note"}\n', self.answer(1, result={"n": 1}))
        with unittest.mock.patch.object(librarian.json, "loads", wraps=json.loads) as loads:
            self.assertEqual(lib._rpc("a", {}), {"n": 1})              # id 1: the reply behind a bad line, a later id and a notification
            self.assertEqual(loads.call_count, 4)
            self.assertEqual(lib._rpc("b", {}), {"n": 2})              # id 2 was parsed on the first call: no new parse
            self.assertEqual(loads.call_count, 4)
            self.assertEqual(lib._replies, {}, "a reply is dropped once its call takes it")
            lib._lines.append(self.answer(3, result={"n": 3}))
            self.assertEqual(lib._rpc("c", {}), {"n": 3})
            self.assertEqual(loads.call_count, 5, "one new line, one new parse")

    def test_a_call_parses_no_further_than_its_own_reply_and_keeps_nothing_decoded_it_did_not_need(self):
        lib = self.lib(*(self.answer(i, result={"n": i}) for i in (1, 2, 3)))
        with unittest.mock.patch.object(librarian.json, "loads", wraps=json.loads) as loads:
            self.assertEqual(lib._rpc("a", {}), {"n": 1})
            self.assertEqual((loads.call_count, lib._replies), (1, {}))
            self.assertEqual(lib._rpc("b", {}), {"n": 2})
            self.assertEqual(loads.call_count, 2)

    def test_the_first_reply_for_an_id_wins_and_an_error_reply_raises(self):
        lib = self.lib(self.answer(1, result={"n": "first"}), self.answer(1, result={"n": "second"}),
                       self.answer(2, error={"message": "bad"}))
        self.assertEqual(lib._rpc("a", {}), {"n": "first"})
        with self.assertRaisesRegex(LibrarianError, "b: .*bad"):
            lib._rpc("b", {})


class Stub(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_boot_reads_every_part_then_declares(self):
        out = seat_chair("c1", "24d0b438-eb8f-43f3-ac4f-75e3f64ba8bd", "HARNESS_tsar",
                         entry=stub_entry(self.tmp))
        self.assertEqual((out["chair"], out["sid"], out["parts"], out["declared"]), ("c1", "s-11112222", 2, True))
        self.assertIn("DECLARED", out["text"])

    def test_the_declaration_carries_the_chair_and_its_harness_id(self):
        lib = Librarian(stub_entry(self.tmp)).start()
        try:
            seat_chair("c1", "HARNESS-UUID", "HARNESS_tsar", session="S1", librarian=lib)
            sent = json.loads([l for l in lib._err if l.strip().startswith("{")][-1])
        finally:
            lib.close()
        self.assertEqual(sent["instance"], "c1")
        self.assertEqual(sent["harness_id"], "HARNESS-UUID")
        self.assertEqual((sent["seat"], sent["arc"], sent["sid"]), ("CC", "HARNESS_tsar", "s-11112222"))
        self.assertNotIn("", sent.values())                      # empty fields are dropped, not sent

    def test_a_refusal_raises_with_the_librarians_own_words(self):
        with self.assertRaises(LibrarianError) as cm:
            seat_chair("c1", "uuid", "HARNESS_tsar", entry=stub_entry(self.tmp, "refuse"))
        self.assertIn("unknown session id", str(cm.exception))

    def test_a_boot_with_no_session_id_is_a_failure_not_a_declare(self):
        head = "import re\n"      # the stub's BOOT1 is rewritten below to drop the SESSION ID line
        entry = stub_entry(self.tmp, "ok", head)
        p = pathlib.Path(entry["args"][0])
        p.write_text(p.read_text(encoding="utf-8").replace('\\n\\n===== SESSION ID: s-11112222 =====\\nCarry this id for the whole session.', ''),
                     encoding="utf-8")
        with self.assertRaises(LibrarianError) as cm:
            seat_chair("c1", "uuid", "HARNESS_tsar", entry=entry)
        self.assertIn("SESSION ID", str(cm.exception))

    def test_a_dead_process_is_named_not_hung(self):
        p = pathlib.Path(self.tmp) / "dies.py"
        p.write_text("import sys\nsys.stderr.write('boom\\n')\nsys.exit(3)\n", encoding="utf-8")
        with self.assertRaises(LibrarianError) as cm:
            seat_chair("c1", "uuid", "HARNESS_tsar", entry={"command": sys.executable, "args": [str(p)]})
        self.assertRegex(str(cm.exception), r"exited|not running|no answer")

    def test_a_missing_binary_and_a_bad_entry_are_named(self):
        for entry in ({"command": str(pathlib.Path(self.tmp) / "nope.exe")}, {}, {"command": ""}):
            with self.subTest(entry=entry), self.assertRaises(LibrarianError):
                seat_chair("c1", "uuid", "HARNESS_tsar", entry=entry)

    def test_it_refuses_without_a_chair_or_a_harness_id(self):
        for chair, hid in (("", "uuid"), ("c1", ""), ("c1", None)):
            with self.subTest(chair=chair, hid=hid), self.assertRaises(LibrarianError):
                seat_chair(chair, hid, "HARNESS_tsar", entry=stub_entry(self.tmp))


if __name__ == "__main__":
    unittest.main()
