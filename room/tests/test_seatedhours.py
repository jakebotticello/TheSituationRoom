"""P54-3 step 0: the seated-minus-idle measurement (room/seatedhours.py), on a temporary database. Never state\\room.db."""
import datetime
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, seatedhours as sh

T0 = int(datetime.datetime(2026, 12, 1, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())      # 07:00 ET
ARC = "A"


def span(start, end, chair="c1", generation=1, vendor="codex", is_open=False):
    return {"arc": ARC, "chair": chair, "generation": generation, "vendor": vendor, "start": T0 + start, "end": T0 + end, "open": is_open}


def sigs(*secs, name="final_response", chair="c1"):
    return [(T0 + s, ARC, name, chair, None, None) for s in secs]


class Pure(unittest.TestCase):
    def active(self, spans, signals, T=300, letters=(), wakes=None, **kw):
        pts, cov = sh.points_by_chair(signals, list(letters), spans, **kw)
        return sh.run(spans, pts, wakes or {}, T), cov

    def test_a_silent_stretch_counts_nothing_and_overlapping_windows_count_once(self):
        r, _ = self.active([span(0, 5000)], sigs(1000, 1100, 4000))
        self.assertEqual(r["vendor"], {"codex": 700})                    # [700,1100] and [3700,4000]; the long silence adds nothing

    def test_a_window_is_clipped_to_the_seated_span_and_a_point_outside_every_span_is_unused(self):
        r, cov = self.active([span(0, 1000)], sigs(100, 5000))
        self.assertEqual(r["vendor"], {"codex": 100})
        self.assertEqual((cov["final_response"]["used"], cov["final_response"]["no_span"]), (1, 1))

    def test_room_poke_rows_are_not_signals_and_an_unfinished_codex_turn_is_not_a_point(self):
        rows = [(T0 + 500, ARC, "turn", "c1", "inProgress", None), (T0 + 600, ARC, "turn", "c1", "completed", 1000)]
        r, cov = self.active([span(0, 5000)], rows)
        self.assertEqual(r["vendor"], {"codex": 300})                    # only the finished turn, as one point with a T window
        self.assertEqual(cov["turn"]["used"], 1)
        self.assertNotIn("woke", cov)

    def test_a_chair_s_own_letters_count_and_a_dropped_signal_name_is_left_out(self):
        letters = [(T0 + 1000, ARC, "c1")]
        r, cov = self.active([span(0, 5000, vendor="claude")], sigs(2000, name="claude_turn"), letters=letters, drop=("claude_turn",))
        self.assertEqual(r["vendor"], {"claude": 300})
        self.assertEqual(cov["letter"]["used"], 1)
        self.assertEqual(cov["claude_turn"]["used"], 0)

    def test_a_point_belongs_to_the_newest_generation_holding_it_and_the_vendor_follows(self):
        spans = [span(0, 2000, generation=1, vendor="claude"), span(1500, 4000, generation=2, vendor="codex")]
        r, _ = self.active(spans, sigs(1800))
        self.assertEqual(r["vendor"], {"codex": 300})

    def test_seat_spans_follow_the_tracker_rule(self):
        meta = lambda **m: dict({"chair": "c1"}, **m)
        life = [(1, T0, ARC, meta(event="spawn", generation=1, vendor="codex")),
                (2, T0 + 1000, ARC, meta(event="spawn", generation=2, vendor="claude")),
                (3, T0 + 2000, ARC, meta(event="occupant_vacated", generation=2)),
                (4, T0 + 2500, ARC, meta(event="spawn", generation=3, vendor="codex"))]
        spans = sh.seat_spans(life, T0 + 9000)
        got = {s["generation"]: (s["start"] - T0, s["end"] - T0, s["vendor"], s["open"]) for s in spans}
        self.assertEqual(got, {1: (0, 1000, "codex", False), 2: (1000, 2000, "claude", False), 3: (2500, 9000, "codex", True)})

    def test_a_successor_s_vendor_is_proven_or_unknown_on_each_side_of_the_swap_boundary(self):
        def successor(at, rollout=None, **stamp):
            meta = lambda event, **m: dict({"event": event, "chair": "c1"}, **m)
            life = [(1, at, ARC, meta("spawn", generation=1, vendor="claude"))]
            if rollout is not None:
                life.append((2, at + 10, ARC, meta("occupant_candidate", generation=2, predecessor=1, rollout=rollout)))
            life.append((3, at + 100, ARC, meta("occupant_activated", generation=2, predecessor=1, **stamp)))
            got = {s["generation"]: s for s in sh.seat_spans(life, at + 500)}
            self.assertEqual(got[2]["start"], at + 100)                 # a candidate row holds no seat
            return got[2]["vendor"]

        before, after = sh.SWAP_SINCE - 10_000, sh.SWAP_SINCE + 10_000
        self.assertEqual(successor(before), "claude")                    # no handoff could change vendor yet
        self.assertEqual(successor(after), "unknown")
        self.assertEqual(successor(before, "C:/r.jsonl"), "codex")
        self.assertEqual(successor(after, "C:/r.jsonl"), "codex")
        self.assertEqual(successor(after, ""), "unknown")                # a Codex thread may have no path: that shows nothing
        self.assertEqual(successor(after, "C:/r.jsonl", vendor="claude"), "claude")          # the stamp wins

    def test_an_activation_naming_no_predecessor_takes_the_open_incumbent_s_vendor(self):
        at = sh.SWAP_SINCE - 10_000
        life = [(1, at, ARC, {"event": "spawn", "chair": "c1", "generation": 1, "vendor": "claude"}),
                (2, at + 100, ARC, {"event": "occupant_activated", "chair": "c1", "generation": 2}),
                (3, at + 100, ARC, {"event": "handoff_lease_granted", "chair": "c1", "generation": 1})]
        got = {s["generation"]: s["vendor"] for s in sh.seat_spans(life, at + 500)}
        self.assertEqual(got, {1: "claude", 2: "claude"})

    def test_a_failed_candidate_holds_no_span_and_leaves_the_incumbent_open(self):
        life = [(1, T0, ARC, {"event": "spawn", "chair": "c1", "generation": 1, "vendor": "codex"}),
                (2, T0 + 100, ARC, {"event": "occupant_candidate_failed", "chair": "c1", "generation": 2})]
        self.assertEqual(sh.seat_spans(life, T0 + 500), [span(0, 500, is_open=True)])

    def test_a_spawn_naming_no_generation_is_its_own_span_and_is_never_open_to_now(self):
        def spawn(rowid, at, chair="c1", **m):
            return (rowid, T0 + at, ARC, dict({"event": "spawn", "chair": chair}, **m))

        life = [spawn(1, 0), spawn(2, 100, action="resume"), spawn(3, 200), spawn(4, 300, chair="c2"),
                spawn(5, 500, generation=1, vendor="codex")]
        got = sorted((s["chair"], s["start"] - T0, s["end"] - T0, s["vendor"], s["open"]) for s in sh.seat_spans(life, T0 + 9000))
        self.assertEqual(got, [("c1", 0, 200, "unknown", False), ("c1", 200, 500, "unknown", False), ("c1", 500, 9000, "codex", True),
                               ("c2", 300, 500, "unknown", False)])          # no later row of c2: ends where a generation is next named
        self.assertEqual([(s["start"] - T0, s["end"] - T0) for s in sh.seat_spans([spawn(1, 0)], T0 + 9000)], [(0, 0)])

    def test_a_codex_to_claude_swap_keeps_each_vendor_s_own_seated_and_active_seconds(self):
        spans = [span(0, 1000, generation=1, vendor="codex"), span(1000, 3000, generation=2, vendor="claude")]
        union, by_day, gen_sum, union_vendor = sh._seated_totals(spans)
        self.assertEqual((union[(ARC, "c1")], union_vendor, gen_sum), (3000, {"codex": 1000, "claude": 2000}, {"codex": 1000, "claude": 2000}))
        self.assertEqual({v for _d, v in by_day}, {"codex", "claude"})
        runs = [(spans[0], T0 + 700, T0 + 1000), (spans[1], T0 + 1000, T0 + 1100)]          # the codex burst ends where the claude one begins
        merged = sh._merged_intervals(sh._index(spans), runs, 300, [])
        self.assertEqual([(m[0] - T0, m[1] - T0, m[2]) for m in merged], [(400, 1000, "codex"), (1000, 1100, "claude")])
        pts, _ = sh.points_by_chair(sigs(700, 1100), [], spans)
        self.assertEqual(sh.run(spans, pts, {}, 300)["vendor"], {"codex": 300, "claude": 100})

    def test_wake_only_runs_need_a_room_only_wake_and_no_other_wake_in_the_run(self):
        wk = {(ARC, "c1"): [(T0 + 990, True)]}
        r, _ = self.active([span(0, 5000)], sigs(1000, 1100), wakes=wk)
        self.assertEqual(r["wake_only"], {(ARC, "c1"): [1, 400]})
        wk[(ARC, "c1")].append((T0 + 1050, False))                      # a letter from someone else joins the run
        r, _ = self.active([span(0, 5000)], sigs(1000, 1100), wakes=wk)
        self.assertEqual(r["wake_only"], {})
        wk = {(ARC, "c1"): [(T0 + 100, True)]}                          # a wake long before the run
        r, _ = self.active([span(0, 5000)], sigs(1000), wakes=wk)
        self.assertEqual(r["wake_only"], {})

    def test_wakes_are_room_only_when_every_letter_was_the_room_s(self):
        rows = [(10, T0, ARC, "c1", "room"), (11, T0 + 5, ARC, "c1", "room"), (11, T0 + 5, ARC, "c1", "owner")]
        out, counts = sh.classify_wakes(rows)
        self.assertEqual(counts, {"room_only": 1, "other": 1})
        self.assertEqual(out[(ARC, "c1")], [(T0, True), (T0 + 5, False)])

    def test_the_day_split_cuts_at_the_et_midnight(self):
        into = {}
        midnight = int(datetime.datetime(2026, 12, 2, 5, 0, 0, tzinfo=datetime.timezone.utc).timestamp())      # 00:00 ET
        sh._day_seconds(midnight - 600, midnight + 300, into)
        self.assertEqual(into, {"2026-12-01": 600, "2026-12-02": 300})


class Measure(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "room.db"
        self.log = db.Log(self.path)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.log.close)
        self.at = T0
        patch = mock.patch.object(db, "utc_now", lambda: datetime.datetime.fromtimestamp(self.at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        patch.start()
        self.addCleanup(patch.stop)
        arc = mock.patch.object(sh.arcid, "load", return_value={ARC: {"agent_hours": {"claude": 1.5, "codex": 2.5}}})
        arc.start()
        self.addCleanup(arc.stop)

    def put(self, sec, frm="room", kind="system", refs=(), body="x", **meta):
        self.at = T0 + sec
        return self.log.append(frm=frm, to=["c1"], kind=kind, arc=ARC, body=body, refs=list(refs), meta=meta)

    def measure(self, **kw):
        return sh.measure(self.path, now=T0 + 10_000, **kw)

    def test_an_unstamped_spawn_takes_its_vendor_from_the_host_in_its_body_and_a_stamp_wins(self):
        for chair, host, stamp in (("c1", "pane", {}), ("c2", "app-server", {}), ("c3", "app-server", {"vendor": "claude"}),
                                   ("c4", "chair", {})):
            self.put(0, event="spawn", chair=chair, generation=1, body=f"spawn {chair}: {host} up, pid 1, generation 1", **stamp)
        spans = sh.seat_spans(sh.scan(self.path, 60)["life"], T0 + 10)
        self.assertEqual({s["chair"]: s["vendor"] for s in spans}, {"c1": "claude", "c2": "codex", "c3": "claude", "c4": "unknown"})

    def test_a_wake_s_own_input_item_is_not_work(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(1000, event="item", chair="c1", item="userMessage")
        self.put(3000, event="item", chair="c1", item="agentMessage")
        self.assertEqual(self.measure()["active"]["hours"]["codex"], round(300 / 3600, 4))

    def test_a_resume_after_a_stop_opens_a_second_span_of_the_same_generation(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(100, event="occupant_vacated", chair="c1", generation=1)
        self.put(500, event="ran", chair="c1")                           # between the two: no seat
        self.put(1000, event="spawn", chair="c1", generation=1, action="resume", vendor="codex")
        self.put(1100, event="ran", chair="c1")
        out = self.measure()
        self.assertEqual(out["active"]["hours"]["codex"], round(100 / 3600, 4))          # [1000, 1100], clipped to the second span
        self.assertEqual(out["seated"]["generations"], 1)

    def test_end_to_end_seated_active_idle_and_the_pokes_the_room_makes_are_not_work(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(100, event="final_response", frm="c1", kind="say", auto=True)
        self.put(2000, event="woke", chair="c1")                         # a room poke: never a signal
        self.put(2100, event="turn", chair="c1", status="completed", duration_ms=600_000)
        out = self.measure()
        self.assertTrue(out["complete"])
        self.assertEqual(out["seated"]["hours_by_generation_sum"], {"claude": 0.0, "codex": round(10_000 / 3600, 4), "unknown": 0.0})
        self.assertEqual(out["active"]["hours"], {"claude": 0.0, "codex": round((100 + 300) / 3600, 4), "unknown": 0.0})
        self.assertEqual(out["active"]["idle_hours"], round((10_000 - 400) / 3600, 4))
        self.assertEqual(out["seated"]["stored_agent_hours"], {"claude": 1.5, "codex": 2.5})
        self.assertEqual(out["signals"]["final_response"]["used"], 1)
        self.assertEqual(out["codex_full_turn_duration"]["hours"]["codex"], round(700 / 3600, 4))      # [0,100] plus the turn's [1500,2100]
        self.assertGreater(out["codex_full_turn_duration"]["hours"]["codex"], out["active"]["hours"]["codex"])
        self.assertIn("T=5min", out["sensitivity_by_T"])

    def test_a_wake_for_the_room_alone_is_counted_wake_only_and_one_for_the_owner_is_not(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        silence = self.put(990, frm="room", kind="say")["id"]
        self.put(995, event="woke", chair="c1", refs=[silence])
        self.put(1000, event="final_response", frm="c1", kind="say", auto=True)
        out = self.measure()
        self.assertEqual(out["wakes"]["room_only"], 1)
        self.assertEqual(out["wake_only"]["runs"], 1)
        self.assertEqual(out["chairs"][f"{ARC}/c1"]["wake_only_runs"], 1)

    def test_the_quiet_window_is_shown_per_t_and_an_unfinished_scan_says_so(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(1000, event="final_response", frm="c1", kind="say", auto=True)
        out = self.measure(quiet=(T0, T0 + 2000))
        self.assertEqual(out["sensitivity_by_T"]["T=5min"]["quiet_window_hours"]["codex"], round(300 / 3600, 4))
        self.assertEqual(out["sensitivity_by_T"]["T=30min"]["quiet_window_hours"]["codex"], round(1000 / 3600, 4))
        with mock.patch.object(sh, "PROGRESS_EVERY", 1):
            cut = sh.measure(self.path, budget_s=-1)
        self.assertFalse(cut["complete"])
        self.assertIn("deadline", cut["error"])

    def test_a_second_measurement_while_one_runs_is_refused(self):
        with sh._lock:
            with self.assertRaises(sh.Busy):
                sh.measure(self.path)


if __name__ == "__main__":
    unittest.main()
