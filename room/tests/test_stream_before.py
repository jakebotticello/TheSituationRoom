"""Phase 14: GET /api/stream?before=<seq>, the newest-first paging behind Messages (oc room:124743): pages run newest to
oldest with a cursor for the next, the stream filters apply on the server, q reads from/to as well as subject/body, a
search reaches an event 20,000 rows down, and a republished event moves to the head without disturbing the pages below.

    python -m unittest room.tests.test_stream_before
"""
import json
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request

from room import store as store_module
from room.server import make_server
from room.store import Store


class StreamBefore(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        for n in range(1, 31):
            self.store.upsert_event({"id": f"room:{n}", "arc": "A" if n % 2 else "B", "from": "oc" if n % 3 else "cc1",
                                     "to": ["jake"], "kind": "say", "body": f"event {n}"})
        srv = make_server(self.store, "t", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"

    def get(self, query):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{self.url}/api/stream?{query}", headers={"X-Room-Token": "t"}), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_pages_run_newest_first_and_the_cursor_is_the_next_before(self):
        status, first = self.get("before=31&limit=10")
        self.assertEqual(status, 200)
        self.assertEqual([e["seq"] for e in first["events"]], list(range(21, 31)))
        self.assertEqual((first["cursor"], first["more"], first["boot_id"]), (21, True, self.store.boot_id))
        _, second = self.get(f"before={first['cursor']}&limit=10")
        self.assertEqual([e["seq"] for e in second["events"]], list(range(11, 21)))
        _, last = self.get("before=5&limit=10")
        self.assertEqual(([e["seq"] for e in last["events"]], last["more"]), ([1, 2, 3, 4], False))
        _, empty = self.get("before=1")
        self.assertEqual((empty["events"], empty["cursor"]), ([], 1))

    def test_an_empty_since_page_does_not_skip_an_event_that_lands_during_the_walk(self):
        """orch#99 F1: the empty page's cursor is the head read BEFORE the walk, not the live one after it."""
        real = self.store.events_since

        def late(*a, **k):
            out = real(*a, **k)
            self.store.upsert_event({"id": "room:31", "arc": "A", "from": "zz", "to": ["jake"], "kind": "say", "body": "late"})
            return out
        with unittest.mock.patch.object(self.store, "events_since", late):
            _, empty = self.get("since=0&from=zz")
        self.assertEqual((empty["events"], empty["cursor"]), ([], 30))
        _, nxt = self.get(f"since={empty['cursor']}&from=zz")
        self.assertEqual([e["id"] for e in nxt["events"]], ["room:31"])

    def test_filters_apply_on_the_server_so_an_older_page_is_filtered_too(self):
        _, first = self.get("before=31&limit=3&arc=A&from=oc")
        self.assertEqual([e["id"] for e in first["events"]], ["room:23", "room:25", "room:29"])
        _, older = self.get(f"before={first['cursor']}&limit=3&arc=A&from=oc")
        self.assertEqual([e["id"] for e in older["events"]], ["room:13", "room:17", "room:19"])

    def test_q_reads_sender_and_recipients_as_well_as_subject_and_body(self):
        self.store.upsert_event({"id": "room:40", "arc": "A", "from": "cxs2", "to": ["dsk"], "kind": "say", "body": "plain"})
        self.store.upsert_event({"id": "room:41", "arc": "A", "from": "room", "to": "valroom", "kind": "system", "body": "x"})
        for q, want in (("cxs2", ["room:40"]), ("DSK", ["room:40"]), ("valroom", ["room:41"]), ("event 7", ["room:7"])):
            with self.subTest(q):
                _, page = self.get(f"before=100&q={urllib.request.quote(q)}")
                self.assertEqual([e["id"] for e in page["events"]], want)

    def test_mixed_or_malformed_before_is_refused_by_name(self):
        for query, named in (("before=10&since=0", "not both"), ("before=x", "before"), ("before=0", "before"),
                             ("before=", "before")):
            with self.subTest(query):
                status, out = self.get(query)
                self.assertEqual(status, 400)
                self.assertIn(named, out["detail"])

    def test_a_republish_moves_to_the_head_and_the_page_below_is_unchanged(self):
        self.store.upsert_event(dict(self.store.events["room:18"], read_by=["cc1"]))
        _, head = self.get("before=100&limit=1")
        self.assertEqual((head["events"][0]["id"], head["events"][0]["seq"]), ("room:18", 31))
        _, below = self.get("before=21&limit=5")
        self.assertEqual([e["id"] for e in below["events"]], ["room:15", "room:16", "room:17", "room:19", "room:20"])


class SearchPastTwentyThousand(unittest.TestCase):
    def test_q_finds_the_oldest_of_20500_events(self):
        store = Store()
        store.upsert_event({"id": "room:1", "arc": "A", "from": "room", "to": ["room"], "kind": "system",
                            "body": "daemon boot 041740d9ebd7"})
        for n in range(2, 20501):
            store.upsert_event({"id": f"room:{n}", "arc": "A", "from": "oc", "to": ["jake"], "kind": "say", "body": f"event {n}"})
        self.assertNotIn("room:1", [e["id"] for e in store.events_before(store.seq + 1, 5000)])
        self.assertEqual([e["id"] for e in store.events_before(store.seq + 1, 500, q="041740d9")], ["room:1"])


class SearchOutsideTheLock(unittest.TestCase):
    """orch#99 I2: the field filters and the walk run under store.lock, the q text test after it is released, over the
    references taken under it. A write that lands during the text test waits for nothing and does not enter the result."""

    def setUp(self):
        self.store = Store()
        for n in range(1, 21):
            self.store.upsert_event({"id": f"room:{n}", "arc": "A" if n % 2 else "B", "from": "oc", "to": ["jake"],
                                     "kind": "say", "body": f"event {n}", "read_by": []})
        self.head = self.store.seq

    def search_with_a_write_during_the_text_test(self, call, republish="room:11"):
        """Run `call` with a republish of `republish` (room:11) and a new room:99 written from another thread at the first q test."""
        done = []
        real = store_module.matches

        def write():
            self.store.upsert_event(dict(self.store.events[republish], read_by=["cc1"]))
            self.store.upsert_event({"id": "room:99", "arc": "A", "from": "oc", "to": ["jake"], "kind": "say",
                                     "body": "event 1 late", "read_by": []})
            done.append(True)

        def spy(ev, arc, frm, kind, q):
            if q is not None and not done:
                writer = threading.Thread(target=write)
                writer.start()
                writer.join(timeout=5)
                self.assertTrue(done, "a writer was held behind the text test: store.lock was not released")
            return real(ev, arc, frm, kind, q)
        with unittest.mock.patch.object(store_module, "matches", spy):
            return call()

    def test_before_returns_the_call_snapshot_and_the_writes_arrive_as_live_appends(self):
        got = self.search_with_a_write_during_the_text_test(lambda: self.store.events_before(self.head + 1, 50, arc="A", q="event 1"))
        self.assertEqual([(e["id"], e["seq"]) for e in got],
                         [("room:1", 1), ("room:11", 11), ("room:13", 13), ("room:15", 15), ("room:17", 17), ("room:19", 19)])
        self.assertEqual(got[1]["read_by"], [], "the version as of the call, not the republish")
        later = self.store.events_since(self.head)
        self.assertEqual([(e["id"], e["seq"], e["read_by"]) for e in later],
                         [("room:11", self.head + 1, ["cc1"]), ("room:99", self.head + 2, [])])

    def between_windows(self, republish, extra_rows):
        """C4 residual: `republish` is republished at the first text test, while the walk is on the top window (SPINE_WINDOW 5).
        It sits in a later window, so this call leaves it out and the reader gets it as a live append, with no id twice and the
        page oldest first."""
        for row in extra_rows:
            self.store.upsert_event({"arc": "A", "from": "oc", "to": ["jake"], "kind": "say", "read_by": [], **row})
        head = self.store.seq
        with unittest.mock.patch.object(store_module, "SPINE_WINDOW", 5):
            got = self.search_with_a_write_during_the_text_test(
                lambda: self.store.events_before(head + 1, 50, arc="A", q="event"), republish)
        ids = [e["id"] for e in got]
        self.assertEqual(len(ids), len(set(ids)), "no id twice")
        self.assertEqual([e["seq"] for e in got], sorted(e["seq"] for e in got), "oldest first")
        self.assertNotIn(republish, ids, "republished after its window was copied: it left this range")
        self.assertIn(republish, [e["id"] for e in self.store.events_since(head)], "and arrives as a live append")

    def test_a_rowid_row_republished_between_windows_leaves_the_lower_range_in_order_without_a_duplicate(self):
        self.between_windows("room:11", [])

    def test_a_relay_row_republished_between_windows_leaves_the_lower_range_in_order_without_a_duplicate(self):
        # relay-a sits below five newer rows, so it is in the second window when the walk is on the first
        self.between_windows("relay-a", [{"id": "relay-a", "body": "event relay"}]
                             + [{"id": f"room:{n}", "body": f"event {n}"} for n in range(21, 26)])

    def test_since_returns_the_call_snapshot_too(self):
        got = self.search_with_a_write_during_the_text_test(lambda: self.store.events_since(10, 50, q="event 1"))
        self.assertEqual([(e["id"], e["seq"]) for e in got], [(f"room:{n}", n) for n in range(11, 20)])
        self.assertEqual(len({e["id"] for e in got}), len(got), "no id twice in one page")

    def test_an_empty_q_is_no_filter_and_its_walk_stops_at_the_limit(self):
        # f-r 569444 F2: the MCP log tool passes q="" through (mcp._opt_str). It must cost what q=None costs, not a whole walk.
        real, calls = store_module.matches, []

        def counted(ev, arc, frm, kind, q):
            calls.append(ev["id"])
            return real(ev, arc, frm, kind, q)
        for call in (lambda q: self.store.events_since(0, 3, q=q), lambda q: self.store.events_before(self.head + 1, 3, q=q)):
            want = call(None)
            with unittest.mock.patch.object(store_module, "matches", counted):
                calls.clear()
                got = call("")
            self.assertEqual([e["id"] for e in got], [e["id"] for e in want])
            self.assertEqual(len(calls), 3, "the walk stopped at the limit, with no text pass over the rest")

    def test_limit_and_the_field_filters_still_hold_with_a_q(self):
        got = self.store.events_before(self.head + 1, 2, arc="B", frm="oc", kind="say", q="event 1")
        self.assertEqual([e["id"] for e in got], ["room:16", "room:18"])
        self.assertEqual([e["id"] for e in self.store.events_since(0, 3, arc="B", q="event")], ["room:2", "room:4", "room:6"])
        self.assertEqual(self.store.events_before(self.head + 1, 5, kind="ask", q="event"), [])


if __name__ == "__main__":
    unittest.main()
