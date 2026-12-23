"""P54-3 step 1: the Agent Hours card's figure (room/seatedcard.py), on a temporary database. Never state\\room.db."""
import datetime
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from room import arcid, codex, db, jsonstore, seatedcard as card, seatedhours as sh

T0 = int(datetime.datetime(2026, 12, 1, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
NOW = T0 + 10_000


class Card(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.path, self.state, self.record = root / "room.db", root / "seated_hours.json", root / "arc_identity.json"
        self.log = db.Log(self.path)
        self.addCleanup(self.log.close)
        self.at = T0
        for patch in (mock.patch.object(db, "utc_now", lambda: datetime.datetime.fromtimestamp(
                          self.at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
                      mock.patch.object(card.time, "time", lambda: NOW),
                      mock.patch.object(card, "CHUNK", 2), mock.patch.object(card, "PAUSE_S", 0)):
            patch.start()
            self.addCleanup(patch.stop)
        self.published = []

    def put(self, sec, frm="room", kind="system", arc="A", **meta):
        self.at = T0 + sec
        self.log.append(frm=frm, to=["c1"], kind=kind, arc=arc, body="x", meta=meta)

    def two_arcs(self):
        """Two arcs, both vendors, overlapping windows, a silence, a letter, a room poke and an unfinished Codex turn."""
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(10, event="spawn", chair="c2", generation=1, vendor="claude", arc="B")
        self.put(100, event="final_response", chair="c1")
        self.put(200, frm="c2", kind="say", arc="B")
        self.put(350, event="ran", chair="c1")
        self.put(400, event="woke", chair="c1")
        self.put(1000, event="turn", chair="c1", status="inProgress")
        self.put(2000, event="claude_turn", chair="c2", arc="B")
        self.put(2100, event="turn", chair="c1", status="completed")
        self.put(2200, event="occupant_vacated", chair="c1", generation=1)
        self.put(3000, event="spawn", chair="c1", generation=2, vendor="claude")
        self.put(3100, event="approval", chair="c1")
        self.put(3200, event="item", chair="c1")

    def refresh(self):
        card.refresh(self.path, lambda: self.published.append(True), threading.Event(),
                     state_path=self.state, record_path=self.record)

    def hours(self):
        got = {arc: entry.get("seated_hours") for arc, entry in arcid.load(self.record).items()}
        return {arc: (h["claude"], h["codex"]) for arc, h in got.items() if h}

    def measured(self):
        """The whole-log measurement's active hours, by arc and vendor: the oracle for the chunked figure."""
        raw = sh.scan(self.path, 60)
        spans = sh.seat_spans(raw["life"], NOW)
        pts, _ = sh.points_by_chair(raw["signals"], raw["letters"], spans)
        out = {}
        for lo, hi, vendor, (arc, _chair) in sh.run(spans, pts, {}, sh.T_DEFAULT)["intervals"]:
            out.setdefault(arc, {"claude": 0, "codex": 0})[vendor] += hi - lo
        return {arc: (round(v["claude"] / 3600, 4), round(v["codex"] / 3600, 4)) for arc, v in out.items()}

    def test_the_chunked_figure_equals_the_whole_log_measure_per_arc_and_vendor(self):
        self.two_arcs()
        self.refresh()
        self.assertEqual(self.hours(), self.measured())
        # (claude, codex). A: c1's codex windows [0,350] and [1800,2100], then its claude generation's [3000,3200]. B: c2's [10,200] and [1700,2000]
        self.assertEqual(self.hours(), {"A": (round(200 / 3600, 4), round(650 / 3600, 4)), "B": (round(490 / 3600, 4), 0.0)})
        self.assertEqual(arcid.load(self.record)["A"]["seated_hours"]["since"], "2026-12-01T12:00:00Z")
        self.assertEqual(self.published, [True])
        self.assertEqual(jsonstore.load(self.state)["cursor"], self.log.head())

    def test_a_restart_mid_build_and_rows_added_later_land_on_the_same_figure(self):
        self.two_arcs()
        state = card.load(self.state)
        for _ in range(3):
            self.assertFalse(card.step(self.path, state))
        jsonstore.write_atomic(self.state, state)
        self.refresh()
        self.assertEqual(self.hours(), self.measured())
        self.put(3300, event="final_response", chair="c1")
        self.put(3400, event="mediated", chair="c2", arc="B")
        self.refresh()
        self.assertEqual(self.hours(), self.measured())

    def test_unproven_vendor_time_is_unknown_and_the_three_add_up_to_the_total(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="claude")
        self.put(0, event="spawn", chair="c2", generation=1, vendor="codex")
        self.put(100, event="ran", chair="c1")
        self.put(200, event="ran", chair="c2")
        self.put(1000, event="occupant_activated", chair="c1", generation=2, predecessor=1)     # past the swap boundary, no evidence
        self.put(2000, event="ran", chair="c1")
        self.refresh()
        want = {"claude": round(100 / 3600, 4), "codex": round(200 / 3600, 4), "unknown": round(300 / 3600, 4)}
        figure = arcid.load(self.record)["A"]["seated_hours"]
        self.assertEqual({v: figure[v] for v in sh.KINDS}, want)
        with mock.patch.object(sh.arcid, "load", return_value={}):
            out = sh.measure(self.path, now=NOW)
        self.assertEqual(out["active"]["hours"], want)
        self.assertEqual(out["active"]["total_hours"], round(600 / 3600, 4))
        self.assertEqual(out["seated"]["generations_without_vendor"], 1)

    def test_a_signal_older_than_its_chair_s_last_adds_nothing_and_is_counted(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(2000, event="ran", chair="c1")
        self.put(1000, event="ran", chair="c1")                  # logged later, stamped earlier: the named residual
        with mock.patch.object(card, "CHUNK", 1):
            self.refresh()
        self.assertEqual(self.hours()["A"], (0.0, round(300 / 3600, 4)))
        self.assertEqual(jsonstore.load(self.state)["regressions"], {"A/c1": 1})

    def test_a_failed_step_keeps_the_saved_cursor_and_the_stored_figure(self):
        self.two_arcs()
        self.refresh()
        saved, stored = jsonstore.load(self.state), arcid.load(self.record)
        self.put(3300, event="final_response", chair="c1")
        with mock.patch.object(card, "BUDGET_S", -1), mock.patch.object(sh, "PROGRESS_EVERY", 1):
            with self.assertRaises(sh.sqlite3.OperationalError):
                self.refresh()
        self.assertEqual((jsonstore.load(self.state), arcid.load(self.record), self.published), (saved, stored, [True]))

    def test_new_rules_or_a_shorter_log_start_again_from_the_first_row(self):
        self.two_arcs()
        self.refresh()
        first = self.hours()
        for stale in ({"rules": card.RULES + 1}, {"cursor": self.log.head() + 100}):
            jsonstore.write_atomic(self.state, dict(jsonstore.load(self.state), **stale))
            self.refresh()
            self.assertEqual(self.hours(), first, stale)

    def test_a_pass_that_stops_while_behind_publishes_nothing(self):
        self.two_arcs()
        stop = threading.Event()
        stop.set()
        card.refresh(self.path, lambda: self.published.append(True), stop, state_path=self.state, record_path=self.record)
        self.assertEqual((self.published, arcid.load(self.record), jsonstore.load(self.state)["cursor"]), ([], {}, 2))

    def test_the_figure_is_stored_beside_the_record_s_other_fields_and_reaches_the_page(self):
        jsonstore.write_atomic(self.record, {"A": {"project_name": "P", "work_hours": {"codex": 1.0}},
                                             "gone": {"seated_hours": {"claude": 9, "codex": 9}}})
        self.two_arcs()
        self.refresh()
        data = arcid.load(self.record)
        self.assertEqual((data["A"]["project_name"], data["A"]["work_hours"], data["gone"]), ("P", {"codex": 1.0}, {}))
        with mock.patch.object(arcid, "PATH", self.record):
            arcid.set_identity("A", project_name="Renamed")
        row = arcid.annotate([{"arc": "A"}], self.record)[0]
        self.assertEqual(row["seated_hours"], data["A"]["seated_hours"])
        self.assertNotIn("work_hours", row)

    def test_no_query_of_a_step_walks_the_whole_log(self):
        self.two_arcs()
        conn = sh.connect(self.path, 60)
        self.addCleanup(conn.close)
        ran = []
        conn.set_trace_callback(ran.append)
        sh.head_rowid(conn)
        sh.life_rows(conn)
        sh.signal_rows(conn, 2, 4)
        sh.letter_rows(conn, 2, 4)
        sh.measured_rows(conn, 2, 4)
        conn.set_trace_callback(None)
        self.assertEqual(len(ran), 5)
        for sql in ran[1:]:                                      # the head is SQLite's one-seek MAX(rowid)
            plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            self.assertFalse([p for p in plan if p.startswith("SCAN events")], (sql, plan))

    # ---- P54-19: the shadow of measured run time, beside the card ---------------------------------

    def seconds(self):
        """Arc A's stored figures in seconds: (the card's total, the shadow's)."""
        figure = arcid.load(self.record)["A"]["seated_hours"]
        return round(sum(figure[v] for v in sh.KINDS) * 3600), round(figure["measured"] * 3600)

    def measured_by_vendor(self):
        figure = arcid.load(self.record)["A"]["seated_hours"]
        return {v: round(figure[f"measured_{v}"] * 3600) for v in sh.KINDS}

    def codex_item(self, sec, item, ms):
        """The rows the Codex adapter really writes for one finished item, stamped at its completion."""
        self.at = T0 + sec
        rows = codex.room_events("c1", "item/completed", {"turnId": "t", "item": dict(item, durationMs=ms)}, 1)
        for row in rows:
            self.log.append(arc="A", **row)
        self.assertEqual([r["meta"]["event"] for r in rows], ["item", "tool_time"])

    def test_the_shadow_credits_a_measured_call_its_own_completion_item_would_hide(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(100, event="ran", chair="c1")
        self.codex_item(2000, {"type": "mcpToolCall", "id": "c", "server": "room", "tool": "log", "status": "completed"}, 900_000)
        for chunk in (3, 100):                       # 3 ends a step between the item and its tool_time row, 100 reads them together
            self.state.unlink(missing_ok=True)
            with mock.patch.object(card, "CHUNK", chunk):
                self.refresh()
            # card: [0,100] and the item's [1700,2000]. shadow: [0,100] and the whole call, [1100,2000]
            self.assertEqual(self.seconds(), (400, 1000), chunk)

    def test_a_long_codex_command_is_counted_whole_in_the_shadow(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(100, event="ran", chair="c1")
        self.codex_item(2000, {"type": "commandExecution", "id": "e", "command": "ping x"}, 900_000)
        self.refresh()
        self.assertEqual(self.seconds(), (400, 1000))

    def test_a_vendor_proven_after_a_pass_does_not_count_the_same_seconds_again(self):
        self.put(0, event="spawn", chair="c1", generation=1)                                          # vendor unknown
        self.put(100, event="ran", chair="c1")
        self.put(2000, event="tool_time", chair="c1", tool="Bash", duration_ms=1_800_000)             # [200, 2000]
        self.refresh()
        self.put(2050, event="spawn", chair="c1", generation=1, action="resume", vendor="claude")
        self.put(2100, event="tool_time", chair="c1", tool="Bash", duration_ms=1_900_000)             # only [2000, 2100] is new
        self.refresh()
        self.assertEqual(self.seconds()[1], 2000)                                                     # [0, 100] and [200, 2100]
        self.assertEqual(self.measured_by_vendor(), {"claude": 100, "codex": 0, "unknown": 1900})     # seconds keep the vendor they counted under

    def test_a_vendor_swap_credits_each_shadow_second_to_the_span_that_owns_its_end(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="codex")
        self.put(100, event="ran", chair="c1")
        self.put(500, event="tool_time", chair="c1", tool="Bash", duration_ms=400_000)                # [100, 500]
        self.put(1000, event="spawn", chair="c1", generation=2, vendor="claude")
        self.put(1600, event="tool_time", chair="c1", tool="Bash", duration_ms=900_000)               # clipped to its own span: [1000, 1600]
        self.refresh()
        self.assertEqual(self.measured_by_vendor(), {"claude": 600, "codex": 500, "unknown": 0})
        self.assertEqual(self.seconds()[1], 1100)

    def test_a_signal_inside_a_long_call_loses_none_of_it_and_overlaps_count_once(self):
        self.put(0, event="spawn", chair="c1", generation=1, vendor="claude")
        self.put(1500, event="ran", chair="c1")
        self.put(2000, event="tool_time", chair="c1", tool="Bash", duration_ms=1_800_000)              # [200, 2000]
        self.put(2100, event="tool_time", chair="c1", tool="mcp__room__log", duration_ms=600_000)      # only [2000, 2100] is new
        self.refresh()
        self.assertEqual(self.seconds(), (300, 1900))

    def test_a_measured_run_is_capped_and_an_interval_past_the_cap_is_dropped(self):
        self.assertEqual(card.MEASURED_CAP_S, 6 * 3600)
        self.put(0, event="spawn", chair="c1", generation=1, vendor="claude")
        self.put(5000, event="tool_time", chair="c1", tool="Bash", duration_ms=4_000_000)
        self.put(7000, event="ran", chair="c1")
        with mock.patch.object(card, "MEASURED_CAP_S", 1000):
            self.refresh()
        self.assertEqual(self.seconds(), (300, 1300))
        self.assertEqual(jsonstore.load(self.state)["shadow"]["held"], {"A": {"c1": [[T0 + 6700, T0 + 7000]]}})

    def test_a_seam_run_counts_its_start_to_end_unless_late_invalid_or_unstamped(self):
        def stamp(sec):
            return datetime.datetime.fromtimestamp(T0 + sec, datetime.timezone.utc).isoformat()

        def seam(sec, started, **over):
            receipt = {"ran_at": stamp(sec - 5), "started_at": None if started is None else stamp(started)}
            self.put(sec, event="seam_run_result", chair="c1", **dict({"valid": True, "late": False, "receipt": receipt}, **over))

        self.put(0, event="spawn", chair="c1", generation=1, vendor="claude")
        self.put(100, event="ran", chair="c1")
        seam(2000, 1105)                                             # 890 s of run, ending at its row
        seam(3000, 2100, late=True)
        seam(4000, 3100, valid=False, receipt=None)
        seam(5000, None)                                             # a runner from before started_at
        self.refresh()
        self.assertEqual(self.seconds(), (100, 990))


if __name__ == "__main__":
    unittest.main()
