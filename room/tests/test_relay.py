"""RelayScanner's per-arc skip (oc#112): an arc whose folder mtimes haven't moved, and that owes no Desk import, is not
re-walked, and the events and arc rows it yields match a full scan of the same tree.

    python -m unittest room.tests.test_relay
"""
import collections
import copy
import http.client
import json
import os
import pathlib
import pickle
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

from room import bridge, db, desk, ledger, mcp, relay
from room.server import make_server
from room.store import Store

ARC, OTHER = "A_one", "B_two"


class FakeStore:
    def __init__(self):
        self.events, self.arcs = {}, []

    def upsert_event(self, ev):
        self.events[ev["id"]] = ev

    def set_arcs(self, arcs):
        self.arcs = arcs

    def set_error(self, key, value):
        pass


def put(root, arc, folder, name, body="hello"):
    p = pathlib.Path(root) / arc / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\nrelay-kind: report\n---\n\n{body}\n", encoding="utf-8")
    return p


class PendingThenFilled(unittest.TestCase):
    """G125: the boot no longer scans before the bind, so a store holds no arcs and no events until the first scan ends."""

    def test_a_store_is_empty_before_the_first_scan_and_filled_after_it(self):
        with tempfile.TemporaryDirectory() as root:
            put(root, ARC, "inbox", "from_a_to_b_1.md")
            store = FakeStore()
            scanner = relay.RelayScanner(store, root=root)
            self.assertEqual(store.arcs, [])
            self.assertEqual(store.events, {})
            scanner.scan()
            self.assertEqual([row["arc"] for row in store.arcs], [ARC])
            self.assertIn(f"relay:{ARC}/from_a_to_b_1.md", store.events)


class ScanSkip(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name
        os.makedirs(os.path.join(self.root, ARC, "read"))
        put(self.root, ARC, "inbox", "from_a_to_b_1.md")
        put(self.root, OTHER, "inbox", "from_a_to_b_1.md")
        self.store = FakeStore()
        self.scanner = relay.RelayScanner(self.store, root=self.root)
        self.scan()

    def tearDown(self):
        self._tmp.cleanup()

    def scan(self):
        """One pass, then the Desk import that clears dirty_arcs (the daemon does both each tick)."""
        self.scanner.scan()
        self.scanner.dirty_arcs.clear()

    def walked(self):
        """The arcs one pass re-read files in."""
        with mock.patch.object(self.scanner, "_read", wraps=self.scanner._read) as read:
            self.scan()
        return sorted({pathlib.Path(c.args[0]).parts[-3] for c in read.call_args_list})

    def test_an_unchanged_tree_is_not_re_walked(self):
        self.assertEqual(self.walked(), [])

    def test_only_the_arc_with_a_new_file_is_re_walked(self):
        put(self.root, ARC, "inbox", "from_a_to_b_2.md")
        self.assertEqual(self.walked(), [ARC])
        self.assertIn(f"relay:{ARC}/from_a_to_b_2.md", self.store.events)

    def test_an_arc_still_owing_its_desk_import_is_re_walked(self):
        self.scanner.dirty_arcs.add(OTHER)
        self.assertEqual(self.walked(), [OTHER])

    def test_an_incremental_scan_matches_a_full_scan_through_a_move_and_a_marker(self):
        put(self.root, ARC, "inbox", "from_a_to_all_2.md")
        self.scan()
        os.replace(os.path.join(self.root, ARC, "inbox", "from_a_to_b_1.md"), os.path.join(self.root, ARC, "read", "from_a_to_b_1.md"))
        self.scan()
        put(self.root, ARC, "inbox", "from_a_to_all_2.md.b.read", "")
        self.scan()
        fresh_store = FakeStore()
        fresh = relay.RelayScanner(fresh_store, root=self.root)
        fresh.scan()
        self.assertEqual(self.scanner._fingerprint, fresh._fingerprint)
        self.assertEqual(self.store.arcs, fresh_store.arcs)
        self.assertEqual({k: v["read_by"] for k, v in self.store.events.items()},
                         {k: v["read_by"] for k, v in fresh_store.events.items()})

    def test_a_new_arc_is_seen_at_once(self):
        put(self.root, "C_three", "inbox", "from_a_to_b_1.md")
        self.scan()
        self.assertIn("C_three", [row["arc"] for row in self.store.arcs])

    def test_an_edit_in_place_is_picked_up_by_the_periodic_full_rescan(self):
        path = put(self.root, ARC, "inbox", "from_a_to_b_1.md")
        path.write_text("---\nrelay-kind: report\n---\n\nedited\n", encoding="utf-8")
        st = path.stat()
        os.utime(path, (st.st_atime, st.st_mtime + 5))
        seen = []
        for _ in range(relay.FULL_RESCAN_EVERY):
            self.scan()
            seen.append("edited" in self.store.events[f"relay:{ARC}/from_a_to_b_1.md"]["body"])
        self.assertFalse(seen[0])
        self.assertTrue(seen[-1])


BODIES = ("plain", "café", "a → b", "red \U0001f534 → dot", "")


def _kw(**kw):
    return kw["body"]


def _updated(row):
    out = {}
    out.update(row)
    return out["body"]


READS = {
    "[]": lambda r: r["body"], "get": lambda r: r.get("body"), "dict()": lambda r: dict(r)["body"],
    "{**r}": lambda r: {**r}["body"], "**kw": lambda r: _kw(**r), "r|{}": lambda r: (r | {})["body"],
    "{}|r": lambda r: ({} | r)["body"], "update": _updated, "copy()": lambda r: r.copy()["body"],
    "copy.copy": lambda r: copy.copy(r)["body"], "deepcopy": lambda r: copy.deepcopy(r)["body"],
    "pickle": lambda r: pickle.loads(pickle.dumps(r))["body"], "items": lambda r: dict(list(r.items()))["body"],
    "values": lambda r: list(r.values())[list(r).index("body")], "json": lambda r: json.loads(json.dumps(r))["body"],
    "ChainMap": lambda r: collections.ChainMap(r)["body"],
}


class RelayRows(unittest.TestCase):
    """P55-3 rank 4: a relay row holds its body as UTF-8 bytes, shared with the scanner's cache, and reads as the str."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.store = Store()
        self.scanner = relay.RelayScanner(self.store, root=self.root)

    def row(self, body="hello"):
        put(self.root, ARC, "inbox", "from_a_to_b_1.md", body)
        self.scanner.scan()
        return self.store.get(f"relay:{ARC}/from_a_to_b_1.md")

    def assert_body(self, got, want, where):
        self.assertIs(type(got), str, where)
        self.assertEqual(got, want, where)

    def test_every_dict_read_answers_the_str_and_the_row_equals_a_plain_dict(self):
        for n, body in enumerate(BODIES):
            put(self.root, ARC, "inbox", f"from_a_to_b_{n}.md", body)
        self.scanner.scan()
        for n, body in enumerate(BODIES):
            want = body + "\n" if body else ""
            row = self.store.get(f"relay:{ARC}/from_a_to_b_{n}.md")
            for name, read in READS.items():
                self.assert_body(read(row), want, f"{name} {body!r}")
            plain = dict(row)
            self.assertIs(type(plain), dict)
            self.assertTrue(row == plain and plain == row, body)
            self.assertFalse(row != plain or plain != row, body)
            self.assertFalse(row == dict(plain, body="other") or dict(plain, body="other") == row, body)

    def test_the_row_and_the_scanner_cache_hold_one_bytes_object_and_no_str(self):
        row = self.row(BODIES[3])
        stored = dict.__getitem__(row, "body")
        self.assertIs(type(stored), bytes)
        cached = self.scanner._parsed[row["source"]["path"]]
        self.assertIs(cached[4], stored)
        self.assertNotIn(row["body"], cached)

    def test_a_move_to_read_keeps_the_id_and_the_body(self):
        before = self.row(BODIES[3])
        inbox = pathlib.Path(self.root) / ARC / "inbox" / "from_a_to_b_1.md"
        twins = {str(put(self.root, ARC, folder, "from_a_to_b_2.md")) for folder in ("inbox", "read")}
        os.replace(inbox, inbox.parent.parent / "read" / inbox.name)
        self.scanner.scan()
        after = self.store.get(before["id"])
        self.assertEqual((after["source"]["folder"], after["read_by"]), ("read", ["b"]))
        self.assert_body(after["body"], before["body"], "moved")
        self.assertIs(type(dict.__getitem__(after, "body")), bytes)
        # The moved file's old path leaves the cache; a name still on disk in two folders keeps both entries.
        self.assertEqual(set(self.scanner._parsed), twins | {after["source"]["path"]})

    def test_a_row_the_store_cannot_wrap_changes_nothing(self):
        bad = {"id": "relay:A_one/x.md", "arc": ARC, "body": "\udc80", "source": {"type": "relay_file"}}
        with self.assertRaises(UnicodeEncodeError):
            self.store.upsert_event(bad)
        self.assertEqual((self.store.seq, self.store.events, self.store.known(bad["id"])), (0, {}, False))


class RealConsumers(unittest.TestCase):
    """One scanned tree driven through the readers a relay row really reaches: each serves the body as the same str."""

    BODY = "# Order → \U0001f534\n\nsecond → line\n"
    ASK = "- D1: ship → it \U0001f534?\n"
    SEATED = datetime(2026, 9, 22, 12, 0, tzinfo=timezone.utc).timestamp()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        tmp = pathlib.Path(tmp.name)
        self.root = tmp / "relay"
        self.put("from_oc_to_c1_1.md", self.BODY)
        self.put("from_jake_to_zz_2.md", self.BODY)
        self.put("from_oc_to_jake_3.md", self.ASK, kind="ask")
        self.store = Store()
        self.log = db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)
        chairs = mcp.Chairs(tmp / "chair_tokens.json")
        chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, ARC, chairs=chairs, relay_root=self.root)
        self.scanner = relay.RelayScanner(self.store, root=self.root)
        self.scanner.scan()
        self.mail = f"relay:{ARC}/from_oc_to_c1_1.md"

    def put(self, name, body, kind="report"):
        path = self.root / ARC / "inbox" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nrelay-written-at: 2026-09-23 06:50:00 ET\nrelay-kind: {kind}\n---\n\n{body.rstrip()}\n",
                        encoding="utf-8")

    def assert_rows(self, rows, where, ids=None):
        got = {e["id"]: e["body"] for e in rows if e["id"] in (ids or (self.mail,))}
        self.assertEqual(got, {i: self.BODY for i in (ids or (self.mail,))}, where)
        self.assertTrue(all(type(b) is str for b in got.values()), where)

    def test_the_store_exits(self):
        self.assert_rows([self.store.get(self.mail)], "get")
        self.assert_rows(self.store.get_many([self.mail]).values(), "get_many")
        self.assert_rows(self.store.bucket(("relay", ARC)), "bucket")
        self.assert_rows(self.store.since_key(("relay", ARC), None)[1], "since_key")
        self.assert_rows(self.store.all_events(), "all_events")
        self.assert_rows(self.store.recent(10), "recent")
        self.assert_rows(self.store.events_since(0, q="→ \U0001f534"), "events_since q")
        self.assert_rows(self.store.events_before(self.store.seq + 1, q="second →"), "events_before q")

    def test_the_api_stream_and_the_sse_replay_and_live_append(self):
        srv = make_server(self.store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def request(path, headers=()):
            conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            self.addCleanup(conn.close)
            conn.request("GET", path, headers=dict(headers, **{"X-Room-Token": "t"}))
            return conn.getresponse()

        for path in ("/api/stream?since=0", f"/api/stream?before={self.store.seq + 1}", "/api/stream?since=0&q=%E2%86%92"):
            self.assert_rows(json.loads(request(path).read())["events"], path)
        sse = request("/events", {"Last-Event-ID": f"{self.store.boot_id}:0"})

        def append_of(eid):
            while True:
                line = sse.fp.readline().decode("utf-8")
                self.assertTrue(line, "the stream ended")
                if line.startswith("data: ") and json.loads(line[6:]).get("id") == eid:
                    return json.loads(line[6:])

        self.assert_rows([append_of(self.mail)], "sse replay")
        self.put("from_oc_to_c1_4.md", self.BODY)
        self.scanner.scan()
        live = f"relay:{ARC}/from_oc_to_c1_4.md"
        self.assert_rows([append_of(live)], "sse live", ids=(live,))

    def test_the_mcp_log_tool(self):
        for args in ({}, {"since": 0}, {"q": "→ \U0001f534"}):
            out = mcp.handle(self.room, "c1", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                               "params": {"name": "log", "arguments": args}})["result"]
            self.assert_rows(json.loads(json.dumps(out["structuredContent"]))["events"], f"log {args}")

    def test_bridge_enqueue_desk_import_and_the_ledger_projection(self):
        said = [j["body"] for j in ledger.project(self.store, ARC)["jake"]]
        self.assertEqual(said, [self.BODY])
        self.assertIs(type(said[0]), str)
        made, diagnostics = desk.import_relay(self.store, self.log, ARC)
        self.assertEqual(([e["body"] for e in made], diagnostics), ([self.ASK], []))
        self.assertIs(type(made[0]["body"]), str)
        [sent] = bridge.enqueue(self.store, self.log, "c1", ARC, self.root, seated_at=self.SEATED)
        self.assertEqual((sent["body"], self.log.since(0)[-1]["body"]), (self.BODY, self.BODY))
        self.assertIs(type(sent["body"]), str)


if __name__ == "__main__":
    unittest.main()
