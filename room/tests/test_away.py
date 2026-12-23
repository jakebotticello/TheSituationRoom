"""P13-5: the since-away list (room/away.py) and GET /api/away. The pins are oc room:119527 on cxs2 room:119300/119515: a
watermark read first and every source cut at it, the log's rowid as the marker (so an old ts can still be new), exact
counts past the line cap, only the four kinds, and every wrong parameter a 400 by name.

    python -m unittest room.tests.test_away
"""
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

from room import away, board, config, db, pager
from room.server import make_server
from room.store import Store

ARC = "A"


def ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()

    def say(self, arc=ARC, **meta):
        return db.record(self.log, self.store, frm="room", to=["oc"], kind="say", arc=arc, body="a line", meta=meta)

    def failure(self, arc=ARC, body="cc1 generation 3: its spawn was abandoned"):
        return db.record(self.log, self.store, frm="room", to=["cc1"], kind="system", arc=arc, body=body,
                         meta={"event": "occupant_spawn_abandoned", "chair": "cc1", "error": True})

    def move(self, key, op="add", arc=ARC):
        return board.record(self.log, self.store, "oc", arc, op, key, {"lede": f"item {key}"} if op == "add" else {})

    def ask(self, n, arc=ARC, written_at=None, items=("the question",)):
        rows = [{"tag": f"D{i + 1}", "text": t, "state": "open"} for i, t in enumerate(items)]
        self.store.desk.append({"id": f"room:{n}", "ask": f"room:{n}", "arc": arc, "from": "oc",
                                "written_at": written_at or ago(0), "items": rows, "open": len(rows)})

    def mark(self):
        """A device that checked just now: the watermark of a first look."""
        w = away.summary(self.store, self.log, ARC)["watermark"]
        return w["rowid"], w["at"]

    def kinds(self, since, at):
        return away.summary(self.store, self.log, ARC, str(since), at)["kinds"]


class Summary(Base):
    def test_a_first_look_is_only_the_watermark(self):
        self.say()
        out = away.summary(self.store, self.log, ARC)
        self.assertEqual((out["since"], out["kinds"]), (None, None))
        self.assertEqual(out["watermark"]["rowid"], self.log.head())

    def test_each_kind_after_the_marker_and_nothing_before_it(self):
        self.move("x#1"), self.failure(), self.ask(1)
        since, at = self.mark()
        new_move, new_failure = self.move("x#2"), self.failure(body="cc2 generation 4: abandoned")
        self.ask(since + 1)
        self.store.tests_by_arc[ARC] = [{"suite": "room.bridge", "label": "bridge", "passed": 3, "total": 4, "ok": False,
                                         "ran_at": at}]
        k = self.kinds(since, at)
        self.assertEqual({name: k[name]["count"] for name in away.KINDS}, {"desk": 1, "tests": 1, "board": 1, "failures": 1})
        self.assertEqual(k["board"]["lines"][0]["id"], new_move["id"])
        self.assertEqual(k["failures"]["lines"][0], {"id": new_failure["id"], "ts": new_failure["ts"],
                                                     "text": "cc2 generation 4: abandoned", "go": "roster"})
        self.assertEqual(k["desk"]["lines"][0]["text"], "oc: the question")
        self.assertEqual(k["tests"]["lines"][0]["text"], "bridge: 3 of 4 passed")
        self.assertEqual({line["go"] for name in away.KINDS for line in k[name]["lines"]},
                         {"desk", "tests", "board", "roster"})

    def test_a_pager_failure_notice_is_a_failures_line_and_no_desk_ask(self):
        """P37-34: the pager's own "phone page not sent" reaches Since You Last Checked through `failures`, never the Desk."""
        since, at = self.mark()
        db.record(self.log, self.store, frm="cc1", to=["jake"], kind="ask", arc=ARC, body="- A1: a real ask")
        self.assertEqual(pager.Pager(self.store, self.log, ARC).pass_(), 1)       # no reachable DESK: a failure notice
        k = self.kinds(since, at)
        [line] = k["failures"]["lines"]
        self.assertEqual((k["failures"]["count"], line["go"]), (1, "roster"))
        self.assertTrue(line["text"].startswith(f"phone page for room:{since + 1} not sent"), line["text"])
        asks = [e for e in self.store.events.values() if e.get("kind") == "ask" and (e.get("meta") or {}).get(pager.MARK)]
        self.assertEqual(asks, [])

    def test_the_marker_is_the_rowid_so_a_late_import_with_an_old_ts_is_new(self):
        since, at = self.mark()
        self.ask(since + 1, written_at="2026-09-01T00:00:00Z")        # a relay ask imported now, written weeks ago
        self.say()                                                   # moves head past the ask's rowid
        self.assertEqual(self.kinds(since, at)["desk"]["count"], 1)

    def test_an_event_after_the_watermark_is_in_the_next_answer_once(self):
        since, at = self.mark()
        self.move("x#1")
        head = self.log.head()
        late = self.move("x#2")                                      # lands after the watermark was read
        self.log.head = lambda: head
        first = away.summary(self.store, self.log, ARC, str(since), at)
        del self.log.head
        self.assertEqual([line["id"] for line in first["kinds"]["board"]["lines"]], [f"room:{head}"])
        w = first["watermark"]
        second = self.kinds(w["rowid"], w["at"])["board"]
        self.assertEqual((second["count"], second["lines"][0]["id"]), (1, late["id"]))

    def test_counts_are_exact_past_the_line_cap_newest_first(self):
        since, at = self.mark()
        made = [self.move(f"x#{i}") for i in range(away.LINES + 5)]
        got = self.kinds(since, at)["board"]
        self.assertEqual(got["count"], away.LINES + 5)
        self.assertEqual([line["id"] for line in got["lines"]], [e["id"] for e in reversed(made)][:away.LINES])

    def test_only_this_arc_and_only_the_four_kinds(self):
        since, at = self.mark()
        self.move("x#1", arc="B"), self.failure(arc="B"), self.ask(since + 5, arc="B")
        self.say(), self.say(event="woke"), self.say(event="not_going")
        db.record(self.log, self.store, frm="room", to=["jake"], kind="ask", arc=ARC, body="- A1: x",
                  meta={"event": "not_going"})                         # the alarm's Desk half is a Desk row, not a failure
        k = self.kinds(since, at)
        self.assertEqual({name: k[name]["count"] for name in away.KINDS}, {"desk": 0, "tests": 0, "board": 0, "failures": 1})

    def test_tests_count_red_rows_run_after_the_marker(self):
        since, at = self.mark()
        slack = config.INTERVALS["tests"]
        self.store.tests_by_arc[ARC] = [
            {"suite": "a", "ok": False, "passed": 0, "total": 1, "ran_at": at},             # red, at the marker: counted
            {"suite": "b", "ok": True, "passed": 1, "total": 1, "ran_at": at},              # green
            {"suite": "c", "ok": False, "passed": 0, "total": 1, "ran_at": ago(slack + 60)},  # red, well before
            {"suite": "d", "ok": False, "error": "unreadable"},                             # no run time to place it
        ]
        got = self.kinds(since, at)["tests"]
        self.assertEqual((got["count"], [line["id"] for line in got["lines"]]), (1, ["test:a"]))

    def test_a_dismissed_red_row_is_not_counted_and_an_undismissed_one_still_is(self):
        since, at = self.mark()
        held = {"by": "jake", "why": "known flake", "event": "room:1"}
        self.store.tests_by_arc[ARC] = [
            {"suite": "a", "ok": False, "passed": 0, "total": 1, "ran_at": at, "dismissed": held},   # red, dismissed on the card: not counted
            {"suite": "b", "ok": False, "passed": 0, "total": 1, "ran_at": at},                      # red, never dismissed (or a later run lapsed it)
        ]
        got = self.kinds(since, at)["tests"]
        self.assertEqual((got["count"], [line["id"] for line in got["lines"]]), (1, ["test:b"]))

    def test_the_room_arc_reads_the_legacy_tests_list(self):
        w = away.summary(self.store, self.log, config.ROOM_ARC)["watermark"]
        self.store.tests = [{"suite": "a", "ok": False, "passed": 0, "total": 1, "ran_at": w["at"]}]
        got = away.summary(self.store, self.log, config.ROOM_ARC, str(w["rowid"]), w["at"])["kinds"]["tests"]
        self.assertEqual(got["count"], 1)

    def test_a_marked_look_carries_its_own_timing_and_a_first_look_does_not(self):
        """P54-13b: where the answer's time went, whole non-negative milliseconds; none on a first look, which computes no kinds."""
        self.assertNotIn("timing", away.summary(self.store, self.log, ARC))
        since, at = self.mark()
        self.move("x#1")
        out = away.summary(self.store, self.log, ARC, str(since), at)
        t = out["timing"]
        self.assertEqual(set(t), {"head_ms", "desk_ms", "tests_ms", "board", "failures", "total_ms"})
        for name in ("board", "failures"):
            self.assertEqual(set(t[name]), {"wait_ms", "query_ms"}, name)
        flat = [t[k] for k in ("head_ms", "desk_ms", "tests_ms", "total_ms")] + [v for n in ("board", "failures") for v in t[n].values()]
        self.assertTrue(all(type(v) is int and v >= 0 for v in flat), t)
        self.assertEqual(out["kinds"]["board"]["count"], 1)            # the answer's own keys are unchanged

    def test_a_bad_marker_is_named(self):
        for since, at, named in (("3", None, "together"), (None, ago(0), "together"), ("x", ago(0), "rowid"),
                                 ("-1", ago(0), "rowid"), ("3", "yesterday", "ISO")):
            with self.subTest(since=since, at=at):
                with self.assertRaisesRegex(away.Bad, named):
                    away.summary(self.store, self.log, ARC, since, at)
        with self.assertRaisesRegex(away.Bad, "arc"):
            away.summary(self.store, self.log, "")


class Route(Base):
    def serve(self, room):
        srv = make_server(self.store, "t", port=0, room=room)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def get(self, url, query):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{url}/api/away?{query}", headers={"X-Room-Token": "t"}), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_the_route_answers_and_names_every_wrong_parameter(self):
        url = self.serve(types.SimpleNamespace(log=self.log))
        since, at = self.mark()
        self.move("x#1")
        status, out = self.get(url, f"arc={ARC}&since={since}&at={at}")
        self.assertEqual((status, out["kinds"]["board"]["count"], out["watermark"]["rowid"]), (200, 1, self.log.head()))
        self.assertIn("total_ms", out["timing"])                      # the route passes the answer through whole
        for query, named in ((f"arc={ARC}&chair=oc", "chair"), ("since=1&at=" + at, "arc"),
                             (f"arc={ARC}&since=1", "together"), (f"arc={ARC}&since=x&at={at}", "rowid")):
            with self.subTest(query):
                status, out = self.get(url, query)
                self.assertEqual(status, 400)
                self.assertIn(named, out["detail"])

    def test_a_daemon_with_no_room_log_says_so(self):
        status, out = self.get(self.serve(None), f"arc={ARC}")
        self.assertEqual(status, 503)
        self.assertIn("room log", out["detail"])


if __name__ == "__main__":
    unittest.main()
