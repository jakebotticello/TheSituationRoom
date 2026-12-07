"""orch#53 S5: the product canon server's `pairs` board (room/canon_pairs.py) against the legacy librarian's own source on one fixture.

The fixture is a relay root with real arc folders, a store of declarations, a Claude registry record for a live process (this one), a
Codex rollout, a transcript and a doorbell heartbeat, the clock pinned. The oracle is skipped when c:\\claude-MCP is not on the machine.
The deliberate difference is asserted: no `processes` key and no "librarian processes" line."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from room import canon_decls, canon_pairs, canon_serve
from room.tests.test_canon_serve import NOW, ORACLE, FixedClock, load_oracle

CODEX_THREAD = "0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
CC_UUID = "aabbccdd-1111-2222-3333-444455556666"


def stamp(path, seconds_ago):
    when = NOW.timestamp() - seconds_ago
    os.utime(path, (when, when))
    return path


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.base = base = Path(cls.tmp.name)
        cls.relay, cls.claude, cls.codex, cls.projects = base / "relay", base / "claude_sessions", base / "codex", base / "cc_projects"
        cls.heartbeat = write(base / "hb.json", json.dumps({"utc": "2026-10-19T14:59:30Z", "pid": 99}))
        arc = cls.relay / "P_one"
        for name in ("from_oc_to_all_1.md", "from_cc2_to_cc1_2.md", "from_cc1_to_oc_3.md", "from_cc1_to_all_4.md"):
            stamp(write(arc / "inbox" / name, f"# {name}\n"), 600)
        write(arc / "inbox" / "from_oc_to_all_1.md.cc1.read", "")
        stamp(write(arc / "to-cw" / "from_cc_to_cw_1.md", f"relay-session: x [{CC_UUID}]\n# Fix the board\nbody\n"), 300)
        stamp(write(arc / "to-cw" / "from_cc_to_cw_2.md", f"relay-session: x [{CC_UUID}]\n# Newer\n"), 100)
        stamp(write(arc / "to-cc" / "from_cw_to_cc_1.md", "# Question\n"), 200)
        write(arc / "read" / "from_cc_to_cw_0.md", "relay-session: x [deadbeef-0000]\n# Old\n")
        (cls.relay / "_expired" / "inbox").mkdir(parents=True)
        (cls.relay / ".dot" / "inbox").mkdir(parents=True)
        (cls.relay / "plain").mkdir(parents=True)
        (cls.relay / "P_two" / "inbox").mkdir(parents=True)
        stamp(write(cls.projects / "slug" / f"{CC_UUID}.jsonl",
                    json.dumps({"type": "summary", "summary": "Board fix"}) + "\n" + json.dumps({"type": "assistant"}) + "\n"), 90)
        stamp(write(cls.codex / "2026" / f"rollout-{CODEX_THREAD}.jsonl", "{}\n"), 45)
        started = canon_pairs._process_started(os.getpid())
        write(cls.claude / "live.json", json.dumps({"sessionId": "hLive", "pid": os.getpid(), "procStart": started, "name": "oc-seat",
                                                    "updatedAt": int((NOW.timestamp() - 30) * 1000), "bridgeSessionId": "session_abc"}))
        write(cls.claude / "dead.json", json.dumps({"sessionId": "hDead", "pid": 999999, "procStart": 1}))
        cls.store = {
            "s1": {"instance": "codex", "last_call_utc": "2026-10-19T14:50:00Z", "last_tool": "declare", "heartbeat": False,
                   "decl": {"arc": "P_one", "seat": "OC", "instance": "oc", "harness_id": "hLive", "session": "S9", "what_for": "orchestrate",
                            "what_for_utc": "2026-10-19T14:00:00Z", "declared_utc": "2026-10-19T14:00:00Z"}},
            "s2": {"instance": "codex", "last_call_utc": "2026-10-19T12:00:00Z", "last_tool": "boot", "heartbeat": True,
                   "decl": {"arc": "P_one", "seat": "CC", "instance": "cc1", "harness_id": "hDead", "declared_utc": "2026-10-19T11:00:00Z"}},
            "s3": {"decl": {"arc": "P_one", "seat": "CC", "instance": "cc1", "harness_id": "hLive", "declared_utc": "2026-10-19T09:00:00Z"}},
            "s4": {"instance": "codex", "decl": {"arc": "P_one", "seat": "CX", "instance": "cx1", "harness_id": CODEX_THREAD.upper(),
                                                 "declared_utc": "2026-10-19T13:00:00Z", "what_for": "review"}},
            "s5": {"decl": {"arc": "P_one", "seat": "CX", "instance": "cx2", "declared_utc": "2026-10-19T13:30:00Z"}},
            "s6": {"decl": {"arc": "P_one", "seat": "CC", "declared_utc": "2026-10-19T13:30:00Z"}},               # no instance: not a seat
            "s7": {"decl": {"seat": "CC", "instance": "gone", "undeclared_from_arc": "P_one"}},                  # undeclared: no arc
            "s8": {"seen": {}, "anchors": 2},                                                                      # not a declaration
        }
        cls.patches = [mock.patch.object(canon_pairs, name, value) for name, value in (
            ("CLAUDE_REGISTRY_ROOT", cls.claude), ("CODEX_SESSIONS_ROOT", cls.codex), ("CC_PROJECTS_ROOT", cls.projects),
            ("DOORBELL_HEARTBEAT", cls.heartbeat), ("datetime", FixedClock), ("_max_part_chars", lambda: 10 ** 6))]
        cls.patches += [mock.patch.object(canon_serve, "_max_part_chars", lambda: 10 ** 6), mock.patch.object(canon_pairs, "_stamp", lambda t: None),
                        mock.patch.object(canon_decls, "relay_root", lambda: cls.relay)]
        for patch in cls.patches:
            patch.start()
            cls.addClassCleanup(patch.stop)
        cls.decls = canon_decls.Decls(base / "machine")
        cls.decls.folder.mkdir()
        cls.decls.path.write_text(json.dumps(cls.store), encoding="utf-8")
        patch = mock.patch.object(canon_decls, "STORE", [cls.decls])
        patch.start()
        cls.addClassCleanup(patch.stop)


class Board(Fixture):
    def doc(self):
        return json.loads(canon_pairs.pairs("json"))

    def test_only_arc_folders_make_rows_newest_first_and_each_seat_is_projected(self):
        doc = self.doc()
        self.assertEqual([r["arc"] for r in doc["rows"]], ["P_one", "P_two"])               # not _expired, .dot or plain
        seats = {s["instance"]: s for s in doc["rows"][0]["seats"]}
        self.assertEqual(sorted(seats), ["cc1", "cx1", "cx2", "oc"])                       # no instance, no arc, no declaration: no seat
        self.assertEqual((seats["oc"]["wake_address"], seats["oc"]["name"]), ("session_abc", "oc-seat"))
        self.assertEqual(seats["cc1"]["declarations"], 2)
        self.assertEqual(seats["cc1"]["wake_address"], "session_abc")                       # the older s3 has the live address and wins
        self.assertEqual(seats["cx1"]["wake_address"], CODEX_THREAD.upper())
        self.assertEqual(seats["cx2"]["address_note"], "no harness_id declared")
        self.assertEqual(seats["oc"]["unread"], 2)                                          # oc: from_cc2_to_cc1 is not for it; cc1_to_oc and cc1_to_all
        self.assertNotIn("processes", doc)
        self.assertEqual(doc["doorbell"]["pid"], 99)

    def test_the_text_board(self):
        text = canon_pairs.pairs()
        self.assertIn("P_one  · newest ", text)
        self.assertIn("NOT WAKEABLE: no harness_id declared", text)
        self.assertIn("doorbell heartbeat: observed at 2026-10-19T14:59:30Z, age 30s, pid 99", text)
        self.assertNotIn("librarian processes", text)
        self.assertTrue(text.rstrip().endswith("delivery ceiling 1,000,000 chars"))

    def test_an_empty_store_says_so_and_a_corrupt_one_fails_loud(self):
        self.decls.path.write_text("{}", encoding="utf-8")
        self.addCleanup(self.decls.path.write_text, json.dumps(self.store), encoding="utf-8")
        self.assertIn("(no arc has a live declaration)", canon_pairs.pairs())
        self.decls.path.write_text("{bad", encoding="utf-8")
        with self.assertRaises(canon_decls.StoreError):
            canon_pairs.pairs()

    def test_nothing_is_written(self):
        before = {p: p.read_bytes() for p in self.base.rglob("*") if p.is_file()}
        canon_pairs.pairs()
        canon_pairs.pairs("json")
        self.assertEqual({p: p.read_bytes() for p in self.base.rglob("*") if p.is_file()}, before)


@unittest.skipUnless(ORACLE.is_file(), "the legacy librarian's canon_librarian.py is not on this machine")
class Parity(Fixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sources = write(cls.base / "canon_sources.json", json.dumps({"mailbox": {"root": str(cls.relay)}}))
        cls.old = load_oracle(sources, cls.base / "old.log", cls.base / "no_hb.json")
        cls.old_sessions = write(cls.base / "anchor_sessions.json", json.dumps(cls.store))
        for name, value in (("ANCHOR_SESSIONS", cls.old_sessions), ("CLAUDE_REGISTRY_ROOT", cls.claude), ("CODEX_SESSIONS_ROOT", cls.codex),
                            ("CC_PROJECTS_ROOT", cls.projects), ("DOORBELL_HEARTBEAT", cls.heartbeat), ("_process_census", lambda: []),
                            ("_max_part_chars", lambda: 10 ** 6)):
            patch = mock.patch.object(cls.old, name, value)
            patch.start()
            cls.addClassCleanup(patch.stop)

    def test_the_json_document_matches_but_for_the_process_census(self):
        old = json.loads(self.old.pairs("json"))
        self.assertEqual(old.pop("processes"), [])
        self.assertEqual(json.loads(canon_pairs.pairs("json")), old)

    def test_the_text_board_matches_byte_for_byte(self):
        self.assertEqual(canon_pairs.pairs(), self.old.pairs())


if __name__ == "__main__":
    unittest.main()
