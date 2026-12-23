"""The durable log, against a temporary database. Never state\\room.db."""
import json
import pathlib
import sqlite3
import sys
import tempfile
import threading
import unittest
import unittest.mock

from room import conversation, db
from room.store import Store, matches
from room.tests import selector_fixture


class LogCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "state" / "room.db"
        self.log = db.Log(self.path)

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()


class AppendSince(LogCase):
    def test_round_trip_in_the_stream_shape(self):
        ev = self.log.append(frm="c1", to="oc", kind="say", body="# hello\nrest", arc="HARNESS_tsar")
        self.assertEqual(ev["id"], "room:1")
        self.assertEqual(ev["to"], ["oc"])
        self.assertEqual(ev["subject"], "hello")
        self.assertEqual(ev["source"], {"type": "room", "rowid": 1})
        for key in ("seq", ):
            self.assertNotIn(key, ev)          # seq is the store's change cursor, not the log's
        self.assertEqual(self.log.since(0), [ev])
        self.assertEqual(self.log.since(1), [])

    def test_refuses_malformed_events_by_name(self):
        for kw, word in (({"kind": "priority"}, "kind"), ({"frm": ""}, "from"), ({"to": []}, "to")):
            args = {"frm": "c1", "to": ["oc"], "kind": "say"}
            args.update(kw)
            with self.assertRaises(db.LogError) as e:
                self.log.append(**args)
            self.assertIn(word, str(e.exception))
        self.assertEqual(self.log.since(0), [])     # nothing written by a refusal

    def test_survives_reopen(self):
        self.log.append(frm="room", to=["room"], kind="system", body="boot a")
        self.log.close()
        self.log = db.Log(self.path)
        self.assertEqual([e["body"] for e in self.log.since(0)], ["boot a"])

    def test_a_database_that_will_not_open_in_wal_is_refused_by_name_and_releases_its_file(self):
        """orch#177 F1: the cold-read connection needs WAL, so a journal mode other than wal refuses the open instead of falling back."""
        real = sqlite3.connect

        class NoWal:
            def __init__(self, conn):
                self._conn = conn

            def execute(self, sql, *args):
                return self._conn.execute("SELECT 'delete'") if sql == "PRAGMA journal_mode=WAL" else self._conn.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self._conn, name)

        other = self.path.with_name("other.db")
        with unittest.mock.patch.object(db.sqlite3, "connect", lambda *a, **k: NoWal(real(*a, **k))):
            with self.assertRaisesRegex(db.LogError, "journal mode 'delete', not wal"):
                db.Log(other)
        other.unlink()                      # a leaked handle would refuse this on Windows


class AppendOnly(LogCase):
    def test_update_and_delete_are_refused_by_the_database_itself(self):
        self.log.append(frm="c1", to=["oc"], kind="say", body="x")
        raw = sqlite3.connect(str(self.path))
        try:
            with self.assertRaises(sqlite3.DatabaseError) as e:
                raw.execute("UPDATE events SET body='rewritten'")
            self.assertIn("append-only", str(e.exception))
            with self.assertRaises(sqlite3.DatabaseError):
                raw.execute("DELETE FROM events")
        finally:
            raw.close()
        self.assertEqual(self.log.since(0)[0]["body"], "x")

    def test_no_update_or_delete_in_the_module(self):
        public = {n for n in dir(db.Log) if not n.startswith("_")}
        readers = {"boot_rowids", "lifecycle_between", "receipt_keys", "conversation_has", "conversation_page",
                   "jake_asks", "jake_asks_all", "answers_of", "desk_counts", "by_kind", "max_ts_by_author", "spawn_events", "huddle_page",
                   "switchboard_huddle_replies", "mirror_files", "mail_to", "mail_from", "approval_read", "phase_read", "checkpoints", "checkpoint_meta", "turn_events"}                 # SELECT-only readers
        self.assertEqual(public, {"append", "transact", "get", "since", "since_batches", "hour_events", "head", "span", "close", "get_many"}
                         | readers)


class CheckpointMetadata(LogCase):
    def test_returns_the_newest_fold_metadata_without_selecting_state_blobs(self):
        rows = [("fold-a", 2, "2026-12-15T12:00:00Z"), ("fold-a", 7, "2026-12-15T13:00:00Z"),
                ("fold-b", 4, "2026-12-15T12:30:00Z")]
        def seed(tx):
            for name, through, made in rows:
                tx.run("INSERT INTO fold_checkpoints VALUES (?,?,?,?,?,?)",
                       (name, through, 1, "opaque fixture state", "fixture", made))
        self.log.transact(seed)
        queries = []
        self.log._conn.set_trace_callback(queries.append)
        try:
            self.assertEqual(self.log.checkpoint_meta(),
                             {"fold-a": (7, rows[1][2]), "fold-b": (4, rows[2][2])})
        finally:
            self.log._conn.set_trace_callback(None)
        self.assertTrue(queries)
        self.assertTrue(all("state_json" not in sql.lower() for sql in queries))


class Concurrency(LogCase):
    def test_writer_and_reader_together(self):
        errors = []

        def write():
            try:
                for i in range(200):
                    self.log.append(frm="c1", to=["oc"], kind="say", body=str(i))
            except Exception as exc:          # a failure in the thread must fail the test
                errors.append(exc)

        t = threading.Thread(target=write)
        t.start()
        while t.is_alive():
            ids = [e["source"]["rowid"] for e in self.log.since(0)]
            self.assertEqual(ids, sorted(ids))
        t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.log.since(0)), 200)


    def test_a_cold_read_answers_while_the_log_lock_is_held_and_cannot_write(self):
        """orch#177: get_many reads on its own connection and lock, so a held `Log._lock` (a writer, or any main-connection reader)
        does not delay it, and a row committed after the connection opened is seen."""
        first = self.log.append(frm="c1", to=["oc"], kind="say", body="one")
        later = self.log.append(frm="c1", to=["oc"], kind="say", body="two")
        rowid = later["source"]["rowid"]
        held, release, answers = threading.Event(), threading.Event(), []

        def hold():
            with self.log._lock:
                held.set()
                release.wait(10)

        holder = threading.Thread(target=hold)
        holder.start()
        self.assertTrue(held.wait(5))
        reader = threading.Thread(target=lambda: answers.append(self.log.get_many([first["source"]["rowid"], rowid])))
        reader.start()
        reader.join(5)
        release.set()
        holder.join()
        self.assertFalse(reader.is_alive(), "get_many waited on Log._lock")
        self.assertEqual([e["body"] for e in answers[0].values()], ["one", "two"])
        with self.assertRaises(sqlite3.OperationalError):
            self.log._read_conn.execute("INSERT INTO events(ts) VALUES ('x')")


    def test_a_write_completes_while_a_cold_read_is_paused_inside_its_select(self):
        """orch#177: the brief's phases section commits through log.transact; a slow cold chunk must not hold it. The read is a real
        get_many, paused by SQLite's progress callback while its SELECT is running."""
        row = self.log.append(frm="c1", to=["oc"], kind="say", body="cold")["source"]["rowid"]
        paused, release, done, got = threading.Event(), threading.Event(), [], []

        def pause():
            paused.set()
            release.wait(10)
            return 0

        self.log._read_conn.set_progress_handler(pause, 1)
        reader = threading.Thread(target=lambda: got.append(self.log.get_many([row])))
        reader.start()
        self.assertTrue(paused.wait(5), "the cold SELECT never started")
        writer = threading.Thread(target=lambda: done.append(self.log.append(frm="c1", to=["oc"], kind="say", body="w")))
        writer.start()
        writer.join(5)
        finished = not writer.is_alive()
        release.set()
        reader.join()
        writer.join()
        self.assertTrue(finished, "a write waited on a cold read in flight")
        self.assertEqual((done[0]["body"], [e["body"] for e in got[0].values()]), ("w", ["cold"]))

    def test_span_answers_while_a_write_is_open_and_never_sees_its_uncommitted_row(self):
        """The away scan (unindexed json_extract, seconds on a big log) runs on the cold-read connection, so a write holding
        `Log._lock` neither waits on it nor is waited on, and a row not yet committed is not in its count."""
        for body in ("one", "two"):
            self.log.append(frm="c1", to=["oc"], kind="say", body=body, arc="A", meta={"event": "board"})
        board = "json_extract(meta_json, '$.event') = 'board'"
        open_, release, answers = threading.Event(), threading.Event(), []

        def write():
            def work(tx):
                tx.event(frm="c1", to=["oc"], kind="say", body="three", arc="A", meta={"event": "board"})
                open_.set()
                release.wait(10)
            self.log.transact(work)

        holder = threading.Thread(target=write)
        holder.start()
        self.assertTrue(open_.wait(5))
        reader = threading.Thread(target=lambda: answers.append(self.log.span(board, "A", 0, 99, 20)))
        reader.start()
        reader.join(5)
        answered = not reader.is_alive()
        release.set()
        holder.join()
        reader.join()
        self.assertTrue(answered, "span waited on an open write")
        count, events = answers[0]
        self.assertEqual((count, [e["body"] for e in events]), (2, ["two", "one"]))
        self.assertEqual(self.log.span(board, "A", 0, 99, 20)[0], 3)         # once committed, the next scan counts it
        self.assertEqual(self.log.span(board, "A", 1, 2, 20)[0], 1)          # lo < rowid <= hi, unchanged
        self.assertEqual(self.log.span(board, "B", 0, 99, 20), (0, []))      # arc, unchanged

    def test_span_timing_fills_a_given_dict_attributes_wait_and_query_and_changes_nothing_without_one(self):
        """P54-13b: wait_ms is the wait for the cold-read lock, query_ms the two statements; a call with no dict is unchanged."""
        self.log.append(frm="c1", to=["oc"], kind="say", body="x", arc="A", meta={"event": "board"})
        timing = {}
        plain = self.log.span("1 = 1", "A", 0, 99, 20)
        self.assertEqual(self.log.span("1 = 1", "A", 0, 99, 20, timing), plain)
        self.assertEqual(set(timing), {"wait_ms", "query_ms"})
        self.assertTrue(all(type(v) is int and v >= 0 for v in timing.values()), timing)
        # The attribution, on scripted clock readings (no sleep, no thread): asked at 1.00, lock got at 1.25, statements done at 1.30.
        clock = unittest.mock.Mock(perf_counter=unittest.mock.Mock(side_effect=[1.0, 1.25, 1.30]))
        scripted = {}
        with unittest.mock.patch.object(db, "time", clock):
            self.log.span("1 = 1", "A", 0, 99, 20, scripted)
        self.assertEqual(scripted, {"wait_ms": 250, "query_ms": 50})

    def test_a_write_completes_while_span_is_paused_inside_its_select(self):
        """Writer progress is not tied to the scan finishing: a real span, paused by SQLite's progress callback, holds only
        the cold-read lock."""
        self.log.append(frm="c1", to=["oc"], kind="say", body="x", arc="A", meta={"event": "board"})
        paused, release, got, done = threading.Event(), threading.Event(), [], []

        def pause():
            paused.set()
            release.wait(10)
            return 0

        self.log._read_conn.set_progress_handler(pause, 1)
        reader = threading.Thread(target=lambda: got.append(self.log.span("1 = 1", "A", 0, 99, 20)))
        reader.start()
        self.assertTrue(paused.wait(5), "the span SELECT never started")
        writer = threading.Thread(target=lambda: done.append(self.log.append(frm="c1", to=["oc"], kind="say", body="w", arc="A")))
        writer.start()
        writer.join(5)
        finished = not writer.is_alive()
        release.set()
        reader.join()
        writer.join()
        self.assertTrue(finished, "a write waited on a span scan in flight")
        self.assertEqual(done[0]["body"], "w")
        self.assertIn(got[0][0], (1, 2))                                   # the snapshot opens at the first step, before or after "w"

    def test_the_bounded_readers_answer_while_a_write_is_open_and_never_see_its_uncommitted_row(self):
        """_events (by_kind, spawn_events, huddle_page...) reads on the cold connection: a write holding `Log._lock` neither waits on it
        nor is waited on, and a row not yet committed is not in its answer, but the next read sees it."""
        for body in ("one", "two"):
            self.log.append(frm="c1", to=["oc"], kind="say", body=body, arc="A", meta={"event": "spawn", "chair": "c1"})
        open_, release, answers = threading.Event(), threading.Event(), []

        def write():
            def work(tx):
                tx.event(frm="c1", to=["oc"], kind="say", body="three", arc="A", meta={"event": "spawn", "chair": "c1"})
                open_.set()
                release.wait(10)
            self.log.transact(work)

        holder = threading.Thread(target=write)
        holder.start()
        self.assertTrue(open_.wait(5))
        reader = threading.Thread(target=lambda: answers.append(
            ([e["body"] for e in self.log.spawn_events("c1")], [e["body"] for e in self.log.by_kind("spawn", arc="A")])))
        reader.start()
        reader.join(5)
        answered = not reader.is_alive()
        release.set()
        holder.join()
        reader.join()
        self.assertTrue(answered, "a bounded reader waited on an open write")
        self.assertEqual(answers[0], (["one", "two"], ["one", "two"]))
        self.assertEqual([e["body"] for e in self.log.spawn_events("c1")], ["one", "two", "three"])   # committed: the next read sees it

    def test_a_write_completes_while_a_bounded_reader_is_paused_inside_its_select(self):
        """Writer progress is not tied to a bounded reader finishing: a real _events SELECT, paused by SQLite's progress callback,
        holds only the cold-read lock."""
        self.log.append(frm="c1", to=["oc"], kind="say", body="x", arc="A", meta={"event": "spawn", "chair": "c1"})
        paused, release, got, done = threading.Event(), threading.Event(), [], []

        def pause():
            paused.set()
            release.wait(10)
            return 0

        self.log._read_conn.set_progress_handler(pause, 1)
        reader = threading.Thread(target=lambda: got.append(self.log.spawn_events("c1")))
        reader.start()
        self.assertTrue(paused.wait(5), "the _events SELECT never started")
        writer = threading.Thread(target=lambda: done.append(self.log.append(frm="c1", to=["oc"], kind="say", body="w", arc="A")))
        writer.start()
        writer.join(5)
        finished = not writer.is_alive()
        release.set()
        reader.join()
        writer.join()
        self.assertTrue(finished, "a write waited on an _events SELECT in flight")
        self.assertEqual(done[0]["body"], "w")
        self.assertEqual([e["body"] for e in got[0]], ["x"])


class ColdTextPrefilter(LogCase):
    """orch#177: a cold read with `q` leaves out the rows that cannot match, and never one that store.matches() would take."""

    def setUp(self):
        super().setUp()
        rows = [("one", "plain body", ["oc"]), ("two", "zebrafish77 here", ["oc"]), ("three", "Kzebra9 kelvin", ["oc"]),
                ("four", "xİ dotted", ["oc"]), ("abc", "def", ["oc"]), ("five", "quiet", ["café"]),
                ("six", "ZEBRAFISH77 shouting", ["oc"]), ("seven", "to a recipient", ["zebrafish77"])]
        self.ids = [self.log.append(frm="c1", to=to, kind="say", subject=subject, body=body)["source"]["rowid"]
                    for subject, body, to in rows]

    def kept(self, q):
        """(the rowids the SQL leaves in, the ones among them that matches() takes)"""
        got = self.log.get_many(self.ids, q=q)
        return set(got), {rowid for rowid, ev in got.items() if matches(ev, q=q)}

    def test_what_comes_back_still_holds_every_match(self):
        for q in ("zebrafish77", "kzebra9", "xi", "I", "plain", "nothingmatchesthis", "abcdef", "abc\ndef", "abc def", "café", ""):
            with self.subTest(q=q):
                every = {rowid for rowid, ev in self.log.get_many(self.ids).items() if matches(ev, q=q)}
                self.assertEqual(self.kept(q)[1], every)

    def test_a_row_that_cannot_match_is_left_out_and_a_possible_one_is_kept(self):
        kept, taken = self.kept("zebrafish77")
        self.assertEqual(taken, {self.ids[1], self.ids[6], self.ids[7]})          # body, upper-case body, recipient
        self.assertNotIn(self.ids[0], kept)                                       # plain ASCII, no q: excluded
        self.assertIn(self.ids[2], kept)                                          # holds a fold character: kept, matches() decides
        self.assertIn(self.ids[3], kept)
        self.assertIn(self.ids[5], kept)                                          # a JSON-escaped recipient: kept

    def test_q_across_a_field_boundary_matches_nothing_and_a_separator_q_is_not_filtered(self):
        self.assertEqual(self.kept("abcdef")[1], set())                           # subject "abc" + body "def" are two fields
        self.assertEqual(db._q_prefilter("abc\ndef"), ("", []))
        self.assertEqual(len(self.log.get_many(self.ids, q="abc\ndef")), len(self.ids))   # the old path returns every row

    def test_only_an_ascii_alphanumeric_q_is_filtered(self):
        for q in (None, "", "two words", "line\nbreak", "café", "a-b", "K"):
            with self.subTest(q=q):
                self.assertEqual(db._q_prefilter(q), ("", []))
        sql, args = db._q_prefilter("Zebra9")
        self.assertEqual(args, ["zebra9"] * 4)
        self.assertNotIn(" | ", sql)

    def test_folds_are_the_code_points_whose_lower_holds_ascii_and_sqlite_folds_only_ascii(self):
        scanned = [chr(c) for c in range(128, sys.maxunicode + 1) if any(ord(x) < 128 for x in chr(c).lower())]
        self.assertEqual(sorted(scanned), sorted(db.FOLDS))
        self.assertEqual(self.log._read_conn.execute("SELECT lower('ABC'), lower(char(8490)), lower(char(304))").fetchone(),
                         ("abc", "K", "İ"))


class StreamIntegration(LogCase):
    def test_record_publishes_into_the_one_cursor(self):
        store = Store()
        before = store.seq
        ev = db.record(self.log, store, frm="c1", to=["room"], kind="say", body="hi")
        got = store.events_since(before)
        self.assertEqual([e["id"] for e in got], [ev["id"]])

    def test_replay_restores_the_stream_after_a_restart(self):
        db.record(self.log, Store(), frm="c1", to=["oc"], kind="ask", body="- D1: allow?")
        fresh = Store()
        self.assertEqual(db.replay(self.log, fresh), 1)
        self.assertEqual(fresh.events_since(0)[0]["kind"], "ask")


class ReplayBatches(LogCase):
    """orch#99 I1: boot replay reads the log a bounded batch at a time, in rowid order, holding no lock across a yield."""

    def fill(self, n):
        for i in range(n):
            self.log.append(frm="c1", to=["oc"], kind="say", body=f"e{i}")

    def test_batches_are_bounded_and_together_are_exactly_since(self):
        self.fill(7)
        batches = list(self.log.since_batches(0, size=3))
        self.assertEqual([len(b) for b in batches], [3, 3, 1])
        self.assertEqual([e for b in batches for e in b], self.log.since(0))
        self.assertEqual([e["id"] for b in self.log.since_batches(5, size=3) for e in b], ["room:6", "room:7"])
        self.assertEqual(list(self.log.since_batches(7, size=3)), [])

    def test_no_lock_is_held_while_a_batch_is_with_the_caller_and_a_row_appended_then_still_arrives(self):
        self.fill(4)
        seen = []
        for batch in self.log.since_batches(0, size=2):
            free = self.log._lock.acquire(blocking=False)
            if free:
                self.log._lock.release()
            seen.append((free, [e["id"] for e in batch]))
            if len(seen) == 1:
                self.log.append(frm="c1", to=["oc"], kind="say", body="late")     # a writer during replay is not blocked
        self.assertTrue(all(free for free, _ in seen))
        self.assertEqual([i for _, ids in seen for i in ids], [f"room:{n}" for n in range(1, 6)])

    def test_a_batch_size_below_one_is_refused_by_name(self):
        for size in (0, -1):
            with self.subTest(size), self.assertRaises(ValueError) as e:
                list(self.log.since_batches(0, size=size))
            self.assertIn("batch size", str(e.exception))

    def test_replay_counts_every_row_publishes_in_rowid_order_and_clears_pending_after(self):
        self.fill(5)
        self.log.pending.add(3)                                  # a row committed and not yet published before the boot
        fresh, sizes, read = Store(), [], self.log.since_batches

        def recorded(rowid, size):
            for batch in read(rowid, size):
                sizes.append(len(batch))
                yield batch
        with unittest.mock.patch.object(db, "REPLAY_BATCH", 2), unittest.mock.patch.object(self.log, "since_batches", recorded):
            self.assertEqual(db.replay(self.log, fresh), 5)
        self.assertEqual(sizes, [2, 2, 1])
        self.assertEqual([e["id"] for e in fresh.events_since(0)], [f"room:{n}" for n in range(1, 6)])
        self.assertEqual([e["seq"] for e in fresh.events_since(0)], [1, 2, 3, 4, 5])
        self.assertEqual(self.log.pending, set())


class TakeInbound(LogCase):
    def take(self, store, source="telegram:1_2", delivery_id="5", **fields):
        return db.take_inbound(self.log, store, source, delivery_id, **{
            "frm": "jake", "to": ["oc"], "kind": "say", "body": "hi", **fields})

    def test_a_key_is_recorded_once_and_a_repeat_records_nothing(self):
        store = Store()
        first = self.take(store)
        self.assertEqual([e["id"] for e in store.events_since(0)], [first["id"]])      # published into the stream
        self.assertIsNone(self.take(store))
        self.assertEqual(len(self.log.since(0)), 1)

    def test_the_key_is_the_pair_so_another_source_or_id_is_another_letter(self):
        store = Store()
        for source, delivery_id in (("telegram:1_2", "5"), ("telegram:1_2", "6"), ("room:kestrel", "5")):
            self.assertIsNotNone(self.take(store, source, delivery_id))
        self.assertEqual(len(self.log.since(0)), 3)

    def test_the_event_and_its_key_commit_together_or_not_at_all(self):
        store = Store()
        with self.assertRaises(sqlite3.Error):
            with unittest.mock.patch.object(db.Tx, "run", side_effect=sqlite3.OperationalError("disk")):
                self.take(store)
        self.assertEqual(self.log.since(0), [])                                    # the event rolled back with the key
        self.assertIsNotNone(self.take(store))                                     # so the same letter still lands

    def test_the_table_is_not_a_numbered_migration_so_an_older_build_still_opens_the_log(self):
        versions = self.log._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        self.assertEqual(versions, db.SCHEMA_VERSION)
        names = {r[0] for r in self.log._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("inbound", names)


ARC = "HARNESS_tsar"


def conv_rows(path):
    raw = sqlite3.connect(str(path))
    try:
        return raw.execute("SELECT arc, chair, event_rowid FROM conv_index ORDER BY event_rowid, chair").fetchall()
    finally:
        raw.close()


class ConversationIndex(LogCase):
    """Every writer goes through Log._insert, so every owner-chair event is indexed with its event, atomically."""

    def test_each_writer_kind_is_indexed_by_the_selector(self):
        self.log.append(frm="jake", to=["oc"], kind="say", arc=ARC, body="from the owner")          # 1
        self.log.append(frm="oc", to=["jake"], kind="ask", arc=ARC, body="- D1: ok?")          # 2
        self.log.append(frm="oc", to=["eng_cc1"], kind="say", arc=ARC, body="not the owner")        # 3
        self.log.append(frm="jake", to=["oc"], kind="say", arc=ARC, body="huddle", meta={"huddle": True})   # 4
        self.log.append(frm="room", to=["oc"], kind="system", arc=ARC, body="line")            # 5
        self.log.append(frm="eng_cc1", to=["jake"], kind="answer", arc=ARC, body="a")          # 6
        self.assertEqual(conv_rows(self.path), [(ARC, "oc", 1), (ARC, "oc", 2), (ARC, "eng_cc1", 6)])

    def test_an_index_failure_rolls_the_event_back(self):
        real = db.conversation.chairs_of
        db.conversation.chairs_of = lambda ev: (_ for _ in ()).throw(RuntimeError("index down"))
        try:
            with self.assertRaises(RuntimeError):
                self.log.append(frm="jake", to=["oc"], kind="say", arc=ARC, body="x")
        finally:
            db.conversation.chairs_of = real
        self.assertEqual(self.log.since(0), [])
        self.assertEqual(conv_rows(self.path), [])
        self.assertEqual(self.log.append(frm="jake", to=["oc"], kind="say", arc=ARC)["id"], "room:1")   # the lock was released

    def test_the_index_agrees_with_the_selector_over_a_mixed_history(self):
        shapes = [("jake", ["oc"]), ("oc", ["jake"]), ("jake", ["eng_cc1", "oc"]), ("oc", ["eng_cc1"]), ("jake", ["jake"])]
        for i in range(60):
            frm, to = shapes[i % len(shapes)]
            self.log.append(frm=frm, to=to, kind="say", arc=ARC if i % 7 else "OTHER", body=str(i))
        want = sorted((e["arc"], c, e["source"]["rowid"]) for e in self.log.since(0)
                      for c in db.conversation.chairs_of(e))
        self.assertEqual(sorted(conv_rows(self.path)), want)


class FixtureParity(unittest.TestCase):
    """cc11#12: the shared selector fixture, through BOTH conv_index writers (the live _insert and the version-1 backfill)
    into the durable page order: the last n of the index are the fixture's `expected`, in rowid order, and noise never lands."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)

    def test_the_writers_agree_and_the_pages_read_the_fixture_s_expected_ids_in_rowid_order(self):
        for n, case in enumerate(selector_fixture.cases()):
            evs = selector_fixture.room_events(case)
            ids = [e["id"] for e in evs]
            live = db.Log(self.dir / f"live{n}.db")
            for e in evs:                           # appended in rowid order: the live writer, rowids 1..k
                live.append(frm=e["from"], to=e["to"], kind=e["kind"], body=e.get("body", ""),
                            subject=e.get("subject", ""), arc=e["arc"], meta=e.get("meta"))
            live.close()
            live_rows = [(arc, chair, int(ids[rowid - 1][5:])) for arc, chair, rowid in conv_rows(self.dir / f"live{n}.db")]
            log = selector_fixture.log_of(evs, self.dir / f"back{n}.db")     # the backfill, at the fixture's own rowids
            self.addCleanup(log.close)
            with self.subTest(case=case["name"]):
                self.assertEqual(sorted(live_rows), sorted(conv_rows(self.dir / f"back{n}.db")),
                                 "the two writers file the same rows")
                got, _, more = conversation.page(log, case["arc"], case["chair"], case["n"])
                every = conversation.page(log, case["arc"], case["chair"], 10 ** 6)[0]
                self.assertEqual([e["id"] for e in got], case["expected"])
                self.assertEqual(more, len(every) > case["n"], "more is whether the index holds an older one")
                self.assertEqual([e["id"] for e in conversation.last_from(log, case["chair"], case["arc"], case["n"])],
                                 case["expected"])
                self.assertFalse({e["id"] for e in got} & set(case["excluded"]), "noise never lands in the index")


class Migration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "state" / "room.db"

    def tearDown(self):
        self._tmp.cleanup()

    def old_db(self, rows):
        """A version-0 database: the events table and triggers only, as the daemon had before step 2."""
        self.path.parent.mkdir(parents=True)
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        for stmt in db.SCHEMA:
            raw.execute(stmt)
        for i in range(rows):
            frm, to = (("jake", ["oc"]), ("oc", ["jake"]), ("oc", ["eng_cc1"]))[i % 3]
            raw.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                        " VALUES ('2026-10-03T00:00:00Z', ?, ?, ?, 'say', '', ?, '[]', '{}')", (ARC, frm, json.dumps(to), str(i)))
        raw.close()

    def versions(self):
        raw = sqlite3.connect(str(self.path))
        try:
            return [r[0] for r in raw.execute("SELECT version FROM schema_migrations")]
        finally:
            raw.close()

    def test_an_old_database_is_migrated_in_place_and_keeps_its_ids(self):
        self.old_db(40)
        log = db.Log(self.path)
        self.assertEqual([e["id"] for e in log.since(0)], [f"room:{i}" for i in range(1, 41)])
        self.assertEqual(self.versions(), [1, 2, 3, 4, 5, 6])
        want = sorted((ARC, c, e["source"]["rowid"]) for e in log.since(0) for c in db.conversation.chairs_of(e))
        self.assertEqual(sorted(conv_rows(self.path)), want)
        self.assertTrue(want)
        log.close()

    def test_the_append_only_triggers_survive_the_migration(self):
        self.old_db(3)
        db.Log(self.path).close()
        raw = sqlite3.connect(str(self.path))
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                raw.execute("UPDATE events SET body = 'x'")
            with self.assertRaises(sqlite3.DatabaseError):
                raw.execute("DELETE FROM events")
        finally:
            raw.close()

    def test_a_restart_midway_through_the_backfill_resumes_without_duplicates(self):
        self.old_db(30)
        old_batch, real = db.BACKFILL_BATCH, db.conversation.chairs_of

        def flaky(ev):
            if ev["source"]["rowid"] > 10:                       # the third batch of 5 (rowids 11-15) hits the failure
                raise RuntimeError("crash mid-backfill")
            return real(ev)

        db.BACKFILL_BATCH, db.conversation.chairs_of = 5, flaky
        try:
            with self.assertRaises(RuntimeError):
                db.Log(self.path)
        finally:
            db.conversation.chairs_of = real
        raw = sqlite3.connect(str(self.path))
        try:
            checkpoint = raw.execute("SELECT last_rowid FROM projection_checkpoints WHERE name='conv_index'").fetchone()[0]
            self.assertEqual(checkpoint, 10)                     # two whole batches committed with their rows, the third rolled back
            done = {r[0] for r in raw.execute("SELECT event_rowid FROM conv_index")}
            self.assertTrue(done and max(done) <= 10)
        finally:
            raw.close()
        try:
            log = db.Log(self.path)
        finally:
            db.BACKFILL_BATCH = old_batch
        self.assertEqual(self.versions(), [1, 2, 3, 4, 5, 6])
        want = sorted((ARC, c, e["source"]["rowid"]) for e in log.since(0) for c in real(e))
        self.assertEqual(sorted(conv_rows(self.path)), want)
        log.close()

    def test_a_database_from_a_newer_schema_is_refused(self):
        db.Log(self.path).close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (?, 'x')", (db.SCHEMA_VERSION + 1,))
        raw.close()
        with self.assertRaises(db.LogError) as e:
            db.Log(self.path)
        self.assertIn("schema version", str(e.exception))

    def test_a_restart_reads_the_same_conversation_after_the_checkpoint_advanced(self):
        log = db.Log(self.path)
        for i in range(6):
            db.record(log, Store(), frm="jake" if i % 2 == 0 else "oc", to=["oc"] if i % 2 == 0 else ["jake"],
                      kind="say", arc=ARC, body=str(i))
        log.close()
        log = db.Log(self.path)                     # the page reads the log, so an empty Store changes nothing
        page = conversation.page(log, ARC, "oc", 50)[0]
        self.assertEqual([e["body"] for e in page], [str(i) for i in range(6)])
        log.close()


def desk_rows(path):
    raw = sqlite3.connect(str(path))
    try:
        return (raw.execute("SELECT ask_rowid, arc FROM jake_asks ORDER BY ask_rowid").fetchall(),
                raw.execute("SELECT ask_rowid, answer_rowid FROM answer_refs ORDER BY ask_rowid, answer_rowid").fetchall(),
                raw.execute("SELECT name, last_rowid FROM projection_checkpoints ORDER BY name").fetchall())
    finally:
        raw.close()


class DeskIndex(LogCase):
    """Version 3: jake_asks and answer_refs, the Desk's two facts, filed by the live writer, the catch-up and at every open."""

    def history(self, log):
        log.append(frm="eng_cc1", to=["jake"], kind="ask", arc=ARC, body="- D1: a\n- D2: b")      # 1 ask to jake
        log.append(frm="eng_cc1", to=["oc"], kind="ask", arc=ARC, body="- D1: not the owner's")        # 2 ask to a chair
        log.append(frm="jake", to=["eng_cc1"], kind="answer", arc=ARC, refs=["room:1"], meta={"tag": "D1"})        # 3
        log.append(frm="oc", to=["eng_cc1"], kind="answer", arc=ARC, refs=["room:2", "room:1", "relay:A/x.md"])    # 4
        log.append(frm="jake", to=["eng_cc1"], kind="say", arc=ARC, refs=["room:1"], body="a say's refs file nothing")  # 5
        log.append(frm="eng_cc2", to=["jake"], kind="ask", arc="OTHER", body="- A1: c")           # 6 another arc

    def test_the_live_writer_files_exactly_the_desk_s_eligible_set(self):
        self.history(self.log)
        asks, refs, _ = desk_rows(self.path)
        self.assertEqual(asks, [(1, ARC), (6, "OTHER")])
        self.assertEqual(refs, [(1, 3), (1, 4), (2, 4)])          # a non-room ref and a say's refs file nothing

    def test_the_catch_up_files_the_same_rows_as_the_live_writer(self):
        self.history(self.log)
        live = desk_rows(self.path)
        raw_path = pathlib.Path(self._tmp.name) / "raw" / "room.db"
        raw_path.parent.mkdir()
        raw = sqlite3.connect(str(raw_path), isolation_level=None)
        for stmt in db.SCHEMA:
            raw.execute(stmt)
        for e in self.log.since(0):                                  # the same history written by something that never indexes
            raw.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                        " VALUES (?,?,?,?,?,?,?,?,?)", (e["ts"], e["arc"], e["from"], json.dumps(e["to"]), e["kind"],
                                                         e["subject"], e["body"], json.dumps(e["refs"]), json.dumps(e["meta"])))
        raw.close()
        db.Log(raw_path).close()
        self.assertEqual(desk_rows(raw_path), live)

    def test_every_open_files_what_another_binary_appended_without_indexing(self):
        self.history(self.log)
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)         # an older binary: events, no projection rows
        raw.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                    " VALUES ('t', ?, 'eng_cc3', '[\"jake\"]', 'ask', '', '- D1: late', '[]', '{}')", (ARC,))              # 7
        raw.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                    " VALUES ('t', ?, 'jake', '[\"eng_cc3\"]', 'say', '', 'late hello', '[]', '{}')", (ARC,))              # 8
        raw.close()
        self.log = db.Log(self.path)
        asks, _, checkpoints = desk_rows(self.path)
        self.assertEqual([a for a, _ in asks], [1, 6, 7])
        self.assertEqual(checkpoints, [("conv_index", 8), ("desk_index", 8), ("phase_ledger", 8), ("phase_state", 8), ("relay_mirrors", 8)])
        self.assertEqual([e["id"] for e in conversation.page(self.log, ARC, "eng_cc3", 10)[0]], ["room:7", "room:8"])

    def test_an_unreadable_room_ref_in_an_old_row_is_skipped_and_the_log_still_opens(self):
        """F3, f-r 216460: "room:²" passes str.isdigit and fails int(); a value over 2^63 fails the bind. Either, caught up from
        a row an older binary appended, used to make every open fail."""
        self.history(self.log)
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                    " VALUES ('t', ?, 'oc', '[\"eng_cc1\"]', 'answer', '', 'odd refs', ?, '{}')",
                    (ARC, json.dumps(["room:²", f"room:{2 ** 63}", "room:1"])))                                  # 7
        raw.close()
        self.log = db.Log(self.path)                                      # must not raise
        self.assertEqual(desk_rows(self.path)[1], [(1, 3), (1, 4), (1, 7), (2, 4)])      # only room:1 filed
        self.assertEqual((self.log.answers_of("room:²"), self.log.answers_of(f"room:{2 ** 63}")), ([], []))
        self.assertEqual([a["id"] for a in self.log.answers_of(f"room:{2 ** 63 - 1}")], [])    # the top rowid binds

    def test_mail_to_with_an_empty_chair_is_not_the_no_author_case(self):
        """F5, f-r 216460: the author filter tests None, not truthiness; "" excludes nobody and binds like any name."""
        self.log.append(frm="eng_cc1", to=["oc"], kind="say", arc=ARC, body="hello")
        self.assertEqual([e["id"] for e in self.log.mail_to(["oc"], "", "1970")], ["room:1"])
        self.assertEqual([e["id"] for e in self.log.mail_to(["oc"], None, "1970")], ["room:1"])
        self.assertEqual(self.log.mail_to(["oc"], "eng_cc1", "1970"), [])

    def test_a_checkpoint_follows_each_append(self):
        self.history(self.log)
        self.assertEqual(desk_rows(self.path)[2], [("conv_index", 6), ("desk_index", 6), ("phase_ledger", 6), ("phase_state", 6), ("relay_mirrors", 6)])

    def test_the_readers_return_the_arc_s_asks_and_each_ask_s_answers_in_order(self):
        self.history(self.log)
        asks, answers = self.log.jake_asks(ARC)
        self.assertEqual([a["id"] for a in asks], ["room:1"])
        self.assertEqual([a["id"] for a in answers["room:1"]], ["room:3", "room:4"])
        self.assertEqual([a["id"] for a in self.log.answers_of("room:2")], ["room:4"])      # any ask, not only the owner's
        self.assertEqual(self.log.answers_of("relay:A/x.md"), [])

    def test_desk_counts_size_the_arc_s_shadow(self):
        self.history(self.log)
        self.assertEqual(self.log.desk_counts(ARC), {"jake_asks": 1, "answer_refs": 2})      # OTHER's ask and a chair's ask excluded
        self.assertEqual(self.log.desk_counts("OTHER"), {"jake_asks": 1, "answer_refs": 0})
        self.assertEqual(self.log.desk_counts("NONE"), {"jake_asks": 0, "answer_refs": 0})


class Indexes(LogCase):
    """Migration 2, its lifecycle readers and the receipts table (step 2b)."""

    def life(self, event, chair=None, **meta):
        return self.log.append(frm="room", to=["room"], kind="system", arc="A",
                               meta=dict({"event": event}, **({"chair": chair} if chair else {}), **meta))

    def plans(self, call):
        """The query plans of the SELECTs `call` really runs on the Log's own connection (sqlite's expanded trace)."""
        seen = []
        self.log._conn.set_trace_callback(seen.append)
        try:
            call()
        finally:
            self.log._conn.set_trace_callback(None)
        selects = [s for s in seen if s.lstrip().upper().startswith("SELECT")]
        self.assertTrue(selects)
        return [" | ".join(r[3] for r in self.log._conn.execute("EXPLAIN QUERY PLAN " + s).fetchall()) for s in selects]

    def test_a_fresh_log_has_the_lifecycle_index_and_versions_one_and_two(self):
        names = {r[0] for r in self.log._conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertIn("events_meta_event", names)
        self.assertNotIn("events_kind", names)
        self.assertEqual([r[0] for r in self.log._conn.execute("SELECT version FROM schema_migrations")], [1, 2, 3, 4, 5, 6])

    def test_a_version_one_database_gets_the_indexes_and_keeps_its_rows(self):
        self.life("boot")
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("DROP INDEX events_meta_event")
        raw.execute("DELETE FROM schema_migrations WHERE version >= 2")
        raw.close()
        self.log = db.Log(self.path)
        self.assertEqual(self.log.boot_rowids(), [1])
        self.assertEqual([r[0] for r in self.log._conn.execute("SELECT version FROM schema_migrations")], [1, 2, 3, 4, 5, 6])

    def test_a_failed_migration_two_leaves_version_one_and_no_index_then_recovers(self):
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("DROP INDEX events_meta_event")
        raw.execute("DELETE FROM schema_migrations WHERE version >= 2")
        raw.close()
        good = db.MIGRATION_2
        db.MIGRATION_2 = (good[0], "CREATE INDEX nope ON no_such_table(x)")
        try:
            with self.assertRaises(sqlite3.OperationalError):
                db.Log(self.path)
        finally:
            db.MIGRATION_2 = good
        raw = sqlite3.connect(str(self.path))
        self.assertEqual([r[0] for r in raw.execute("SELECT version FROM schema_migrations")], [1])
        self.assertNotIn("events_meta_event", {r[0] for r in raw.execute("SELECT name FROM sqlite_master")})
        raw.close()
        self.log = db.Log(self.path)
        self.assertEqual([r[0] for r in self.log._conn.execute("SELECT version FROM schema_migrations")], [1, 2, 3, 4, 5, 6])

    RECEIPT = ("INSERT INTO delivery_receipts(ts, chair, batch_id, stage, evidence, source, transport)"
               " VALUES ('t', 'c1', ?, ?, 'e', ?, 'legacy')")

    def test_one_source_may_write_two_stages_of_a_batch_but_not_the_same_stage_twice(self):
        c = self.log._conn
        c.execute(self.RECEIPT, ("room:9", "accepted", "s1"))
        c.execute(self.RECEIPT, ("room:9", "ambiguous", "s1"))                 # the legacy path accepts this pair
        c.execute(self.RECEIPT, ("room:10", "accepted", "s1"))                 # and one source across batches
        with self.assertRaises(sqlite3.IntegrityError):
            c.execute(self.RECEIPT, ("room:9", "accepted", "s1"))              # the legacy dedupe key, exactly
        with self.assertRaises(sqlite3.DatabaseError):
            c.execute("UPDATE delivery_receipts SET stage = 'x'")              # still append-only after the recreate

    def test_migration_two_recreates_the_empty_receipts_table_and_refuses_a_populated_one(self):
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("DROP TABLE delivery_receipts")
        raw.execute("""CREATE TABLE delivery_receipts(receipt_id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL,
            chair TEXT NOT NULL, arc TEXT, generation INTEGER, session TEXT, batch_id TEXT NOT NULL, stage TEXT NOT NULL,
            evidence TEXT NOT NULL, source TEXT NOT NULL, transport TEXT NOT NULL, epoch INTEGER, body_sha256 TEXT,
            payload_sha256 TEXT, vendor TEXT, thread_id TEXT, turn_id TEXT, item_id TEXT, UNIQUE(transport, source))""")
        raw.execute("DELETE FROM schema_migrations WHERE version >= 2")
        raw.close()
        self.log = db.Log(self.path)                                           # version 1's table, empty: recreated
        self.log._conn.execute(self.RECEIPT, ("room:9", "accepted", "s1"))
        self.log._conn.execute(self.RECEIPT, ("room:9", "ambiguous", "s1"))    # the new key, not the old
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("DELETE FROM schema_migrations WHERE version >= 2")
        raw.close()
        with self.assertRaises(db.LogError) as e:
            db.Log(self.path)
        self.assertIn("refusing to drop", str(e.exception))
        raw = sqlite3.connect(str(self.path))
        self.assertEqual(raw.execute("SELECT COUNT(*) FROM delivery_receipts").fetchone()[0], 2)    # nothing was dropped
        self.assertEqual([r[0] for r in raw.execute("SELECT version FROM schema_migrations")], [1])
        raw.close()

    def test_boot_rowids_are_the_last_n_oldest_first_and_the_query_uses_the_index(self):
        self.assertEqual(self.log.boot_rowids(), [])
        ids = []
        for i in range(4):
            ids.append(self.life("boot").get("source", {})["rowid"])
            self.life("spawn", "c1")
        self.assertEqual(self.log.boot_rowids(2), ids[-2:])
        self.assertEqual(self.log.boot_rowids(9), ids)
        for plan in self.plans(lambda: self.log.boot_rowids(2)):
            self.assertIn("events_meta_event", plan)
            self.assertNotIn("SCAN events", plan.replace("SCAN events USING", ""))

    def test_lifecycle_between_is_in_rowid_order_exclusive_of_both_ends_and_uses_the_index(self):
        lo = self.life("boot")["source"]["rowid"]
        for e, c in (("spawn", "c1"), ("occupant_vacated", "c1"), ("noise", "c1"), ("spawn", "c2"), ("detached", None)):
            self.life(e, c)
        self.log.append(frm="oc", to=["jake"], kind="say", arc="A", body="not a lifecycle event")
        hi = self.life("boot")["source"]["rowid"]
        got = self.log.lifecycle_between(("spawn", "occupant_vacated", "detached"), lo, hi)
        self.assertEqual([(m["event"], m.get("chair")) for _, m in got],
                         [("spawn", "c1"), ("occupant_vacated", "c1"), ("spawn", "c2"), ("detached", None)])
        self.assertEqual([r for r, _ in got], sorted(r for r, _ in got))
        self.assertEqual(self.log.lifecycle_between(("spawn",), hi, hi + 5), [])
        for plan in self.plans(lambda: self.log.lifecycle_between(("spawn", "detached"), lo, hi)):
            self.assertIn("events_meta_event", plan)
            self.assertNotIn("SCAN events", plan.replace("SCAN events USING", ""))

    def test_a_tx_kept_past_its_transact_refuses_to_write(self):
        kept = []
        self.log.transact(lambda tx: kept.append(tx))
        for call in (lambda: kept[0].run("SELECT 1"), lambda: kept[0].query("SELECT 1"),
                     lambda: kept[0].event(frm="oc", to=["jake"], kind="say")):
            with self.assertRaises(db.LogError):
                call()
        self.assertEqual(self.log.head(), 0)

    def test_a_failed_open_on_a_corrupt_file_leaves_it_deletable(self):
        self.log.close()
        self.path.write_bytes(b"this is not a sqlite database" * 200)
        with self.assertRaises(sqlite3.DatabaseError):
            db.Log(self.path)
        self.path.unlink()                                      # Windows refuses while a connection holds the file
        self.log = db.Log(self.path)


class ApprovalIndexes(LogCase):
    """orch#171: the permission list's read of approval_calls stays off the table's large call_json."""

    def plan(self, sql, args=()):
        return " | ".join(r[3] for r in self.log._conn.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall())

    def test_the_permission_list_reads_a_covering_index_and_the_boot_recovery_the_pending_one(self):
        from room import approval_overrule
        listing = self.plan(approval_overrule.LIST_SELECT + " WHERE c.arc=? ORDER BY c.rowid DESC", ("A",))
        self.assertIn("COVERING INDEX approval_calls_arc", listing)
        self.assertNotIn("SCAN c", listing.replace("SCAN c USING", ""))
        recover = self.plan(approval_overrule.SELECT + " WHERE c.state='pending'")
        self.assertIn("approval_calls_pending", recover)

    def test_the_indexes_are_not_a_numbered_migration_and_a_reopen_changes_nothing(self):
        versions = lambda: [r[0] for r in self.log._conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
        self.assertEqual((versions(), db.SCHEMA_VERSION), (list(range(1, db.SCHEMA_VERSION + 1)), 6))
        self.log.close()
        self.log = db.Log(self.path)
        self.assertEqual(versions(), list(range(1, db.SCHEMA_VERSION + 1)))

    def test_a_database_without_them_gets_them_at_open_and_keeps_its_rows(self):
        self.log._conn.execute("INSERT INTO approval_calls(id,room_id,arc,chair,identity_json,call_sha256,call_json,state)"
                               " VALUES ('room:1','t','A','c1','{}','h','{}','pending')")
        for name in ("approval_calls_arc", "approval_calls_pending"):
            self.log._conn.execute(f"DROP INDEX {name}")
        self.log.close()
        self.log = db.Log(self.path)
        names = {r[0] for r in self.log._conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='approval_calls'")}
        self.assertTrue({"approval_calls_arc", "approval_calls_pending"} <= names)
        self.assertEqual(self.log._conn.execute("SELECT COUNT(*) FROM approval_calls").fetchone()[0], 1)


class PushIndexes(LogCase):
    """stall B1: push_client.record's in-transaction lookup of a broker attempt reads an index, not the whole events table."""
    SQL = {"push_attempt": "SELECT rowid FROM events WHERE arc=? AND json_extract(meta_json,'$.push_attempt')=?",
           "push_submission": "SELECT rowid FROM events WHERE arc=? AND json_extract(meta_json,'$.push_submission')=?"}    # push_client.py:205-206

    def plan(self, sql, args):
        return " | ".join(r[3] for r in self.log._conn.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall())

    def test_each_lookup_uses_its_own_index_for_a_present_and_an_absent_id(self):
        for key, sql in self.SQL.items():
            self.log.append(frm="room", to=["room"], kind="system", arc="A", meta={"event": "push_broker", key: "a" * 32})
            for ident in ("a" * 32, "f" * 32):
                plan = self.plan(sql, ("A", ident))
                self.assertIn(f"USING INDEX events_{key}", plan, plan)
                self.assertNotIn("SCAN events", plan.replace("SEARCH events USING", ""))

    def test_the_indexes_are_partial_not_unique_and_not_a_numbered_migration(self):
        rows = dict(self.log._conn.execute("SELECT name, sql FROM sqlite_master WHERE type='index' AND name LIKE 'events_push_%'").fetchall())
        self.assertEqual(sorted(rows), ["events_push_attempt", "events_push_submission"])
        for key, sql in rows.items():
            self.assertNotIn("UNIQUE", sql.upper())
            self.assertIn("IS NOT NULL", sql)
        self.assertEqual(db.SCHEMA_VERSION, 6)

    def test_a_database_without_them_gets_them_at_open_and_keeps_its_rows(self):
        self.log.append(frm="room", to=["room"], kind="system", arc="A", meta={"push_attempt": "b" * 32})
        for name in ("events_push_attempt", "events_push_submission"):
            self.log._conn.execute(f"DROP INDEX {name}")
        self.log.close()
        self.log = db.Log(self.path)
        found = self.log._conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name LIKE 'events_push_%'").fetchone()[0]
        self.assertEqual((found, len(self.log.since(0))), (2, 1))

    def test_an_index_that_cannot_be_built_fails_the_open_loudly(self):
        self.log.close()
        with unittest.mock.patch.object(db, "PUSH_INDEXES", ("CREATE INDEX events_push_bad ON events(no_such_column)",)):
            with self.assertRaises(sqlite3.OperationalError):
                db.Log(self.path)
        self.log = db.Log(self.path)

    def test_the_same_attempt_is_found_by_the_lookup_in_the_next_transaction(self):
        """The dedupe stays the in-transaction check: the first transact finds nothing and writes, the next finds that rowid."""
        sql = self.SQL["push_attempt"]

        def record(tx):
            found = tx.query(sql, ("A", "c" * 32))
            return found or tx.event(frm="room", to=["room"], kind="system", arc="A",
                                     meta={"event": "push_broker", "push_attempt": "c" * 32})["source"]["rowid"]
        first, second = self.log.transact(record), self.log.transact(record)
        self.assertEqual(second, [(first,)])


if __name__ == "__main__":
    unittest.main()
