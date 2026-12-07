"""orch#163: room/archive_cold.py, the offline cold storage of old `ran` rows, against scratch databases. Never state\\room.db.

    python -m unittest room.tests.test_archive_cold
"""
import contextlib
import json
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

from room import archive_cold, db, eviction, projections
from room.archive_cold import ColdError

ARC = "HARNESS_tsar"
NOW = "2026-03-01T00:00:00Z"
KEEP = 40                                   # rows kept hot, so a 200-row log has something to move


class _Ran(projections.Eager):
    """A fold over `ran`: what archive_cold.equivalence must catch if a reader ever grows one."""

    def __init__(self, store):
        self.ids = []

    def prepare(self, e):
        return lambda: self.ids.append(e["id"])


class Cold(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.path = self.dir / "state" / "room.db"
        self.ran = []
        self.build()
        patch = mock.patch("room.steward.is_steward_room", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    def build(self, extra=None):
        """200 rows in January: mail, plumbing the folds read, and a `ran` row every fourth step."""
        clock = ["2026-01-01T00:00:00Z"]
        with mock.patch.object(db, "utc_now", side_effect=lambda: clock[0]):
            log = db.Log(self.path)
            for n in range(200):
                clock[0] = f"2026-01-{1 + n // 20:02d}T00:{n % 60:02d}:00Z"
                chair = ("c1", "c2")[n % 2]
                if n % 4 == 0:
                    ev = log.append(frm="room", to=[chair], kind="system", arc=ARC, body=f"Bash ran after allow {n}",
                                    meta={"event": "ran", "chair": chair, "tool": "Bash", "rung": "L2", "decision": "allow"})
                    self.ran.append(ev["source"]["rowid"])
                elif n % 4 == 1:
                    log.append(frm="room", to=["room"], kind="system", arc=ARC, body="d",
                               meta={"event": "delivered", "chair": chair, "via": "inbox", "reader_generation": 1})
                elif n % 4 == 2:
                    log.append(frm="room", to=["room"], kind="system", arc=ARC, body="w", meta={"event": "woke", "chair": chair})
                else:
                    log.append(frm=chair, to=["c2" if chair == "c1" else "c1"], kind="say", arc=ARC, body=f"mail {n}")
            if extra:
                extra(log)
            log.close()

    def conn(self):
        return contextlib.closing(sqlite3.connect(str(self.path), isolation_level=None))

    def one(self, sql, *args):
        with self.conn() as c:
            return c.execute(sql, args).fetchall()

    def run_cold(self, **kw):
        kw.setdefault("work", self.dir / "work")
        kw.setdefault("cold_dir", self.dir / "cold")
        kw.setdefault("is_up", lambda port: False)
        return archive_cold.run(self.path, now=NOW, keep_rows=KEEP, **kw)

    def moved(self):
        head = self.one("SELECT MAX(rowid) FROM events")[0][0]
        return [r for r in self.ran if r <= head - KEEP]

    def trigger(self):
        return self.one("SELECT sql FROM sqlite_master WHERE name = 'events_no_delete'")


class Plan(Cold):
    def test_the_default_run_reads_and_writes_nothing(self):
        before = archive_cold.sha256(self.path)
        out = self.run_cold()
        self.assertEqual((out["mode"], out["rows"], out["last_rowid"]), ("plan", len(self.moved()), self.moved()[-1]))
        self.assertGreater(out["payload_bytes"], 0)
        self.assertEqual(out["kept"], {"rows": 0, "ids": [], "by": {}})
        self.assertEqual(archive_cold.sha256(self.path), before)
        self.assertFalse((self.dir / "work").exists())

    def test_nothing_newer_than_both_floors_moves(self):
        out = archive_cold.run(self.path, now="2026-01-02T00:00:00Z", keep_rows=KEEP)
        self.assertEqual((out["rows"], out["note"]), (0, "no rows to move"))

    def refer(self):
        """A say that cites one old `ran` row, and an inbound row naming another: -> the two rowids that must stay."""
        cited, named = self.moved()[0], self.moved()[1]
        with self.conn() as c:
            c.execute("INSERT INTO events(ts, frm, to_json, kind, refs_json) VALUES ('2026-01-30T00:00:00Z', 'x', '[]', 'say', ?)",
                      (json.dumps([f"room:{cited}"]),))
            c.execute("INSERT INTO inbound(source, delivery_id, event_id) VALUES ('s', 'd', ?)", (f"room:{named}",))
        return cited, named

    def test_referenced_rows_stay_and_the_rest_move(self):
        cited, named = self.refer()
        out = self.run_cold()
        self.assertEqual(out["mode"], "plan")
        self.assertEqual(out["kept"], {"rows": 2, "ids": sorted((cited, named)),
                                       "by": {"events.refs_json": 1, "inbound.event_id": 1}})
        self.assertEqual(out["rows"], len([r for r in self.ran if r <= out["cutoff_rowid"]]) - 2)

    def test_a_kept_ran_row_keeps_the_ran_rows_it_cites(self):
        """A is cited by ran B, B is cited by a say: B stays, so A stays; neither protects the other by being a candidate."""
        path = self.dir / "fixed" / "room.db"
        with mock.patch.object(db, "utc_now", return_value="2026-01-01T00:00:00Z"):
            log = db.Log(path)
            ran = dict(frm="room", to=["c1"], kind="system", arc=ARC, body="ran")
            a = log.append(**ran, meta={"event": "ran"})["source"]["rowid"]
            b = log.append(**ran, meta={"event": "ran"}, refs=[f"room:{a}"])["source"]["rowid"]
            log.append(frm="c1", to=["c2"], kind="say", arc=ARC, body="cites b", refs=[f"room:{b}"])
            for n in range(10):
                log.append(frm="c1", to=["c2"], kind="say", arc=ARC, body=f"pad {n}")
            log.close()
        with contextlib.closing(sqlite3.connect(str(path))) as c:
            out = archive_cold.plan(c, NOW, keep_rows=5)
        self.assertEqual((out["ids"], out["kept"]["ids"], out["kept"]["by"]), ([], [a, b], {"events.refs_json": 2}))

    def test_one_out_of_order_old_timestamp_cannot_lift_the_age_cut(self):
        with self.conn() as c:
            c.execute("INSERT INTO events(ts, frm, to_json, kind) VALUES ('2026-01-01T00:00:00Z', 'x', '[]', 'say')")
            first_young = c.execute("SELECT MIN(rowid) FROM events WHERE ts >= '2026-01-06T00:00:00Z'").fetchone()[0]
        out = archive_cold.run(self.path, now="2026-01-20T00:00:00Z", keep_rows=KEEP)
        self.assertEqual(out["cutoff_rowid"], first_young - 1)
        self.assertLess(out["last_rowid"], first_young)


class Rehearse(Cold):
    def test_the_rehearsal_proves_equivalence_and_restore_and_leaves_the_db_alone(self):
        before = archive_cold.sha256(self.path)
        out = self.run_cold(rehearse_it=True)
        self.assertEqual((out["mode"], out["equivalent"], out["restored_same_rows"]), ("rehearsal", True, True))
        self.assertEqual(out["cold_events"], self.one("SELECT COUNT(*) FROM events")[0][0])
        self.assertEqual(archive_cold.sha256(self.path), before)

    def test_a_fold_that_reads_ran_is_caught(self):
        with mock.patch.object(eviction, "PLAN", eviction.PLAN + (("ran", "ran", _Ran),)):
            with self.assertRaisesRegex(ColdError, r"differs from the room read whole: \['folds:ran'\]"):
                self.run_cold(rehearse_it=True)


class Execute(Cold):
    def test_it_refuses_while_the_daemon_listens_and_changes_nothing(self):
        before = archive_cold.sha256(self.path)
        with self.assertRaisesRegex(ColdError, "must be stopped"):
            self.run_cold(execute=True, is_up=lambda port: True)
        self.assertEqual(archive_cold.sha256(self.path), before)

    def test_it_moves_the_old_rows_to_a_verified_zip_and_leaves_one_marker(self):
        moved, trigger, table = self.moved(), self.trigger(), archive_cold.rows_hash(self.path)
        total = self.one("SELECT COUNT(*) FROM events")[0][0]
        out = self.run_cold(execute=True)
        self.assertEqual(out["mode"], "executed")
        self.assertEqual(self.one("SELECT COUNT(*) FROM events")[0][0], total - len(moved) + 1)
        self.assertEqual(self.one(f"SELECT COUNT(*) FROM events WHERE {archive_cold.SELECT_RAN}")[0][0], len(self.ran) - len(moved))
        self.assertEqual(self.trigger(), trigger)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"), self.conn() as c:
            c.execute("DELETE FROM events WHERE rowid = 2")
        self.assertEqual(self.one("PRAGMA integrity_check"), [("ok",)])
        (marker,) = [json.loads(m) for (m,) in self.one(f"SELECT meta_json FROM events WHERE {db.EVENT_NAME} = 'archive_cold'")]
        self.assertEqual((marker["kinds"], marker["cutoff_rowid"], marker["cold_events"]), ({"ran": len(moved)}, out["cutoff_rowid"], total))
        zipped = pathlib.Path(out["cold_dir"]) / marker["cold_file"]
        self.assertEqual(archive_cold.sha256(zipped), marker["cold_sha256"])
        log = db.Log(self.path)                        # the room's own open, filing and replaying what is left
        log.close()
        self.restore_and_compare(zipped, moved, table)

    def restore_and_compare(self, zipped, moved, table):
        out = archive_cold.restore_zip(self.path, zipped, self.dir / "work2", is_up=lambda port: False)
        self.assertEqual(out["restored"], len(moved))
        marker = self.one(f"SELECT rowid FROM events WHERE {db.EVENT_NAME} = 'archive_cold'")[0][0]
        self.assertEqual(archive_cold.rows_hash(self.path, skip=(marker,)), table)
        again = archive_cold.restore_zip(self.path, zipped, self.dir / "work3", is_up=lambda port: False)
        self.assertEqual(again["restored"], 0)

    def prune_after(self, change, pattern):
        """Plan, let `change` happen to the db (the copy and rehearsal take time), then prune: it must refuse, delete nothing and
        leave the trigger as it was."""
        with self.conn() as c:
            found = archive_cold.plan(c, NOW, keep_rows=KEEP)
        trigger = self.trigger()
        change(found)
        total = self.one("SELECT COUNT(*) FROM events")[0][0]
        with self.conn() as c, self.assertRaisesRegex(ColdError, pattern):
            archive_cold.prune(c, found, ("t", None, "room", "[]", "system", "", "b", "[]", "{}"))
        self.assertEqual(self.one("SELECT COUNT(*) FROM events")[0][0], total)
        self.assertEqual(self.trigger(), trigger)

    def test_prune_refuses_when_the_log_grew_after_the_plan(self):
        self.prune_after(lambda found: self.one("INSERT INTO events(ts, frm, to_json, kind) VALUES ('x', 'x', '[]', 'say')"),
                         "changed since the plan")

    def test_prune_refuses_when_a_row_gets_pointed_at_after_the_plan(self):
        self.prune_after(lambda found: self.one("INSERT INTO inbound(source, delivery_id, event_id) VALUES ('s', 'd', ?)",
                                                f"room:{found['ids'][0]}"), "changed since the plan")

    def partial_when_vacuum_raises(self, exc, pattern):
        class NoVacuum:
            def __init__(self, conn):
                self._c = conn

            def __getattr__(self, name):
                return getattr(self._c, name)

            def execute(self, sql, *args):
                if sql == "VACUUM":
                    raise exc
                return self._c.execute(sql, *args)

        moved, total = self.moved(), self.one("SELECT COUNT(*) FROM events")[0][0]
        real = archive_cold._rw
        with mock.patch.object(archive_cold, "_rw", side_effect=lambda p: NoVacuum(real(p))):
            with self.assertRaises(archive_cold.Partial) as e:
                self.run_cold(execute=True)
        self.assertRegex(str(e.exception), rf"{len(moved)} `ran` rows were DELETED .* then VACUUM failed: {pattern}")
        self.assertEqual(self.one("SELECT COUNT(*) FROM events")[0][0], total - len(moved) + 1)
        (zipped,) = (self.dir / "cold").glob("room_cold_*.zip")
        self.assertIn(zipped.name, str(e.exception))
        out = archive_cold.restore_zip(self.path, zipped, self.dir / "work2", is_up=lambda port: False)
        self.assertEqual(out["restored"], len(moved))

    def test_a_failure_after_the_commit_is_reported_as_partial_not_refused(self):
        self.partial_when_vacuum_raises(sqlite3.OperationalError("database or disk is full"), r"OperationalError: .*disk is full")

    def test_ctrl_c_after_the_commit_is_partial_too(self):
        self.partial_when_vacuum_raises(KeyboardInterrupt(), "KeyboardInterrupt")

    def test_a_daemon_that_comes_up_during_the_run_stops_it_before_the_delete(self):
        probes = iter([False, True])
        before = archive_cold.rows_hash(self.path)
        with self.assertRaisesRegex(ColdError, r"\(came up during the run\): nothing was deleted"):
            self.run_cold(execute=True, is_up=lambda port: next(probes))
        self.assertEqual(archive_cold.rows_hash(self.path), before)

    def test_referenced_rows_survive_an_execute_and_the_marker_counts_them(self):
        cited = self.moved()[0]
        with self.conn() as c:
            c.execute("INSERT INTO events(ts, frm, to_json, kind, refs_json) VALUES ('2026-01-30T00:00:00Z', 'x', '[]', 'say', ?)",
                      (json.dumps([f"room:{cited}"]),))
        out = self.run_cold(execute=True)
        self.assertEqual(self.one("SELECT COUNT(*) FROM events WHERE rowid = ?", cited)[0][0], 1)
        (meta,) = [json.loads(m) for (m,) in self.one(f"SELECT meta_json FROM events WHERE {db.EVENT_NAME} = 'archive_cold'")]
        self.assertEqual((meta["kept_referenced"], meta["kinds"]["ran"]), (1, out["pruned"]["deleted"]))

    def fake_free(self, big_calls):
        """shutil.disk_usage that has room for `big_calls` checks and then none."""
        calls = []

        def usage(path):
            calls.append(path)
            return mock.Mock(free=1 << 60 if len(calls) <= big_calls else 10)
        return mock.patch.object(archive_cold.shutil, "disk_usage", side_effect=usage)

    def test_no_room_up_front_refuses_before_any_copy(self):
        with self.fake_free(0), self.assertRaisesRegex(ColdError, "conservative estimate"):
            self.run_cold(rehearse_it=True)
        self.assertEqual(list((self.dir / "work").glob("*.db")), [])

    def test_no_room_before_a_large_copy_refuses_and_leaves_the_db_alone(self):
        before = archive_cold.rows_hash(self.path)
        with self.fake_free(3), self.assertRaisesRegex(ColdError, "the equivalence copy"):       # up front, cold, zip, then no
            self.run_cold(execute=True)
        self.assertEqual(archive_cold.rows_hash(self.path), before)

    def test_room_for_one_copy_is_not_room_for_the_zip_and_its_check_copy(self):
        weight, calls = archive_cold._weight(self.path), []

        def usage(path):
            calls.append(path)                                       # up front, cold copy, then the zip check
            return mock.Mock(free=1 << 60 if len(calls) <= 2 else weight + weight // 2)
        with mock.patch.object(archive_cold.shutil, "disk_usage", side_effect=usage), \
                self.assertRaisesRegex(ColdError, "the zip and its unzipped check copy"):
            self.run_cold(execute=True)

    def test_no_room_for_vacuum_after_the_commit_is_partial(self):
        with self.fake_free(5), self.assertRaises(archive_cold.Partial) as e:                    # ... rehearsal copy, then VACUUM
            self.run_cold(execute=True)
        self.assertRegex(str(e.exception), "then free-space check before VACUUM failed")

    def test_restore_refuses_a_zip_no_marker_names(self):
        self.run_cold(execute=True)
        (zipped,) = (self.dir / "cold").glob("room_cold_*.zip")
        other = self.dir / "other.zip"
        other.write_bytes(zipped.read_bytes() + b"x")
        total = self.one("SELECT COUNT(*) FROM events")[0][0]
        with self.assertRaisesRegex(ColdError, "not the cold copy of any archive_cold marker"):
            archive_cold.restore_zip(self.path, other, self.dir / "work2", is_up=lambda port: False)
        self.assertEqual(self.one("SELECT COUNT(*) FROM events")[0][0], total)


if __name__ == "__main__":
    unittest.main()
