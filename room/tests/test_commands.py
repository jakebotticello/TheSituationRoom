"""The transactional room-local say (room/commands.py), against a temporary database. Never state\\room.db."""
import pathlib
import sqlite3
import tempfile
import threading
import unittest

from room import commands, db
from room.store import Store

ARC = "HARNESS_tsar"


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "state" / "room.db"
        self.log = db.Log(self.path)
        self.store = Store()

    def tearDown(self):
        self.log.close()
        self._tmp.cleanup()

    def say(self, body="hi", to=("oc",), command_id=None, **kw):
        args = dict(principal="eng_cc3", arc=ARC, kind="say", to=list(to), refs=[], body=body, stamped_body=body,
                    command_id=command_id)
        args.update(kw)
        return commands.say_command(self.log, self.store, **args)

    def count(self, table):
        raw = sqlite3.connect(str(self.path))
        try:
            return raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        finally:
            raw.close()


class OneCommit(Case):
    def test_a_say_is_one_event_one_command_and_an_outbox_row_per_recipient(self):
        ev, replayed = self.say(to=("oc", "eng_cc1", "oc"))
        self.assertFalse(replayed)
        self.assertEqual((ev["id"], ev["to"], ev["kind"], ev["from"]), ("room:1", ["oc", "eng_cc1", "oc"], "say", "eng_cc3"))
        self.assertEqual((self.count("events"), self.count("commands"), self.count("delivery_outbox")), (1, 1, 2))
        self.assertEqual(self.store.events["room:1"]["body"], "hi")        # published after the commit

    def test_the_outbox_records_intent_and_dispatches_nothing(self):
        self.say()
        raw = sqlite3.connect(str(self.path))
        try:
            self.assertEqual(raw.execute("SELECT status FROM delivery_outbox").fetchall(), [("intent",)])
        finally:
            raw.close()
        self.assertEqual(self.store.events["room:1"]["read_by"], [])

    def test_a_failure_before_the_commit_leaves_nothing_at_each_statement(self):
        for fail_at in range(1, 4):                       # the event insert's index rows aside: commands, then each outbox row
            self.tearDown()
            self.setUp()
            real = db.Tx.run

            def flaky(tx, sql, args=(), _n=[0], _at=fail_at):
                _n[0] += 1
                if _n[0] == _at:
                    raise RuntimeError("boom")
                return real(tx, sql, args)

            db.Tx.run = flaky
            try:
                with self.assertRaises(RuntimeError):
                    self.say(to=("oc", "eng_cc1"))
            finally:
                db.Tx.run = real
            self.assertEqual((self.count("events"), self.count("commands"), self.count("delivery_outbox")), (0, 0, 0))
            self.assertEqual(self.store.events, {})
            self.assertEqual(self.log.pending, set())

    def test_a_failure_after_the_commit_before_the_notification_is_recovered_once(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        ev, _ = self.say()
        self.store.upsert_event = real
        self.assertEqual((self.count("events"), self.count("commands")), (1, 1))     # committed, one row
        self.assertEqual(self.store.events, {})
        self.assertIn("publish", self.store.errors)
        self.assertEqual(self.log.pending, {1})
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual(db.catch_up(self.log, self.store), 0)                        # exactly once
        self.assertEqual(list(self.store.events), ["room:1"])
        self.assertEqual(self.count("events"), 1)                                     # no second insert repaired it

    def test_the_next_ordinary_say_delivers_a_failed_publish_with_no_restart_and_no_catch_up_call(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        self.say(body="first")
        self.store.upsert_event = real
        self.assertEqual((self.store.events, self.log.pending), ({}, {1}))
        self.say(body="second")
        self.assertEqual(sorted(self.store.events), ["room:1", "room:2"])
        self.assertEqual(self.log.pending, set())
        self.assertEqual(self.count("events"), 2)

    def test_idle_recovery_on_the_tick_needs_no_say_and_no_restart(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        self.say()
        self.store.upsert_event = real
        self.assertEqual((self.store.events, self.log.pending), ({}, {1}))
        commands.deliver_pending(self.log, self.store)                # what the daemon's board pass calls, with no say
        self.assertEqual((list(self.store.events), self.log.pending), (["room:1"], set()))
        self.assertEqual(self.count("events"), 1)

    def test_the_daemons_board_pass_is_the_idle_owner(self):
        src = (pathlib.Path(commands.__file__).parent / "runtime.py").read_text(encoding="utf-8")
        head = src.split("    def board_pass():\n", 1)[1].split("\n", 1)[0]
        self.assertIn("commands.deliver_pending(log, store)", head)

    def got(self, q):
        """What a real subscriber queue received: the append events, and whether the store detached it for a resync."""
        events = []
        while not q.empty():
            item = q.get_nowait()
            if item is not None and item[0] == "append":
                events.append(item[1]["id"])
        return events, q.dropped

    def break_fanout(self, deliver_to=()):
        """The next append notification delivers to `deliver_to` only, then raises: the Store has already mutated."""
        real = self.store.publish
        state = {"armed": True}

        def publish(kind, ev):
            if kind == "append" and state["armed"]:
                state["armed"] = False
                for q in deliver_to:
                    q.put_nowait((kind, ev))
                raise RuntimeError("notify failed")
            return real(kind, ev)

        self.store.publish = publish

    def test_one_owner_two_concurrent_recoveries_publish_a_pending_row_once(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        self.say()
        self.store.upsert_event = real
        q = self.store.subscribe()
        gate, results = threading.Barrier(2), []
        threads = [threading.Thread(target=lambda: (gate.wait(), results.append(db.catch_up(self.log, self.store))))
                   for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((sorted(results), self.got(q), self.log.pending), ([0, 1], (["room:1"], False), set()))

    def test_an_original_publish_and_a_recovery_publish_the_row_once_and_keep_read_state(self):
        q = self.store.subscribe()
        entered, release = threading.Event(), threading.Event()
        real = self.store.upsert_event

        def slow(ev):
            entered.set()
            release.wait(5)
            return real(ev)

        self.store.upsert_event = slow
        t = threading.Thread(target=lambda: self.say())
        t.start()
        self.assertTrue(entered.wait(5))                       # the original publish holds the owner mid-upsert
        r = []
        u = threading.Thread(target=lambda: r.append(db.catch_up(self.log, self.store)))
        u.start()
        release.set()
        t.join()
        u.join()
        self.assertEqual((r, self.got(q), self.log.pending), ([0], (["room:1"], False), set()))
        self.store.events["room:1"]["read_by"] = ["oc"]
        self.assertEqual(db.catch_up(self.log, self.store), 0)
        self.assertEqual(self.store.events["room:1"]["read_by"], ["oc"])

    def test_a_failure_after_the_store_mutated_resyncs_the_subscriber_and_never_upserts_again(self):
        q = self.store.subscribe()
        self.break_fanout()                                     # the Store mutated; no subscriber was told
        self.say()
        self.assertEqual((self.got(q), self.log.pending, self.count("events")), (([], False), {1}, 1))
        self.assertIn("publish", self.store.errors)
        self.store.events["room:1"]["read_by"] = ["oc"]         # read state a second upsert would reset
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual((self.got(q), self.log.pending, self.store.events["room:1"]["read_by"], self.count("events")),
                         (([], True), set(), ["oc"], 1))        # told to resync: dropped, so the browser reconnects
        self.assertEqual(db.catch_up(self.log, self.store), 0)

    def test_a_throw_in_the_store_mutation_is_a_different_failure_and_leaves_the_store_untouched(self):
        # F7 (QCA 187799, REV 190986): the failure above is a NOTIFICATION failing after the Store changed (resync, never a second
        # upsert). A throw while the Store reads the event's shape comes before any mutation, so the id is unpublished and
        # catch_up files it whole, buckets included.
        from room import store as store_mod
        real = store_mod.keys_of
        store_mod.keys_of = lambda ev: (_ for _ in ()).throw(RuntimeError("shape unreadable"))
        try:
            self.say()
        finally:
            store_mod.keys_of = real
        self.assertEqual((self.store.events, self.store.seq, self.log.pending, self.count("events")), ({}, 0, {1}, 1))
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual(([e["id"] for e in self.store.bucket(("mail",))], list(self.store.events), self.log.pending),
                         (["room:1"], ["room:1"], set()))

    def test_a_partial_fanout_gets_the_other_subscriber_a_resync(self):
        q1, q2 = self.store.subscribe(), self.store.subscribe()
        self.break_fanout(deliver_to=[q1])                      # q1 received the append, q2 did not
        self.say()
        self.store.events["room:1"]["read_by"] = ["oc"]
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual(self.got(q1)[0], ["room:1"])
        self.assertEqual(self.got(q2), ([], True))
        self.assertEqual((self.log.pending, self.store.events["room:1"]["read_by"], self.count("events")), (set(), ["oc"], 1))


    def test_the_store_is_keyed_by_event_id_and_db_owns_the_lock(self):
        self.say()
        self.assertEqual(list(self.store.events), ["room:1"])
        self.assertEqual(self.store.events["room:1"]["id"], "room:1")
        self.assertIsNotNone(self.log.pub_lock)

    def test_a_row_that_keeps_failing_does_not_hold_the_rows_after_it_and_the_error_clears_at_the_end(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        self.say(body="one")
        self.say(body="two")
        self.say(body="three")
        self.assertEqual(self.log.pending, {1, 2, 3})

        def poisoned(ev):
            if ev["id"] == "room:1":
                raise RuntimeError("poison")
            return real(ev)

        self.store.upsert_event = poisoned
        self.assertEqual(db.catch_up(self.log, self.store), 2)
        self.assertEqual((sorted(self.store.events), self.log.pending), (["room:2", "room:3"], {1}))
        self.assertIn("room:1", self.store.errors["publish"]["detail"])
        self.store.upsert_event = real
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual((self.log.pending, self.store.errors.get("publish")), (set(), None))

    def test_a_catch_up_that_still_fails_never_fails_the_next_say(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        self.say(body="first")
        ev, _ = self.say(body="second")                    # catch_up and the new publish both fail; the say still commits
        self.store.upsert_event = real
        self.assertEqual((ev["id"], self.count("events"), self.log.pending), ("room:2", 2, {1, 2}))
        self.say(body="third")
        self.assertEqual(sorted(self.store.events), ["room:1", "room:2", "room:3"])
        self.assertEqual(self.log.pending, set())

    def test_a_restart_with_an_empty_store_publishes_a_committed_row_once(self):
        real = self.store.upsert_event
        self.store.upsert_event = lambda ev: (_ for _ in ()).throw(RuntimeError("store down"))
        self.say()
        self.store.upsert_event = real
        self.log.close()
        self.log = db.Log(self.path)
        fresh = Store()
        self.assertEqual(db.replay(self.log, fresh), 1)
        self.assertEqual(list(fresh.events), ["room:1"])
        self.assertEqual(self.log.pending, set())


class Dedupe(Case):
    def test_an_explicit_id_replays_the_first_event_and_writes_nothing(self):
        first, _ = self.say(command_id="c-1")
        again, replayed = self.say(command_id="c-1")
        self.assertTrue(replayed)
        self.assertEqual(again["id"], first["id"])
        self.assertEqual((self.count("events"), self.count("commands"), self.count("delivery_outbox")), (1, 1, 1))
        self.assertEqual(len(self.store.events), 1)

    def test_the_same_id_with_other_inputs_is_refused_before_any_write(self):
        self.say(command_id="c-1")
        for kw in ({"body": "other", "stamped_body": "other"}, {"to": ["eng_cc1"]}, {"refs": ["room:9"]}, {"kind": "report"},
                   {"huddle": True}):
            with self.assertRaises(commands.CommandConflict):
                self.say(command_id="c-1", **kw)
        self.assertEqual((self.count("events"), self.count("commands")), (1, 1))

    def test_a_say_without_an_id_is_a_fresh_command_each_time(self):
        self.say()
        self.say()
        self.assertEqual((self.count("events"), self.count("commands")), (2, 2))

    def test_an_id_is_bound_to_its_generation_and_a_successor_never_gets_the_predecessors_event(self):
        first, _ = self.say(command_id="c-g", generation=3)
        again, replayed = self.say(command_id="c-g", generation=3)
        self.assertTrue(replayed)
        self.assertEqual(again["id"], first["id"])
        for gen in (4, None):
            with self.assertRaises(commands.CommandConflict):
                self.say(command_id="c-g", generation=gen)
        self.assertEqual((self.count("events"), self.count("commands")), (1, 1))

    def test_two_chairs_may_use_the_same_id_and_each_replays_only_its_own(self):
        a, _ = self.say(command_id="say-1", principal="eng_cc3", body="mine")
        b, replayed = self.say(command_id="say-1", principal="eng_cc4", body="theirs")
        self.assertFalse(replayed)
        self.assertNotEqual(a["id"], b["id"])
        again, replayed = self.say(command_id="say-1", principal="eng_cc4", body="theirs")
        self.assertEqual((again["id"], replayed), (b["id"], True))
        self.assertEqual(self.count("commands"), 2)

    def test_a_row_stored_under_a_raw_id_by_the_landed_code_still_replays_for_its_chair_only(self):
        def old_style(tx):
            ev = tx.event(frm="eng_cc3", to=["oc"], kind="say", body="old", arc=ARC)
            tx.run("INSERT INTO commands(command_id, principal, recipient_json, generation, epoch, payload_sha256, status,"
                   " event_rowid) VALUES (?,?,?,?,?,?,?,?)",
                   ("legacy-1", "eng_cc3", '["oc"]', None, None,
                    commands.payload_hash("eng_cc3", ARC, "say", ["oc"], [], "old", False), "committed", ev["source"]["rowid"]))
        self.log.transact(old_style)
        again, replayed = self.say(command_id="legacy-1", body="old")
        self.assertEqual((again["id"], replayed), ("room:1", True))
        other, replayed = self.say(command_id="legacy-1", body="old", principal="eng_cc4")
        self.assertFalse(replayed)
        self.assertEqual(self.count("events"), 2)

    def test_to_must_be_a_list_or_tuple_and_a_tuple_is_recorded_as_a_list_everywhere(self):
        with self.assertRaises(TypeError):                      # not through self.say, which turns a string into a list of letters
            commands.say_command(self.log, self.store, principal="eng_cc3", arc=ARC, kind="say", to="oc", refs=[], body="x",
                                 stamped_body="x")
        self.assertEqual(self.count("events"), 0)
        ev, _ = self.say(to=("oc", "eng_cc1"))
        self.assertEqual(ev["to"], ["oc", "eng_cc1"])
        raw = sqlite3.connect(str(self.path))
        try:
            self.assertEqual(raw.execute("SELECT recipient_json FROM commands").fetchall(), [('["oc", "eng_cc1"]',)])
            self.assertEqual(raw.execute("SELECT recipient FROM delivery_outbox ORDER BY recipient").fetchall(),
                             [("eng_cc1",), ("oc",)])
        finally:
            raw.close()

    def test_the_hash_ignores_the_rooms_stamps_but_not_the_callers_inputs(self):
        a = commands.payload_hash("p", ARC, "say", ["oc"], [], "hi", False)
        self.assertEqual(a, commands.payload_hash("p", ARC, "say", ["oc"], [], "hi", False))
        self.assertNotEqual(a, commands.payload_hash("p", ARC, "say", ["oc"], [], "hi!", False))
        first, _ = self.say(body="hi", stamped_body="CAPPED hi", command_id="c-2")
        again, replayed = self.say(body="hi", stamped_body="a different stamp", command_id="c-2")
        self.assertTrue(replayed)
        self.assertEqual(again["body"], "CAPPED hi")

    def test_concurrent_same_id_calls_make_one_event(self):
        out, errors = [], []

        def go():
            try:
                out.append(self.say(command_id="race"))
            except Exception as e:                         # noqa: BLE001: a thread's failure must fail the test
                errors.append(e)

        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(r for _, r in out), [False] + [True] * 7)
        self.assertEqual({ev["id"] for ev, _ in out}, {"room:1"})
        self.assertEqual((self.count("events"), self.count("commands"), self.count("delivery_outbox")), (1, 1, 1))


class Conversation(Case):
    def test_a_say_to_the_owner_is_indexed_in_the_same_commit(self):
        self.say(to=("jake",), principal="oc")
        raw = sqlite3.connect(str(self.path))
        try:
            self.assertEqual(raw.execute("SELECT arc, chair, event_rowid FROM conv_index").fetchall(), [(ARC, "oc", 1)])
        finally:
            raw.close()


if __name__ == "__main__":
    unittest.main()
