"""L2b A+B: schema v4 (relay_mirrors, events_ts, events_huddle) and the six bounded Log readers, each against the Store read it
replaces on one fixture history, plus the EXPLAIN of the query each index exists for. A temporary database, never state\\room.db."""
import pathlib
import sqlite3
import tempfile
import unittest

from room import db
from room.store import Store

ARC = "A"


class L2b(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "state" / "room.db"
        self.log = db.Log(self.path)
        self.addCleanup(lambda: self.log.close())
        add = self.log.append
        add(frm="room", to=["room"], kind="system", arc=ARC, meta={"event": "spawn", "chair": "c1", "session_id": "s1"})     # 1
        add(frm="jake", to=["c1"], kind="say", arc=ARC, body="old order")                                                      # 2
        add(frm="room", to=["room"], kind="system", arc=ARC, meta={"event": "spawn", "chair": "c1", "session_id": "s1"})     # 3
        add(frm="room", to=["room"], kind="system", arc=ARC, meta={"event": "spawn", "chair": "c2", "session_id": "s9"})     # 4
        add(frm="oc", to=["c1", "c2"], kind="say", arc=ARC, body="to both",                                                    # 5
            meta={"relay_files": ["sub/from_oc_to_c1_5.md", "from_oc_to_c2_5.md"]})
        add(frm="c1", to=["oc"], kind="say", arc=ARC, body="from c1")                                                          # 6
        add(frm="jake", to=["huddle-x", "c1"], kind="say", arc=ARC, body="huddle one", meta={"huddle": True})                # 7
        add(frm="jake", to=["room"], kind="say", arc="B", body="room-wide, other arc")                                         # 8
        add(frm="jake", to=["c1"], kind="say", arc=ARC, body="huddle two", meta={"huddle": True})                              # 9
        add(frm="room", to=["room"], kind="system", arc=ARC, meta={"event": "delivered", "chair": "c1"})                      # 10
        add(frm="c2", to=["c1"], kind="say", arc=None, body="arcless")                                                         # 11
        add(frm="oc", to=["@ENG"], kind="say", arc=ARC, body="a role", meta={"relay_files": ["from_oc_to_eng_12.md"]})       # 12
        self.store = Store()
        db.replay(self.log, self.store)

    def ids(self, events):
        return [e["id"] for e in events]

    def test_by_kind_is_the_store_s_event_bucket_with_an_arc_a_floor_and_newest_n(self):
        spawns = self.store.bucket(("event", "spawn"))
        self.assertEqual(self.ids(self.log.by_kind("spawn")), self.ids(spawns))
        self.assertEqual(self.ids(self.log.by_kind("spawn", arc=ARC, floor_rowid=1)), ["room:3", "room:4"])
        self.assertEqual(self.ids(self.log.by_kind("spawn", newest_n=2)), ["room:3", "room:4"])        # newest two, oldest first
        self.assertEqual(self.log.by_kind("nothing"), [])

    def test_spawn_events_are_the_chair_s_with_the_session_when_given(self):
        want = [e for e in self.store.bucket(("event", "spawn")) if e["meta"]["chair"] == "c1" and e["meta"]["session_id"] == "s1"]
        self.assertEqual(self.ids(self.log.spawn_events("c1", "s1")), self.ids(want))
        self.assertEqual(self.ids(self.log.spawn_events("c2")), ["room:4"])
        self.assertEqual(self.log.spawn_events("c1", "other"), [])

    def test_spawn_events_read_other_kinds_only_when_asked(self):
        self.log.append(frm="room", to=["room"], kind="system", arc=ARC, meta={"event": "occupant_candidate", "chair": "c1", "session_id": "s7"})
        self.assertEqual(self.log.spawn_events("c1", "s7"), [])
        got = self.log.spawn_events("c1", "s7", also=("occupant_candidate",))
        self.assertEqual([e["meta"]["event"] for e in got], ["occupant_candidate"])
        self.assertEqual(self.ids(self.log.spawn_events("c1", "s1", also=("occupant_candidate",))), self.ids(self.log.spawn_events("c1", "s1")))

    def test_huddle_page_is_the_store_s_huddle_tail(self):
        for n in (1, 2, 5):
            self.assertEqual(self.ids(self.log.huddle_page(ARC, n)), self.ids(self.store.bucket(("huddle", ARC))[-n:]))
        self.assertEqual(self.log.huddle_page("B", 5), [])

    def test_mirror_files_are_the_basenames_a_room_event_mirrors(self):
        want = {}
        for e in self.store.all_events():
            for f in (e.get("meta") or {}).get("relay_files") or []:
                want.setdefault(f.rsplit("/", 1)[-1], []).append(int(e["id"][5:]))
        self.assertEqual(self.log.mirror_files(), want)
        self.assertEqual(sorted(want), ["from_oc_to_c1_5.md", "from_oc_to_c2_5.md", "from_oc_to_eng_12.md"])

    def test_a_mirror_the_live_writer_never_filed_is_filed_at_the_next_open(self):
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("INSERT INTO events(ts, arc, frm, to_json, kind, subject, body, refs_json, meta_json)"
                    " VALUES ('t', 'A', 'oc', '[\"c1\"]', 'say', '', 'x', '[]', '{\"relay_files\": [\"late.md\"]}')")      # 13
        raw.close()
        self.log = db.Log(self.path)
        self.assertEqual(self.log.mirror_files()["late.md"], [13])

    def test_a_version_three_database_backfills_the_mirrors(self):
        want = self.log.mirror_files()
        self.log.close()
        raw = sqlite3.connect(str(self.path), isolation_level=None)
        raw.execute("DROP TABLE relay_mirrors")
        raw.execute("DELETE FROM projection_checkpoints WHERE name = 'relay_mirrors'")
        raw.execute("DELETE FROM schema_migrations WHERE version >= 4")
        raw.close()
        self.log = db.Log(self.path)
        self.assertEqual(self.log.mirror_files(), want)

    def test_max_ts_by_author_is_the_newest_ts_each_wrote(self):
        got = self.log.max_ts_by_author(ARC)
        events = [e for e in self.store.all_events() if e["arc"] in (ARC, None) and e["kind"] != "system"]
        want = {}
        for e in events:
            want[e["from"]] = max(e["ts"], want.get(e["from"], ""))
        self.assertEqual(got, want)
        self.assertNotIn("room", got)
        self.assertIn("room", self.log.max_ts_by_author(ARC, include_system=True))
        self.assertNotIn("c2", self.log.max_ts_by_author(ARC, with_arcless=False))                  # c2 wrote only arc-less and system

    def mail_want(self, addresses, chair, floor, owned=()):
        return [e for e in self.store.bucket(("mail",))
                if e["from"] != chair and any(a in (e["to"] or []) for a in addresses)
                and (e["ts"] >= floor or int(e["id"][5:]) in owned)]

    def test_mail_to_is_the_store_s_mail_for_the_chair_from_the_floor_plus_what_a_carry_owns(self):
        addresses = ["c1", "room", "@ENG"]
        self.assertEqual(self.ids(self.log.mail_to(addresses, "c1", "0000")), self.ids(self.mail_want(addresses, "c1", "0000")))
        self.assertNotIn("room:6", self.ids(self.log.mail_to(addresses, "c1", "0000")))                # c1's own words
        self.assertNotIn("room:10", self.ids(self.log.mail_to(addresses, "c1", "0000")))               # a system line is no mail
        self.assertEqual(self.log.mail_to(addresses, "c1", "9999"), [])                                 # past every event
        late = self.log.mail_to(addresses, "c1", "9999", owned_rowids=[2, 5])                           # the carry's set, whatever its age
        self.assertEqual(self.ids(late), ["room:2", "room:5"])
        self.assertEqual(self.ids(late), self.ids(self.mail_want(addresses, "c1", "9999", owned=(2, 5))))
        self.assertEqual(self.log.mail_to(addresses, "c1", None), [])                                   # not seated: no floor, no mail

    def test_mail_to_with_no_chair_keeps_the_chair_s_own_words_and_mail_from_is_an_author_s(self):
        got = self.ids(self.log.mail_to(["c1", "oc"], None, "0000"))
        self.assertIn("room:6", got)                                                                     # c1 to oc, kept: no author excluded
        self.assertEqual(self.ids(self.log.mail_from("c1", "0000")), ["room:6"])
        self.assertEqual(self.log.mail_from("c1", "9999"), [])
        self.assertEqual(self.ids(self.log.by_kind("delivered", chair="c1")), ["room:10"])
        self.assertEqual(self.log.by_kind("delivered", chair="c2"), [])

    def plan(self, conn, sql, args):
        return " | ".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, args).fetchall())

    def test_each_new_index_serves_the_query_it_exists_for_and_the_control_scans_without_it(self):
        cols = db.EVENT_COLS
        cases = {
            "events_huddle": (f"SELECT {cols} FROM events WHERE arc = ? AND {db.HUDDLE_WHERE} ORDER BY rowid DESC LIMIT ?", (ARC, 5)),
            "events_ts": (f"SELECT {cols} FROM events WHERE kind != 'system' AND frm != ? AND ts >= ?", ("c1", "0")),
            "events_meta_event": (f"SELECT {cols} FROM events WHERE {db.EVENT_NAME} = 'spawn' AND rowid > ?", (0,)),
        }
        bare = sqlite3.connect(":memory:")                                          # the same table with none of the indexes
        self.addCleanup(bare.close)
        for stmt in db.SCHEMA:
            bare.execute(stmt)
        for index, (sql, args) in cases.items():
            with self.subTest(index=index):
                self.assertIn(index, self.plan(self.log._conn, sql, args))
                self.assertNotIn(index, self.plan(bare, sql, args))
                self.assertNotIn("INDEX", self.plan(bare, sql, args))               # the control: without it, no index serves the query

    def test_the_readers_really_run_these_indexes(self):
        """The plans of the SELECTs each reader actually sends (sqlite's expanded trace), not a hand-copied twin."""
        calls = {"events_ts": lambda: self.log.mail_to(["c1"], "c1", "0"),
                 "events_huddle": lambda: self.log.huddle_page(ARC, 3),
                 "events_meta_event": lambda: self.log.spawn_events("c1")}
        for index, call in calls.items():
            seen = []
            for conn in (self.log._conn, self.log._read_conn):                       # the bounded readers ride the cold-read connection
                conn.set_trace_callback(seen.append)
            try:
                call()
            finally:
                for conn in (self.log._conn, self.log._read_conn):
                    conn.set_trace_callback(None)
            plans = [self.plan(self.log._conn, s, ()) for s in seen if s.lstrip().upper().startswith("SELECT")]
            self.assertTrue(any(index in p for p in plans), (index, plans))

    def test_mirror_lookup_is_a_primary_key_range(self):
        plan = self.plan(self.log._conn, "SELECT room_rowid FROM relay_mirrors WHERE filename = ?", ("x.md",))
        self.assertIn("PRIMARY KEY", plan)
