"""P54-3d slice 1: the Claude hours audit (room/hoursbackfill.py) and the OC-only `hours` tool that serves it.
    python -m unittest room.tests.test_hoursbackfill
The audit credits nothing and writes only its derived scan cache, never a transcript, the log or the arc record: these tests pin that it keeps only the turn_duration fields, partitions what it finds by chair, session
and ET day as observed transcript turn time, names every gap, and digests its inputs so a changed input is a changed audit_id."""
import datetime
import itertools
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from room import arcid, config, db, hoursbackfill, hourscache, hourscodex, jsonstore, mcp, transcript
from room.occupancy import Principal
from room.store import Store
from room.tests import test_team_seat_op as base

ARC = "A"
CUT = datetime.datetime(2026, 12, 11, 12, 0, tzinfo=datetime.timezone.utc).timestamp()
H = 3_600_000


def turn(uuid, ts, ms, sid="s1", **extra):
    return json.dumps({"type": "system", "subtype": "turn_duration", "uuid": uuid, "timestamp": ts, "durationMs": ms,
                       "sessionId": sid, **extra})


def spawn(chair, generation, sid, vendor="claude", event="spawn", arc=ARC):
    return (1, "2026-12-01T00:00:00Z", arc, {"event": event, "chair": chair, "generation": generation, "session_id": sid,
                                             **({"vendor": vendor} if vendor else {})})


def forward(uuid, arc=ARC):
    return (2, "2026-12-11T00:00:00Z", arc, {"event": "claude_turn", "chair": "x", "turn_uuid": uuid, "duration_ms": 1})


class AuditBase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.opened = []

    def put(self, sid, *lines, raw=None):
        (self.dir / f"{sid}.jsonl").write_text(raw if raw is not None else "\n".join(lines) + "\n", encoding="utf-8")

    def path_of(self, chair, sid):
        self.opened.append(sid)
        return str(self.dir / f"{sid}.jsonl")

    def run_audit(self, rows, cut=CUT, chairs=(), detail=False, vendor="claude", **kw):
        return hoursbackfill.audit(rows, arc=ARC, cut=cut, path_of=self.path_of, vendor_of=lambda c: vendor, chairs=chairs, detail=detail, **kw)


class Audit(AuditBase):
    def test_turns_partition_by_chair_session_and_end_et_day_as_observed_turn_time(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H), turn("u2", "2026-12-10T16:00:00Z", H // 2),
                 turn("u3", "2026-12-11T03:30:00Z", H))        # 03:30Z is 22:30 ET on 12-10: the ET day, not the UTC one
        self.put("s2", turn("u4", "2026-12-10T17:00:00Z", 2 * H, sid="s2"))
        out = self.run_audit([spawn("engi1", 1, "s1"), spawn("engi2", 4, "s2")], detail=True)
        self.assertEqual(out["turns"]["eligible"], 4)
        self.assertEqual(out["turns"]["hours"], 4.5)
        self.assertEqual(out["days"], {"2026-12-10": {"turns": 4, "hours": 4.5}})
        self.assertEqual(out["coverage_columns"], ["chair", "session", "day", "turns", "hours", "first", "last"])
        self.assertEqual([r[:5] for r in out["coverage"]], [["engi1", "s1", "2026-12-10", 3, 2.5], ["engi2", "s2", "2026-12-10", 1, 2.0]])
        self.assertEqual(out["coverage"][0][5:], ["12-10 10:00", "12-10 22:30"])
        self.assertEqual(out["chairs"]["engi1"], {"sessions_found": 1, "turns": 3, "hours": 2.5, "first": "2026-12-10", "last": "2026-12-10"})
        for wording in ("OBSERVED TRANSCRIPT TURN TIME", "ENDED", "fallback_keyed", "not an exact chair-day total"):
            self.assertIn(wording, out["basis"])
        self.assertNotIn("LOWER BOUND", out["basis"])                                    # no unconditional bound is claimed
        compact = self.run_audit([spawn("engi1", 1, "s1"), spawn("engi2", 4, "s2")])
        self.assertEqual(compact["coverage"][0][:5], ["engi1", "2026-12-10", 1, 3, 2.5])    # chair, day, sessions, turns, hours
        self.assertEqual(compact["audit_id"], out["audit_id"])                             # detail changes the display, never the digest

    def test_a_fractional_cut_is_floored_once_so_the_filter_the_digest_and_the_echo_agree(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H), turn("u2", "2026-12-11T12:00:00.250Z", H))     # u2 is inside the fraction
        rows = [spawn("engi1", 1, "s1")]
        whole, fractional = self.run_audit(rows), self.run_audit(rows, cut=CUT + 0.75)
        self.assertEqual(fractional["cut"], "2026-12-11T12:00:00Z")
        self.assertEqual((fractional["turns"]["eligible"], fractional["turns"]["after_cut"]), (1, 1))
        self.assertEqual(fractional["audit_id"], whole["audit_id"])                      # one cut everywhere: the same audit as the whole second

    def test_a_sidechain_bad_duration_bad_time_bad_json_and_a_late_turn_are_counted_and_credit_nothing(self):
        self.put("s1", turn("ok", "2026-12-10T15:00:00Z", H),
                 turn("side", "2026-12-10T15:00:00Z", H, isSidechain=True),
                 turn("neg", "2026-12-10T15:00:00Z", -1), turn("big", "2026-12-10T15:00:00Z", 10 ** 400),
                 turn("nots", "garbage", H), turn("late", "2026-12-11T12:00:01Z", H),
                 '{"type":"system","subtype":"turn_duration" not json',
                 json.dumps({"type": "assistant", "turn_duration": 1}))     # carries the marker bytes, is not a turn_duration line
        n = self.run_audit([spawn("engi1", 1, "s1")])["turns"]
        self.assertEqual((n["eligible"], n["sidechain"], n["bad_duration"], n["bad_timestamp"], n["after_cut"], n["bad_lines"]),
                         (1, 1, 2, 1, 1, 1))
        self.assertEqual(n["hours"], 1.0)

    def test_only_the_named_fields_leave_the_file_and_no_content_is_in_the_result(self):
        secret = "MESSAGE-CONTENT-THAT-MUST-NOT-SURFACE"
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H, message={"content": secret}, cwd=secret),
                 json.dumps({"type": "user", "message": {"content": secret}}))
        out = self.run_audit([spawn("engi1", 1, "s1")], detail=True)
        self.assertNotIn(secret, json.dumps(out))
        self.assertEqual(out["turns"]["eligible"], 1)

    def test_a_forward_credited_uuid_is_skipped_and_every_input_moves_the_digest(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H), turn("u2", "2026-12-10T16:00:00Z", H))
        rows = [spawn("engi1", 1, "s1")]
        first = self.run_audit(rows)
        self.assertEqual(first["audit_id"], self.run_audit(rows)["audit_id"])
        skipped = self.run_audit(rows + [forward("u1")])
        self.assertEqual((skipped["turns"]["forward_skipped"], skipped["turns"]["eligible"], skipped["turns"]["hours"]), (1, 1, 1.0))
        self.assertNotEqual(skipped["audit_id"], first["audit_id"])                         # a forward uuid added
        self.assertEqual(self.run_audit(rows + [forward("unrelated")])["audit_id"], first["audit_id"])    # one it never met is no input
        self.assertNotEqual(self.run_audit(rows, cut=CUT + 1)["audit_id"], first["audit_id"])             # the cut
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H + 1), turn("u2", "2026-12-10T16:00:00Z", H))
        self.assertNotEqual(self.run_audit(rows)["audit_id"], first["audit_id"])                         # a line edited
        self.assertEqual(self.run_audit(rows + [forward("u1", arc="OTHER")])["turns"]["forward_skipped"], 0)   # another arc's row is no input

    def test_a_uuid_repeated_across_files_counts_once_and_a_missing_uuid_is_keyed_apart_and_counted(self):
        self.put("s1", turn("dup", "2026-12-10T15:00:00Z", H), turn(None, "2026-12-10T16:00:00Z", H))
        self.put("s2", turn("dup", "2026-12-10T15:00:00Z", H, sid="s2"), turn(None, "2026-12-10T16:00:00Z", H, sid="s2"))
        n = self.run_audit([spawn("engi1", 1, "s1"), spawn("engi1", 2, "s2")])["turns"]
        self.assertEqual((n["eligible"], n["repeats_dropped"], n["same_uuid_two_sessions"], n["fallback_keyed"]), (3, 1, 1, 2))

    def test_a_missing_file_and_a_chair_with_no_session_are_gaps_never_zero_work(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        out = self.run_audit([spawn("engi1", 1, "s1"), spawn("engi1", 2, "gone"), spawn("engi1", 2, "gone2", event="occupant_activated")],
                             chairs=["engi1", "engi9"])
        self.assertEqual({k: out["gaps"][k] for k in ("missing_files", "chairs_without_session")},
                         {"missing_files": {"engi1": {2: 2}}, "chairs_without_session": ["engi9"]})
        self.assertEqual((out["sessions"]["mapped"], out["sessions"]["found"], out["sessions"]["missing"]), (3, 1, 2))
        self.assertEqual(self.run_audit([spawn("engi1", 2, "gone")], detail=True)["gaps"]["missing_files"], {"engi1": {2: ["gone"]}})
        self.assertEqual(self.run_audit([spawn("engi1", 2, "gone")])["coverage"], [])        # a gap has no coverage row

    def test_a_spent_deadline_stops_the_scan_and_the_partial_result_carries_no_audit_id(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        self.put("s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        rows = [spawn("engi1", 1, "s1"), spawn("engi1", 2, "s2")]
        ticks = itertools.chain([0], itertools.repeat(2))                # the first check is inside the budget, every later one is past it
        out = hoursbackfill.audit(rows, arc=ARC, cut=CUT, path_of=self.path_of, vendor_of=lambda c: "claude", deadline=1,
                                  clock=lambda: next(ticks))
        self.assertEqual(self.opened, ["s1"])                           # the second file was never opened
        self.assertEqual((out["complete"], out["audit_id"]), (False, None))
        self.assertEqual({k: out["scan"][k] for k in ("sessions_total", "read", "remaining")}, {"sessions_total": 2, "read": 1, "remaining": 1})
        self.assertTrue(out["basis"].startswith("PARTIAL, no audit_id"))
        self.assertEqual((out["turns"]["eligible"], out["turns"]["hours"]), (1, 1.0))     # what was read is still reported
        whole = self.run_audit(rows)                                    # no deadline, or one not reached: the whole corpus, with its id
        self.assertEqual((whole["complete"], whole["scan"]["remaining"], len(whole["audit_id"])), (True, 0, 64))
        far = hoursbackfill.audit(rows, arc=ARC, cut=CUT, path_of=self.path_of, vendor_of=lambda c: "claude", deadline=10, clock=lambda: 0)
        self.assertEqual(far["audit_id"], whole["audit_id"])

    def test_an_unreadable_file_is_a_read_error_with_its_path_not_a_missing_file(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        (self.dir / "bad.jsonl").mkdir()                                # open() on a directory raises an OSError that is not FileNotFoundError
        out = self.run_audit([spawn("engi1", 1, "s1"), spawn("engi1", 1, "bad"), spawn("engi1", 1, "gone")])
        self.assertEqual((out["complete"], out["audit_id"]), (False, None))
        self.assertEqual(out["scan"]["read_error_count"], 1)
        error = out["scan"]["read_errors"][0]
        self.assertEqual((error["chair"], error["generation"], error["path"]), ("engi1", 1, str(self.dir / "bad.jsonl")))
        self.assertIn("Error", error["error"])
        self.assertEqual(out["gaps"]["missing_files"], {"engi1": {1: 1}})     # only the file that is not there is a missing file
        self.assertEqual((out["sessions"]["found"], out["sessions"]["missing"], out["turns"]["eligible"]), (1, 1, 1))

    def test_a_missing_file_alone_leaves_the_scan_complete(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        out = self.run_audit([spawn("engi1", 1, "s1"), spawn("engi1", 1, "gone")])
        self.assertEqual((out["complete"], out["scan"]["read_error_count"], len(out["audit_id"])), (True, 0, 64))

    def test_a_session_is_mapped_from_the_room_rows_of_this_arc_and_a_codex_one_is_never_opened(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        rows = [spawn("engi1", 1, "s1"), spawn("engi1", 1, "s1", event="occupant_candidate"), spawn("engi2", 1, "s1"),
                spawn("codexa", 1, "cx", vendor="codex"), spawn("elsewhere", 1, "o", arc="OTHER"),
                (3, "t", ARC, {"event": "spawn", "chair": "engi1", "generation": None, "session_id": "nogen"})]
        out = self.run_audit(rows)
        self.assertEqual(self.opened, ["s1"])                         # not cx (codex), not o (another arc), not nogen (no generation)
        self.assertEqual((out["sessions"]["mapped"], out["sessions"]["non_claude"], out["sessions"]["conflicts"]), (1, 1, 1))

    def test_a_vendor_unstamped_row_takes_the_chairs_registry_vendor(self):
        self.assertEqual(self.run_audit([spawn("engi1", 1, "s1", vendor=None)], vendor="codex")["sessions"]["non_claude"], 1)
        self.assertEqual(self.run_audit([spawn("engi1", 1, "s1", vendor=None)], vendor="claude")["sessions"]["mapped"], 1)

    def test_the_audit_never_writes_a_transcript(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        before = {p.name: p.read_bytes() for p in self.dir.iterdir()}
        rows = [spawn("engi1", 1, "s1")]
        self.run_audit(rows)
        self.assertEqual({p.name: p.read_bytes() for p in self.dir.iterdir()}, before)
        self.assertEqual(rows, [spawn("engi1", 1, "s1")])


def named(rowid, ts, sid, event="occupant_candidate", chair="engi1", generation=1):
    return (rowid, ts, ARC, {"event": event, "chair": chair, "generation": generation, "session_id": sid, "vendor": "claude"})


class Located(AuditBase):
    """P54-3e S2b: a session whose file is not at its chair's folder is sought by exact name under the projects root, a gap is dated by
    the room's first record naming it, and the room's own forward rows are tabled beside the transcript figures."""

    def setUp(self):
        super().setUp()
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        for folder in ("a", "b"):
            (self.root / folder).mkdir()

    def assertUnsearched(self, out):
        """A search that did not finish never says a session is absent at known paths: it says UNSEARCHED, and still gives no audit_id."""
        self.assertEqual(out["audit_id"], None)
        self.assertTrue(out["gaps"]["missing_basis"].startswith("UNSEARCHED"), out["gaps"]["missing_basis"])
        self.assertIn("not shown absent at known paths", out["gaps"]["missing_basis"])

    def elsewhere(self, folder, sid, *lines):
        (self.root / folder / f"{sid}.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_a_file_in_another_folder_is_found_counted_and_reported_relocated_and_a_missing_one_is_not_everywhere_absent(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        self.elsewhere("b", "s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        rows = [spawn("engi1", 1, "s1"), spawn("engi1", 1, "s2"), spawn("engi1", 1, "s3")]
        out = self.run_audit(rows, detail=True, root=self.root)
        self.assertEqual((out["complete"], out["turns"]["eligible"], out["turns"]["hours"]), (True, 2, 2.0))
        self.assertEqual((out["sessions"]["found"], out["sessions"]["relocated"], out["sessions"]["missing"]), (2, 1, 1))
        self.assertEqual(out["gaps"]["relocated"], {"files": 1, "by_folder": {"b": 1},
                                                    "sessions": [{"chair": "engi1", "generation": 1, "session": "s2", "folder": "b"}]})
        self.assertEqual(out["gaps"]["missing_files"], {"engi1": {1: ["s3"]}})
        self.assertIn("absent at known paths", out["gaps"]["missing_basis"])
        self.assertIn("other locations unknown", out["gaps"]["missing_basis"])
        self.assertNotIn("everywhere", out["gaps"]["missing_basis"])
        self.assertEqual((out["scan"]["listing"], out["scan"]["listing_folders"], out["scan"]["listing_error_count"]), ("complete", 2, 0))
        self.assertNotIn("sessions", self.run_audit(rows, root=self.root)["gaps"]["relocated"])           # the session list is detail only
        self.put("s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))                                   # the same file at its own folder
        self.assertEqual(self.run_audit(rows, root=self.root)["audit_id"], out["audit_id"])               # reading it elsewhere gives the same audit

    def test_without_a_root_or_a_missing_session_no_listing_is_made(self):
        self.elsewhere("b", "s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        rows = [spawn("engi1", 1, "s2")]
        off = self.run_audit(rows)
        self.assertEqual((off["scan"]["listing"], off["sessions"]["missing"], off["sessions"]["relocated"]), ("off", 1, 0))
        self.assertIn("seated folder only", off["gaps"]["missing_basis"])
        self.put("s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        self.assertEqual(self.run_audit(rows, root=self.root)["scan"]["listing"], "not needed")

    def test_a_missing_session_is_dated_by_the_earliest_room_row_naming_it_whatever_its_order(self):
        rows = [spawn("engi1", 1, "gone"), named(5, "2026-11-20T15:00:00Z", "gone"),            # the spawn is 12-01 00:00Z, a later row names it 11-20
                named(6, "2026-12-03T15:00:00Z", "gone2"), named(7, "garbage", "gone3")]
        out = self.run_audit(rows, root=self.root)
        self.assertEqual(out["gaps"]["missing_by_day"], {"engi1": {"2026-11-20": 1, "2026-12-03": 1, "unknown": 1}})
        self.assertEqual((out["complete"], out["sessions"]["missing"]), (True, 3))                 # a gap leaves the scan complete

    def test_a_listing_error_is_named_and_leaves_no_audit_id_never_read_as_missing(self):
        gone = self.root / "no-such-root"
        out = self.run_audit([spawn("engi1", 1, "s1")], root=gone)
        self.assertEqual((out["complete"], out["audit_id"], out["scan"]["listing_error_count"]), (False, None, 1))
        self.assertEqual(out["scan"]["listing_errors"][0]["folder"], str(gone))
        self.assertUnsearched(out)
        self.elsewhere("a", "s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        real = hoursbackfill.os.scandir

        def scandir(path):
            if Path(path) == self.root / "b":
                raise PermissionError(13, "denied")
            return real(path)
        with mock.patch.object(hoursbackfill.os, "scandir", scandir):
            out = self.run_audit([spawn("engi1", 1, "s2"), spawn("engi1", 1, "s3")], root=self.root)
        self.assertEqual((out["complete"], out["audit_id"], out["sessions"]["relocated"]), (False, None, 1))     # what listed is still found
        self.assertEqual(out["scan"]["listing_errors"], [{"folder": str(self.root / "b"), "error": "PermissionError: denied"}])
        self.assertUnsearched(out)                                      # s3 is not found, and folder b was never searched

    def test_a_deadline_inside_the_listing_is_partial_with_no_audit_id_and_no_file_opened_from_it(self):
        self.elsewhere("a", "s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        ticks = itertools.chain([0, 0], itertools.repeat(2))              # inside the budget for the session check and the first folder
        out = self.run_audit([spawn("engi1", 1, "s2")], root=self.root, deadline=1, clock=lambda: next(ticks))
        self.assertEqual((out["complete"], out["audit_id"], out["scan"]["listing"], out["scan"]["remaining"]), (False, None, "partial", 1))
        self.assertEqual((out["sessions"]["found"], out["sessions"]["missing"], out["turns"]["eligible"]), (0, 1, 0))
        self.assertUnsearched(out)
        ticks = itertools.chain([0, 0, 0], itertools.repeat(2))           # the listing finishes; the deadline passes before the relocated read
        out = self.run_audit([spawn("engi1", 1, "s2")], root=self.root, deadline=1, clock=lambda: next(ticks))
        self.assertEqual((out["complete"], out["scan"]["listing"], out["scan"]["remaining"], out["turns"]["eligible"]), (False, "complete", 1, 0))
        self.assertUnsearched(out)
        ticks = itertools.chain([2], itertools.repeat(2))                 # the deadline is spent before the first file: no listing was made
        out = self.run_audit([spawn("engi1", 1, "s2")], root=self.root, deadline=1, clock=lambda: next(ticks))
        self.assertEqual((out["scan"]["listing"], out["scan"]["remaining"], out["sessions"]["missing"]), ("not needed", 1, 0))

    def test_the_forward_rows_are_tabled_per_chair_and_the_et_day_of_the_turns_own_time_and_are_no_digest_input(self):
        def claude_turn(rowid, chair, uuid, turn_ts, ms, arc=ARC):
            return (rowid, "2026-12-11T00:00:00Z", arc, {"event": "claude_turn", "chair": chair, "turn_uuid": uuid, "turn_ts": turn_ts,
                                                         "duration_ms": ms})
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        base = [spawn("engi1", 1, "s1")]
        rows = base + [claude_turn(3, "engi1", "a", "2026-12-10T15:00:00Z", H), claude_turn(4, "engi1", "b", "2026-12-10T16:00:00Z", H // 2),
                       claude_turn(5, "engi1", "c", "2026-12-11T03:30:00Z", H),          # 22:30 ET on 12-10
                       claude_turn(6, "engi2", "d", "2026-12-11T15:00:00Z", 2 * H),
                       claude_turn(7, "engi2", "e", "2026-12-11T15:00:00Z", None),       # no usable duration
                       claude_turn(8, "engi2", "f", "garbage", H),                       # no usable time
                       claude_turn(9, "engi3", "g", "2026-12-11T15:00:00Z", H, arc="OTHER")]
        out = self.run_audit(rows)["forward"]
        self.assertEqual(out["columns"], ["chair", "day", "rows", "hours"])
        self.assertEqual(out["table"], [["engi1", "2026-12-10", 3, 2.5], ["engi2", "2026-12-11", 1, 2.0]])
        self.assertEqual((out["unusable_rows"], out["hours"]), (2, 4.5))
        self.assertIn("not proven card credit", out["basis"])
        self.assertEqual(self.run_audit(rows)["audit_id"], self.run_audit(base)["audit_id"])       # display only: none of these uuids is a file's


class Cached(AuditBase):
    """P54-3e S2a: the scan cache. A cached scan finishes what one budget could not, equals a cold scan, and is only ever trusted
    for a file whose complete read is still the file on disk."""

    def setUp(self):
        super().setUp()
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state, ignore_errors=True)
        self.cache_path = self.state / "hours_scan.json"

    def cached(self, rows, cut=CUT, **kw):
        cache = hourscache.Cache(self.cache_path)
        out = hoursbackfill.audit(rows, arc=ARC, cut=cut, path_of=self.path_of, vendor_of=lambda c: "claude", cache=cache, **kw)
        return out, cache

    def two(self):
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H))
        self.put("s2", turn("u2", "2026-12-10T16:00:00Z", H, sid="s2"))
        return [spawn("engi1", 1, "s1"), spawn("engi1", 2, "s2")]

    def test_a_second_call_reads_no_file_and_gives_the_cold_audit_id(self):
        rows = self.two()
        cold = self.run_audit(rows)
        first, _ = self.cached(rows)
        second, _ = self.cached(rows)
        self.assertEqual({k: first["scan"][k] for k in ("cache", "cache_hits", "files_read")}, {"cache": "cold", "cache_hits": 0, "files_read": 2})
        self.assertGreater(first["scan"]["bytes_read"], 0)
        self.assertEqual({k: second["scan"][k] for k in ("cache", "cache_hits", "files_read", "bytes_read")},
                         {"cache": "warm", "cache_hits": 2, "files_read": 0, "bytes_read": 0})
        self.assertEqual(first["audit_id"], cold["audit_id"])                           # cold, first cached and fully cached agree
        self.assertEqual(second["audit_id"], cold["audit_id"])
        self.assertEqual((second["turns"], second["coverage"]), (cold["turns"], cold["coverage"]))

    def test_a_deadline_stop_saves_what_was_read_and_the_next_call_finishes_under_the_same_cut(self):
        rows = self.two()
        ticks = itertools.chain([0, 0], itertools.repeat(2))
        partial, cache = self.cached(rows, deadline=1, clock=lambda: next(ticks))
        self.assertEqual((partial["complete"], partial["audit_id"], partial["scan"]["remaining"]), (False, None, 1))
        self.assertEqual(sorted(hourscache.Cache(self.cache_path).files), [str(self.dir / "s1.jsonl")])   # progress is on disk
        self.assertEqual(hourscache.Cache(self.cache_path).pending, {ARC: partial["cut"]})                  # and the cut it ran under
        done, _ = self.cached(rows)
        self.assertEqual((done["complete"], done["scan"]["cache_hits"], done["scan"]["files_read"]), (True, 1, 1))
        self.assertEqual(done["audit_id"], self.run_audit(rows)["audit_id"])
        self.assertEqual(hourscache.Cache(self.cache_path).pending, {})                                     # a finished scan holds no cut

    def test_a_grown_file_is_read_again_and_the_change_moves_the_audit_id(self):
        rows = self.two()
        first, _ = self.cached(rows)
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H), turn("u3", "2026-12-10T17:00:00Z", H))
        again, _ = self.cached(rows)
        self.assertEqual((again["scan"]["cache_hits"], again["scan"]["files_read"], again["turns"]["eligible"]), (1, 1, 3))
        self.assertNotEqual(again["audit_id"], first["audit_id"])
        self.assertEqual(again["audit_id"], self.run_audit(rows)["audit_id"])

    def test_a_file_that_changed_during_its_read_is_used_once_and_never_cached(self):
        rows = self.two()
        real = hoursbackfill._lines
        with mock.patch.object(hoursbackfill, "_lines", lambda p: real(p)[:4] + (False,)):     # the post-read stat disagreed
            out, _ = self.cached(rows)
        self.assertEqual((out["turns"]["eligible"], out["scan"]["files_read"]), (2, 2))
        self.assertFalse(self.cache_path.exists())
        self.assertEqual(self.cached(rows)[0]["scan"]["files_read"], 2)

    def test_a_missing_corrupt_or_wrong_version_cache_rebuilds_without_an_error(self):
        rows = self.two()
        cold = self.run_audit(rows)["audit_id"]
        self.assertEqual(self.cached(rows)[0]["scan"]["cache"], "cold")                  # missing
        for text in ("{not json", json.dumps({"version": 99, "files": {}, "pending": {}}),
                     json.dumps({"version": hourscache.VERSION, "files": {"x": {"size": "big"}}, "pending": {}}),
                     json.dumps({"version": hourscache.VERSION, "files": {}, "pending": {ARC: 5}}), "[]"):
            self.cache_path.write_text(text, encoding="utf-8")
            out, _ = self.cached(rows)
            self.assertTrue(out["scan"]["cache"].startswith("rebuilt"), out["scan"]["cache"])
            self.assertEqual((out["complete"], out["audit_id"], out["scan"]["files_read"]), (True, cold, 2))
        self.assertEqual(self.cached(rows)[0]["scan"]["cache"], "warm")                  # the rebuilt file is trusted again

    def test_the_cache_holds_the_five_turn_fields_and_control_metadata_and_no_content(self):
        secret = "MESSAGE-CONTENT-THAT-MUST-NOT-SURFACE"
        self.put("s1", turn("u1", "2026-12-10T15:00:00Z", H, message={"content": secret}, cwd=secret),
                 json.dumps({"type": "user", "message": {"content": secret}}))
        self.cached([spawn("engi1", 1, "s1")])
        text = self.cache_path.read_text(encoding="utf-8")
        self.assertNotIn(secret, text)
        data = json.loads(text)
        self.assertEqual(set(data), {"version", "files", "pending"})
        entry = data["files"][str(self.dir / "s1.jsonl")]
        self.assertEqual(set(entry), {"size", "mtime_ns", "bad", "lines"})
        self.assertEqual(entry["lines"], [["u1", "s1", "2026-12-10T15:00:00Z", H, None]])          # uuid, sessionId, timestamp, durationMs, isSidechain

    def test_a_failed_cache_write_is_named_and_the_audit_is_still_whole(self):
        rows = self.two()
        with mock.patch.object(hourscache.jsonstore, "write_atomic", side_effect=PermissionError(13, "denied")):
            out, _ = self.cached(rows)
        self.assertEqual((out["complete"], out["scan"]["cache_error"]), (True, "PermissionError: denied"))
        self.assertEqual(out["audit_id"], self.run_audit(rows)["audit_id"])

    def test_without_a_cache_every_file_is_read_and_the_field_says_so(self):
        out = self.run_audit(self.two())
        self.assertEqual((out["scan"]["cache"], out["scan"]["cache_hits"], out["scan"]["files_read"], out["scan"]["cache_error"]), ("off", 0, 2, None))


def codex(rowid, turn_id, status, ms=None, chair="revw", arc=ARC, kind="system", ts="2026-12-10T15:00:00Z"):
    meta = {"event": "turn", "turn": turn_id, "status": status, "duration_ms": ms}
    if chair is not None:
        meta["chair"] = chair
    return (rowid, ts, arc, kind, meta)


class Census(unittest.TestCase):
    """P54-3e S2c: the Codex census puts every `turn` row in one bucket, in the tracker's own terms."""

    def test_every_finished_row_lands_in_one_bucket_and_the_credited_ones_sum_by_et_day_and_chair(self):
        rows = [codex(1, "t1", "inProgress"), codex(2, "t1", "completed", H),
                codex(3, "t2", "inProgress", chair="qca"), codex(4, "t2", "interrupted", H // 2, chair="qca"),      # an interrupted turn with a duration is credited
                codex(5, "t3", "completed", None), codex(6, "t4", "completed", -1), codex(7, "t5", "completed", True),
                codex(8, "t6", "completed", H // 2, chair=None),                      # carries a duration, has no chair: dropped by hour_events
                codex(9, "t7", "completed", H, arc=None),                             # no arc
                codex(10, "t8", "completed", H, kind="say"),                          # not a system row
                codex(11, "x", "completed", H, arc="OTHER"),
                codex(12, "t9", "inProgress", chair="engi"),                          # started, never finished
                codex(13, "t10", "completed", H, ts="2026-12-11T03:30:00Z")]          # 03:30Z is 22:30 ET on 12-10
        out = hourscodex.census(rows, ARC, card_hours=3.0, detail=True)
        self.assertEqual(out["rows"], {"turn_rows": 13, "other_arc": 1, "started": 3, "finished": 9, "credited": 3, "no_duration": 3})
        self.assertEqual(out["credited_hours"], 2.5)
        self.assertEqual(out["card"], {"codex_work_hours": 3.0, "difference": 0.5})
        self.assertEqual(out["days"], {"2026-12-10": {"credited": 3, "hours": 2.5}})
        self.assertEqual(out["dropped"], {"no_arc": {"rows": 1, "with_duration": 1, "hours": 1.0},
                                          "no_chair": {"rows": 1, "with_duration": 1, "hours": 0.5},
                                          "not_system": {"rows": 1, "with_duration": 1, "hours": 1.0}})
        self.assertEqual(out["started_never_finished"], {"turns": 1, "by_chair": {"engi": 1}})
        self.assertEqual(out["finished_by_status"], {"completed": 8, "interrupted": 1})
        self.assertEqual(out["chairs"]["revw"], {"credited": 2, "hours": 2.0, "no_duration": 3, "unfinished": 0})
        buckets = out["rows"]["credited"] + out["rows"]["no_duration"] + sum(d["rows"] for d in out["dropped"].values())
        self.assertEqual(buckets, out["rows"]["finished"])                            # nothing finished falls outside a bucket

    def test_no_card_figure_leaves_the_comparison_empty_and_the_day_table_is_detail_only(self):
        out = hourscodex.census([codex(1, "t1", "completed", H)], ARC)
        self.assertEqual(out["card"], {"codex_work_hours": None, "difference": None})
        self.assertNotIn("days", out)
        for wording in ("Reviewer receipts are not read", "definition"):
            self.assertIn(wording, out["basis"])

    def test_the_four_wording_claims_are_pinned_in_the_basis_and_the_docstring(self):
        basis = hourscodex.census([], ARC)["basis"]
        for phrase in ("credited means eligible in the tracker's terms", "persisted per-arc work cursor", "not demonstrated card credit",
                       "may still be running", "independent samples with no guaranteed lag bound", "ET day its finish row was written"):
            self.assertIn(phrase, basis)
        self.assertNotIn("credited is what the card counts", basis)
        self.assertNotIn("time the card does not hold", basis)
        doc = " ".join(hourscodex.__doc__.split())
        for phrase in ("eligible in the tracker's terms", "persisted per-arc work cursor", "may still be running", "independent samples",
                       "ET day its finish row was written"):
            self.assertIn(phrase, doc)

    def test_the_census_reads_and_changes_nothing(self):
        rows = [codex(1, "t1", "completed", H)]
        before = json.dumps(rows)
        hourscodex.census(rows, ARC, detail=True)
        self.assertEqual(json.dumps(rows), before)


class HoursTool(base.TeamBase):
    """The tool's gate and its end to end, on test_team_tool's fixtures: oc (OC) and cc1 (ENG) on the room's arc."""

    def setUp(self):
        super().setUp()
        for target, name, value in ((hourscache, "PATH", self.tmp / "hours_scan.json"), (arcid, "PATH", self.tmp / "arc_identity.json")):
            patch_path = mock.patch.object(target, name, value)                              # never the real state directory
            patch_path.start()
            self.addCleanup(patch_path.stop)
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.seats = self.seats
        self.proj = self.tmp / "projects"
        patch = mock.patch.object(config, "PROJECTS_DIR", self.proj)
        patch.start()
        self.addCleanup(patch.stop)
        self.room.occupancy = SimpleNamespace(seating=SimpleNamespace(workspace=lambda chair: r"C:\ws\tree"))

    def call(self, who, args):
        return mcp.handle(self.room, who, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                           "params": {"name": "hours", "arguments": args}})["result"]

    def refused(self, who, args, word):
        r = self.call(who, args)
        self.assertTrue(r["isError"], r)
        self.assertIn(word, r["content"][0]["text"])

    def test_only_the_current_oc_uses_it_and_a_lease_does_not_cover_it(self):
        self.refused("cc1", {"op": "audit"}, "holds no OC")
        self.refused("jake", {"op": "audit"}, "holds no OC")
        self.room.occupancy = None                      # no seating to consult: a predecessor's lease is denied by name
        with self.assertRaises(mcp.ToolError):
            self.room.call(Principal("oc", 3, "prev"), "hours", {"op": "audit"})

    def test_an_unhandled_key_a_second_op_and_a_bad_value_are_refused_by_name(self):
        self.refused("oc", {"op": "audit", "backfill": True}, "does not take ['backfill']")
        self.refused("oc", {"op": "backfill"}, "op is audit")
        self.refused("oc", {"op": "audit", "detail": "yes"}, "detail is true or false")
        self.refused("oc", {"op": "audit", "cut": "not a time"}, "cut is a past ISO instant")
        self.refused("oc", {"op": "audit", "cut": "2999-01-01T00:00:00Z"}, "cut is a past ISO instant")
        for bad in (0, 301, -5, "5", True, 2.5):
            self.refused("oc", {"op": "audit", "max_seconds": bad}, "max_seconds is a whole number from 1 to 300")
        self.assertEqual(mcp.Room.TOOLS["hours"]["required"], ["op"])
        description = mcp.Room.TOOLS["hours"]["description"]
        self.assertNotIn("LOWER BOUND", description)
        self.assertIn("OBSERVED TRANSCRIPT TURN TIME", description)
        self.assertEqual(mcp.Room.TOOLS["hours"]["properties"]["op"]["enum"], ["audit", "codex", "seated"])
        self.assertIn("op codex", description)
        self.assertIn("op seated", description)

    def test_op_seated_refuses_a_bad_value_or_an_unhandled_key_by_name(self):
        self.refused("oc", {"op": "seated", "cut": "2026-12-01T00:00:00Z"}, "takes only t_minutes, max_seconds, quiet_from and quiet_to")
        for bad in (0, 61, "5", True):
            self.refused("oc", {"op": "seated", "t_minutes": bad}, "t_minutes is a whole number from 1 to 60")
        self.refused("oc", {"op": "seated", "max_seconds": 0}, "max_seconds is a whole number from 1 to 300")
        self.refused("oc", {"op": "seated", "quiet_from": "2026-12-01T00:00:00Z"}, "quiet_from and quiet_to are both ISO instants")
        self.refused("oc", {"op": "seated", "quiet_from": "2026-12-02T00:00:00Z", "quiet_to": "2026-12-01T00:00:00Z"}, "quiet_to after quiet_from")
        self.refused("oc", {"op": "audit", "t_minutes": 5}, "op audit takes only cut, detail and max_seconds")
        self.refused("cc1", {"op": "seated"}, "holds no OC")

    def test_op_seated_runs_read_only_on_the_rooms_own_log(self):
        before = self.log.head()
        out = self.call("oc", {"op": "seated", "max_seconds": 30})["structuredContent"]
        self.assertTrue(out["complete"], out)
        self.assertEqual((out["op"], out["arc"], out["t_seconds"]), ("seated", self.room._arc("oc"), 300))
        self.assertEqual(self.log.head(), before)                     # nothing is written

    def test_a_daemon_with_no_seating_refuses_by_name(self):
        self.room.occupancy = None
        self.refused("oc", {"op": "audit"}, "no seating")

    def test_audit_reads_the_log_and_the_transcript_echoes_its_cut_and_writes_to_neither(self):
        arc = self.room._arc("oc")
        for meta in ({"event": "spawn", "chair": "engi4", "generation": 3, "session_id": "s1", "vendor": "claude"},
                     {"event": "claude_turn", "chair": "engi4", "generation": 3, "turn_uuid": "u1", "duration_ms": H}):
            db.record(self.log, self.store, frm="room", to=["engi4"], kind="system", arc=arc, body="x", meta=meta)
        path = Path(transcript.transcript_path(r"C:\ws\tree", "s1"))
        path.parent.mkdir(parents=True)
        path.write_text("\n".join([turn("u1", "2026-12-10T15:00:00Z", H), turn("u2", "2026-12-10T16:00:00Z", H // 2)]) + "\n",
                        encoding="utf-8")
        head, before = self.log.head(), path.read_bytes()
        out = self.call("oc", {"op": "audit", "cut": "2026-12-11T12:00:00Z", "detail": True, "max_seconds": 60})["structuredContent"]
        self.assertEqual((out["cut"], out["detail"], out["arc"], out["max_seconds"]), ("2026-12-11T12:00:00Z", True, arc, 60))
        self.assertEqual((out["complete"], len(out["audit_id"])), (True, 64))
        self.assertEqual((out["turns"]["eligible"], out["turns"]["forward_skipped"], out["turns"]["hours"]), (1, 1, 0.5))
        self.assertEqual(out["coverage"][0][:5], ["engi4", "s1", "2026-12-10", 1, 0.5])
        self.assertIn("engi4", out["chairs"])
        self.assertEqual((self.log.head(), path.read_bytes()), (head, before))        # nothing written, to the log or the file

    def test_an_unfinished_scans_cut_is_resumed_an_explicit_cut_wins_and_a_finished_scan_releases_it(self):
        arc = self.room._arc("oc")
        cache = hourscache.Cache()
        cache.hold_cut(arc, "2026-12-10T00:00:00Z")
        cache.save()
        self.assertEqual(self.call("oc", {"op": "audit"})["structuredContent"]["cut"], "2026-12-10T00:00:00Z")      # resumed
        self.assertEqual(hourscache.Cache().pending, {})                                                           # finished: released
        cache.hold_cut(arc, "2026-12-10T00:00:00Z")
        cache.save()
        self.assertEqual(self.call("oc", {"op": "audit", "cut": "2026-12-09T00:00:00Z"})["structuredContent"]["cut"], "2026-12-09T00:00:00Z")
        self.assertNotEqual(self.call("oc", {"op": "audit"})["structuredContent"]["cut"], "2026-12-10T00:00:00Z")   # nothing held now

    def test_a_fractional_cut_echoes_whole_seconds_whether_given_or_held_and_a_reaudit_under_the_echo_is_the_same_audit(self):
        arc = self.room._arc("oc")
        given = self.call("oc", {"op": "audit", "cut": "2026-12-11T12:00:00.750Z"})["structuredContent"]
        self.assertEqual(given["cut"], "2026-12-11T12:00:00Z")
        self.assertEqual(self.call("oc", {"op": "audit", "cut": given["cut"]})["structuredContent"]["audit_id"], given["audit_id"])
        cache = hourscache.Cache()
        cache.hold_cut(arc, "2026-12-10T00:00:00.500Z")
        cache.save()
        self.assertEqual(self.call("oc", {"op": "audit"})["structuredContent"]["cut"], "2026-12-10T00:00:00Z")

    def test_a_session_file_under_another_project_folder_is_found_by_exact_name_through_the_tool(self):
        arc = self.room._arc("oc")
        db.record(self.log, self.store, frm="room", to=["engi4"], kind="system", arc=arc, body="x",
                  meta={"event": "spawn", "chair": "engi4", "generation": 3, "session_id": "s1", "vendor": "claude"})
        path = self.proj / "some-other-slug" / "s1.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(turn("u1", "2026-12-10T15:00:00Z", H) + "\n", encoding="utf-8")
        out = self.call("oc", {"op": "audit", "cut": "2026-12-11T12:00:00Z"})["structuredContent"]
        self.assertEqual((out["complete"], out["sessions"]["found"], out["sessions"]["relocated"], out["sessions"]["missing"]), (True, 1, 1, 0))
        self.assertEqual(out["gaps"]["relocated"]["by_folder"], {"some-other-slug": 1})
        self.assertEqual(out["scan"]["listing_folders"], 1)

    def test_the_tool_scans_through_the_cache_and_a_second_call_reads_nothing(self):
        arc = self.room._arc("oc")
        db.record(self.log, self.store, frm="room", to=["engi4"], kind="system", arc=arc, body="x",
                  meta={"event": "spawn", "chair": "engi4", "generation": 3, "session_id": "s1", "vendor": "claude"})
        path = Path(transcript.transcript_path(r"C:\ws\tree", "s1"))
        path.parent.mkdir(parents=True)
        path.write_text(turn("u1", "2026-12-10T15:00:00Z", H) + "\n", encoding="utf-8")
        args = {"op": "audit", "cut": "2026-12-11T12:00:00Z"}
        first, second = (self.call("oc", args)["structuredContent"] for _ in range(2))
        self.assertEqual((first["scan"]["files_read"], first["scan"]["cache_hits"]), (1, 0))
        self.assertEqual((second["scan"]["files_read"], second["scan"]["cache_hits"], second["scan"]["cache"]), (0, 1, "warm"))
        self.assertEqual(first["audit_id"], second["audit_id"])

    def test_codex_is_oc_only_takes_only_detail_and_refuses_the_audit_keys_by_name(self):
        self.refused("cc1", {"op": "codex"}, "holds no OC")
        self.refused("oc", {"op": "codex", "cut": "2026-12-10T00:00:00Z"}, "op codex takes only detail, not ['cut']")
        self.refused("oc", {"op": "codex", "max_seconds": 5}, "op codex takes only detail, not ['max_seconds']")
        self.refused("oc", {"op": "codex", "detail": 1}, "detail is true or false")
        self.refused("oc", {"op": "codex", "audit_id": "x"}, "does not take ['audit_id']")

    def test_codex_counts_the_logs_turn_rows_beside_the_cards_stored_figure_and_writes_nothing(self):
        arc = self.room._arc("oc")
        rows = [("revw", {"event": "turn", "turn": "t1", "status": "inProgress"}),
                ("revw", {"event": "turn", "turn": "t1", "status": "completed", "duration_ms": H}),
                ("qca", {"event": "turn", "turn": "t2", "status": "inProgress"}),               # started, never finished
                (None, {"event": "turn", "turn": "t3", "status": "completed", "duration_ms": H // 2})]    # no chair: dropped
        for chair, meta in rows:
            db.record(self.log, self.store, frm="room", to=["engi4"], kind="system", arc=arc, body="x",
                      meta=dict(meta, **({"chair": chair} if chair else {})))
        jsonstore.write_atomic(arcid.PATH, {arc: {"work_hours": {"claude": 5.0, "codex": 1.0}}})
        head, stored = self.log.head(), arcid.PATH.read_bytes()
        out = self.call("oc", {"op": "codex", "detail": True})["structuredContent"]
        self.assertEqual((out["op"], out["arc"], out["log_head"]), ("codex", arc, head))
        self.assertEqual((out["rows"]["credited"], out["credited_hours"]), (1, 1.0))
        self.assertEqual(out["card"], {"codex_work_hours": 1.0, "difference": 0.0})              # the card agrees with the rows it counts
        self.assertEqual(out["dropped"]["no_chair"]["rows"], 1)
        self.assertEqual(out["started_never_finished"], {"turns": 1, "by_chair": {"qca": 1}})
        self.assertEqual((self.log.head(), arcid.PATH.read_bytes()), (head, stored))            # nothing written, to the log or the arc record

    def test_the_default_cut_is_five_minutes_ago_and_is_echoed(self):
        out = self.call("oc", {"op": "audit"})["structuredContent"]
        age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.strptime(out["cut"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
        self.assertTrue(datetime.timedelta(seconds=hoursbackfill.CUT_S - 5) < age < datetime.timedelta(seconds=hoursbackfill.CUT_S + 30), age)


if __name__ == "__main__":
    unittest.main()
