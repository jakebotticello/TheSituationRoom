"""G31 slice 1: shadow fold checkpoints (room/checkpoints.py) and the [retention] key (room/roomconfig.py). Nothing is deleted: the
slice proves, on a synthetic log built from the producers' own shapes, that "a checkpoint plus the rows after it" rebuilds the state
a whole replay builds, that a fold which does NOT is reported, and that the record the week gate reads says what was compared.
Scratch databases only; no room state.

    python -m unittest room.tests.test_checkpoints
"""
import contextlib
import hashlib
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from room import batches, checkpoints, config, db, eviction, foldcodec, projections, receipts, roomconfig
from room.store import Store
from room.tests import test_evict_differential as ted

ALL = [name for name, _, _ in checkpoints.FOLDS]


def fill(log, lo, hi):
    """Plumbing and a Codex chair's own output for steps lo..hi-1, in the producers' shapes (test_evict_differential)."""
    def work(tx):
        for n in range(lo, hi):
            chair, arc = ted.CHAIRS[n % len(ted.CHAIRS)], "A"
            meta, refs = ted.plumbing(n, chair, arc)
            tx.event(frm="room", to=[chair], kind="system", arc=arc, refs=refs, body=f"{meta['event']} {n}", meta=meta)
            for kw in ted.codex_rows(n):
                tx.event(arc=arc, **kw)
    log.transact(work)


def boot(log):
    """A Store as the daemon builds it: the folds registered, the whole log replayed, the replay settled."""
    store = Store()
    eviction.register(store, log)
    db.replay(log, store)
    eviction.settle(store)
    return store


def ro(log):
    return contextlib.closing(checkpoints._ro(log.path))


def checkpoint(log, store, prior=None):
    with ro(log) as conn:
        head, built = checkpoints.build(conn, prior)
    checkpoints.put(log, store, head, built, 1)
    return head


def digests(store):
    return {name: foldcodec.digest(checkpoints.state_of(store.eager(name))) for name in ALL}


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.log = db.Log(pathlib.Path(self._tmp.name) / "state" / "room.db")
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.log.close)

    def rows(self, event):
        return [e for e in self.log.since(0) if (e["meta"] or {}).get("event") == event]


class Equivalence(Case):
    def test_a_checkpoint_plus_the_rows_after_it_rebuilds_every_fold_a_whole_replay_builds(self):
        fill(self.log, 1, 1500)
        head = checkpoint(self.log, boot(self.log))
        fill(self.log, 1500, 2200)                                        # the rows after the checkpoint
        store = boot(self.log)
        results, through, bad = checkpoints.shadow(self.log, store)
        self.assertEqual(results, {name: "ok" for name in ALL})
        self.assertEqual(through, {name: head for name in ALL})
        self.assertEqual(bad, {})
        for name in ALL:                                                  # the 7 are not empty: the compare had something to hold
            self.assertTrue(any(checkpoints.state_of(store.eager(name)).values()), name)

    def test_red_control_the_rows_after_the_checkpoint_alone_do_not(self):
        fill(self.log, 1, 1500)
        head = checkpoint(self.log, boot(self.log))
        fill(self.log, 1500, 2200)
        store = boot(self.log)
        for name, event, make in checkpoints.FOLDS:
            fold = checkpoints._fresh(make)
            for ev in self.log.by_kind(event, floor_rowid=head):
                fold.prepare(ev)()
            self.assertNotEqual(foldcodec.digest(checkpoints.state_of(fold)), digests(store)[name], name)

    def test_a_checkpoint_built_on_a_checkpoint_equals_one_built_from_nothing(self):
        fill(self.log, 1, 1000)
        store = boot(self.log)
        checkpoint(self.log, store)
        fill(self.log, 1000, 2000)
        prior = self.log.checkpoints()
        with ro(self.log) as conn:
            head, incremental = checkpoints.build(conn, prior)
            same_head, whole = checkpoints.build(conn, None)
        self.assertEqual(head, same_head)
        for name in ALL:
            self.assertEqual(foldcodec.digest(foldcodec.load(incremental[name][0])),
                             foldcodec.digest(foldcodec.load(whole[name][0])), name)

    def test_old_version_batch_checkpoints_are_rebuilt_to_what_a_whole_replay_builds(self):
        pairs = {("c1", "t1")}
        was = {"batches.batch_acked": (1, {"ids": {"room:1"}}),          # each fold's previous version and shape
               "batches.item": (2, {"turns": pairs}), "batches.turn": (2, {"turns": pairs})}
        fill(self.log, 1, 1500)
        checkpoint(self.log, boot(self.log))
        for name, (version, state) in was.items():
            old = foldcodec.dump(state)
            row = (version, old, hashlib.sha256(old.encode("utf-8")).hexdigest(), name)
            self.log.transact(lambda tx: tx.run("UPDATE fold_checkpoints SET state_version = ?, state_json = ?, sha256 = ?"
                                                " WHERE name = ?", row))
        fill(self.log, 1500, 1600)
        with ro(self.log) as conn:
            _, got = checkpoints.build(conn, self.log.checkpoints())
        replayed = digests(boot(self.log))
        for name, (version, _) in was.items():
            self.assertGreater(got[name][1], version, name)
            self.assertEqual(foldcodec.digest(foldcodec.load(got[name][0])), replayed[name], name)

    def test_the_receipts_late_repeat_has_the_same_exact_state_on_each_path(self):
        """Keys repeated after the memory trimmed them: the replay, a live process and a checkpoint all trim after every event, so
        the repeat is remembered again at the end on every path."""
        chair = "c1"
        send = lambda *keys: self.log.append(frm="room", to=[chair], kind="system", body="usage receipt",
                                             meta={"event": "usage_receipt", "chair": chair, "rows": [{"key": k} for k in keys]})
        with mock.patch.object(receipts, "KEYS_KEPT", 3):
            send("A", "B")
            send("C", "D")
            store = boot(self.log)
            checkpoint(self.log, store)
            send("A")                                                     # a late repeat of a key the checkpoint had trimmed
            send("E")
            whole = boot(self.log)
            expected = [(chair, "D"), (chair, "A"), (chair, "E")]
            self.assertEqual(list(whole.eager("receipts").seen), expected)
            seeded = checkpoints._seed(receipts.Keys, self.log.checkpoints()["receipts"])[0]
            for ev in self.log.by_kind(receipts.EVENT, floor_rowid=self.log.checkpoints()["receipts"][0]):
                seeded.prepare(ev)()
            self.assertEqual(list(seeded.seen), expected)
            with ro(self.log) as conn:
                built = checkpoints.build(conn, self.log.checkpoints())[1]["receipts"][0]
            self.assertEqual(list(foldcodec.load(built)["seen"]), expected)
            results, _, bad = checkpoints.shadow(self.log, whole)
            self.assertEqual(results["receipts"], "ok")
            self.assertEqual(bad, {})


class Shadow(Case):
    def test_no_checkpoint_compares_nothing_and_sets_no_error(self):
        fill(self.log, 1, 300)
        store = boot(self.log)
        row = checkpoints.run_shadow(self.log, store)
        self.assertEqual(row["meta"]["folds"], {name: "no checkpoint" for name in ALL})
        self.assertEqual((row["meta"]["compared"], row["meta"]["through"]), (0, {}))
        self.assertIn("nothing compared", row["body"])
        self.assertNotIn(checkpoints.ERROR_KEY, store.errors)

    def test_a_good_compare_names_the_rowid_each_fold_stood_at(self):
        fill(self.log, 1, 800)
        head = checkpoint(self.log, boot(self.log))
        store = boot(self.log)
        row = checkpoints.run_shadow(self.log, store)
        self.assertEqual(row["meta"]["compared"], 7)
        self.assertEqual(row["meta"]["through"], {name: head for name in ALL})
        self.assertIn("ok, 7 of 7", row["body"])
        self.assertEqual([e["id"] for e in self.rows(checkpoints.SHADOW_EVENT)], [row["id"]])

    def test_a_corrupt_checkpoint_is_a_mismatch_loud_once_and_a_later_pass_clears_the_error_but_keeps_the_row(self):
        fill(self.log, 1, 800)
        checkpoint(self.log, boot(self.log))
        self.log.transact(lambda tx: tx.run("UPDATE fold_checkpoints SET state_json = '{}' WHERE name = 'delivered'"))
        store = boot(self.log)
        row = checkpoints.run_shadow(self.log, store)
        self.assertEqual(row["meta"]["folds"]["delivered"], "MISMATCH")
        self.assertEqual(row["meta"]["compared"], 7)
        self.assertIn("delivered", store.errors[checkpoints.ERROR_KEY]["detail"])
        self.assertIn("MISMATCH delivered", row["body"])
        self.assertEqual(len(self.rows(checkpoints.SHADOW_EVENT)), 1)
        fill(self.log, 800, 900)
        checkpoint(self.log, store)                                       # a new, good checkpoint of every fold
        store = boot(self.log)
        store.set_error(checkpoints.ERROR_KEY, "an earlier mismatch")
        row2 = checkpoints.run_shadow(self.log, store)
        self.assertEqual(row2["meta"]["folds"], {name: "ok" for name in ALL})
        self.assertNotIn(checkpoints.ERROR_KEY, store.errors)             # cleared by a pass that compared everything
        self.assertEqual(len(self.rows(checkpoints.SHADOW_EVENT)), 2)     # the mismatch row stays

    def test_a_stale_version_is_ignored_and_never_counted_as_a_pass(self):
        fill(self.log, 1, 800)
        checkpoint(self.log, boot(self.log))
        store = boot(self.log)
        with mock.patch.object(projections._Delivered, "STATE_VERSION", projections._Delivered.STATE_VERSION + 1):
            row = checkpoints.run_shadow(self.log, store)
        self.assertEqual(row["meta"]["folds"]["delivered"], "stale version")
        self.assertEqual(row["meta"]["compared"], 6)
        self.assertNotIn("delivered", row["meta"]["through"])
        self.assertIn("ok, 6 of 7", row["body"])

    def test_a_stale_version_does_not_clear_an_earlier_error(self):
        fill(self.log, 1, 300)
        store = boot(self.log)
        store.set_error(checkpoints.ERROR_KEY, "earlier")
        checkpoints.run_shadow(self.log, store)                          # nothing compared: the error stays
        self.assertIn(checkpoints.ERROR_KEY, store.errors)

    def test_a_partial_compare_does_not_clear_an_earlier_error(self):
        fill(self.log, 1, 800)
        checkpoint(self.log, boot(self.log))
        store = boot(self.log)
        store.set_error(checkpoints.ERROR_KEY, "earlier")
        with mock.patch.object(projections._Delivered, "STATE_VERSION", projections._Delivered.STATE_VERSION + 1):
            row = checkpoints.run_shadow(self.log, store)
        self.assertEqual(row["meta"]["compared"], 6)                      # six folds passed, one was not compared
        self.assertIn(checkpoints.ERROR_KEY, store.errors)

    def test_the_shadow_row_carries_its_cost_and_the_checkpoint_row_its_write_time(self):
        fill(self.log, 1, 400)
        checkpoint(self.log, boot(self.log))
        event = self.rows(checkpoints.CHECKPOINT_EVENT)[0]
        written = event["meta"]
        self.assertIsInstance(written["write_ms"], int)
        self.assertIn(f"write_ms {written['write_ms']}", event["body"])        # the log tool shows bodies, not meta
        row = checkpoints.run_shadow(self.log, boot(self.log))
        self.assertIsInstance(row["meta"]["compare_ms"], int)
        self.assertTrue(row["body"].endswith(f"compare_ms {row['meta']['compare_ms']}"))
        self.assertEqual(set(row["meta"]["bytes"]), set(ALL))
        self.assertEqual(row["meta"]["bytes"], written["bytes"])

    def test_the_boot_step_writes_one_row_and_nothing_else(self):
        fill(self.log, 1, 500)
        checkpoint(self.log, boot(self.log))
        store = boot(self.log)
        before = self.log.head()
        checkpoints.run_shadow(self.log, store)
        self.assertEqual(self.log.head(), before + 1)

    def test_a_compare_that_cannot_run_is_an_error_on_the_status_line_and_the_boot_goes_on(self):
        store = boot(self.log)
        with mock.patch.object(checkpoints, "shadow", side_effect=RuntimeError("disk")):
            self.assertIsNone(checkpoints.run_shadow(self.log, store))
        self.assertIn("shadow compare failed: RuntimeError: disk", store.errors[checkpoints.ERROR_KEY]["detail"])


class Writer(Case):
    def test_idle_pass_reads_only_metadata_and_due_pass_still_loads_the_blobs(self):
        fill(self.log, 1, 30)
        store = boot(self.log)
        checkpoint(self.log, store)
        now = [time.time()]
        ck = checkpoints.Checkpointer(self.log, store, clock=lambda: now[0])
        now[0] += checkpoints.FIRST_DELAY_S + 1
        with mock.patch.object(self.log, "checkpoints", wraps=self.log.checkpoints) as blobs:
            self.assertIsNone(ck.pass_())
            blobs.assert_not_called()
            with mock.patch.object(checkpoints, "MIN_ROWS", 1):
                event = ck.pass_()
            blobs.assert_called_once_with()
        self.assertEqual(event["meta"]["event"], checkpoints.CHECKPOINT_EVENT)
        self.assertEqual(set(self.log.checkpoints()), set(ALL))

    def test_the_table_is_not_a_numbered_migration_and_keeps_the_newest_two_per_fold(self):
        top = self.log._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        self.assertEqual(top, db.SCHEMA_VERSION)
        fill(self.log, 1, 300)
        store = boot(self.log)
        heads = []
        for _ in range(3):
            heads.append(checkpoint(self.log, store, self.log.checkpoints()))
            fill(self.log, 300 + len(heads) * 10, 310 + len(heads) * 10)
        kept = self.log._conn.execute("SELECT through_rowid FROM fold_checkpoints WHERE name = 'woke' ORDER BY 1").fetchall()
        self.assertEqual([r[0] for r in kept], heads[-2:])
        self.assertEqual({name: row[0] for name, row in self.log.checkpoints().items()}, {name: heads[-1] for name in ALL})
        self.assertEqual(len(self.rows(checkpoints.CHECKPOINT_EVENT)), 3)

    def test_the_checkpointer_builds_on_its_own_connection_waits_out_the_boot_and_is_due_only_when_rows_or_time_say_so(self):
        fill(self.log, 1, 400)
        store = boot(self.log)
        now = [time.time()]
        ck = checkpoints.Checkpointer(self.log, store, clock=lambda: now[0])
        self.assertIsNone(ck.pass_())                                     # inside the first delay
        now[0] += checkpoints.FIRST_DELAY_S + 1
        held = []
        real = checkpoints.build
        with mock.patch.object(checkpoints, "build", side_effect=lambda *a: (held.append(self.log._lock.locked()), real(*a))[1]):
            first = ck.pass_()
        self.assertIsNotNone(first)
        self.assertEqual(held, [False])                                   # the writer connection's lock was not held while building
        self.assertEqual(first["meta"]["event"], checkpoints.CHECKPOINT_EVENT)
        self.assertIsNone(ck.pass_())                                     # same head, same hour: not due
        fill(self.log, 400, 500)
        with mock.patch.object(checkpoints, "MIN_ROWS", 10):
            self.assertIsNotNone(ck.pass_())                              # enough rows
        now[0] += checkpoints.EVERY_S + 1
        self.assertIsNotNone(ck.pass_())                                  # enough time

    def test_an_unreadable_checkpoint_is_rebuilt_from_nothing_not_trusted(self):
        fill(self.log, 1, 400)
        store = boot(self.log)
        checkpoint(self.log, store)
        self.log.transact(lambda tx: tx.run("UPDATE fold_checkpoints SET state_json = '{}' WHERE name = 'batches.turn'"))
        hit = self.log._conn.execute("SELECT COUNT(*) FROM fold_checkpoints WHERE state_json = '{}'").fetchone()[0]
        self.assertEqual(hit, 1)                                          # the corruption landed on the stored name, and only there
        fill(self.log, 400, 450)
        prior, damaged = self.log.checkpoints(), []
        with ro(self.log) as conn:
            _, got = checkpoints.build(conn, prior, damaged)
            _, whole = checkpoints.build(conn, None)
        self.assertEqual(foldcodec.digest(foldcodec.load(got["batches.turn"][0])), foldcodec.digest(foldcodec.load(whole["batches.turn"][0])))
        self.assertEqual(damaged, [{"fold": "batches.turn", "through": prior["batches.turn"][0], "reason": "sha256 differs"}])

    def test_the_unreadable_prior_is_recorded_in_the_row_that_replaces_it_and_in_no_other_way(self):
        fill(self.log, 1, 400)
        checkpoint(self.log, boot(self.log))
        self.log.transact(lambda tx: tx.run("UPDATE fold_checkpoints SET state_json = '{\"secret_key\": 1}' WHERE name = 'woke'"))
        fill(self.log, 400, 450)
        now = [time.time()]
        ck = checkpoints.Checkpointer(self.log, boot(self.log), clock=lambda: now[0])
        now[0] += checkpoints.FIRST_DELAY_S + 1
        with mock.patch.object(checkpoints, "MIN_ROWS", 10):
            row = ck.pass_()
        old = self.rows(checkpoints.CHECKPOINT_EVENT)[0]["meta"]
        self.assertEqual(old["unreadable_prior"], [])
        self.assertEqual(row["meta"]["unreadable_prior"], [{"fold": "woke", "through": old["through"], "reason": "sha256 differs"}])
        self.assertIn("unreadable prior: woke", row["body"])
        self.assertNotIn("secret_key", str(row))                              # the blob's keys are never quoted
        self.assertEqual(self.log.checkpoints()["woke"][0], row["meta"]["through"])     # the replacement is in the same commit

    def test_every_checkpointed_fold_declares_a_state_version_and_holds_only_what_the_codec_can(self):
        for name, _, make in checkpoints.FOLDS:
            self.assertIsInstance(make.STATE_VERSION, int, name)
            foldcodec.load(foldcodec.dump(checkpoints.state_of(checkpoints._fresh(make))))
        self.assertEqual(ALL, ["delivered", "woke", "inject_done", "batches.batch_acked", "batches.item", "batches.turn", "receipts"])
        self.assertIs(batches._Closed.STATE_VERSION, 2)

    def test_on_is_refused_in_the_log_and_on_the_status_line_and_runs_shadow(self):
        self.assertEqual([checkpoints.effective(m) for m in ("off", "shadow", "on")], ["off", "shadow", "shadow"])
        fill(self.log, 1, 300)
        checkpoint(self.log, boot(self.log))
        store = boot(self.log)
        row = checkpoints.run_shadow(self.log, store, "on")
        self.assertIn("`on` refused: deletion is not built", row["body"])
        self.assertEqual((row["meta"]["mode"], row["meta"]["configured"]), ("shadow", "on"))
        self.assertIn("deletion is not built", store.errors[checkpoints.REFUSED_KEY]["detail"])
        self.assertEqual(row["meta"]["compared"], 7)                      # it still compared
        quiet = Store()
        checkpoints.run_shadow(self.log, quiet, "shadow")
        self.assertNotIn(checkpoints.REFUSED_KEY, quiet.errors)


class RetentionKey(unittest.TestCase):
    BASE = '[chairs.c1]\nvendor = "claude"\n'

    def mode(self, text, room):
        return roomconfig.parse(self.BASE + text).retention_for(room)

    def test_the_exact_room_wins_over_the_shared_default(self):
        text = '[retention]\nmode = "off"\n[retention.rooms]\ntsar = "shadow"\n'
        self.assertEqual(self.mode(text, "tsar"), "shadow")
        self.assertEqual(self.mode(text, "website"), "off")               # another room reads the same shared file: off
        self.assertEqual(self.mode(text, "steward"), "off")

    def test_a_shared_default_applies_to_a_room_with_no_entry_and_a_missing_key_is_off(self):
        self.assertEqual(self.mode('[retention]\nmode = "shadow"\n', "website"), "shadow")
        self.assertEqual(self.mode("", "tsar"), "off")
        self.assertEqual(self.mode('[retention.rooms]\ntsar = "on"\n', "tsar"), "on")      # parsed; the slice acts on it as shadow

    def test_anything_else_is_refused_by_name(self):
        for text, word in (('[retention]\nmode = "sometimes"\n', "sometimes"), ('[retention]\nbogus = 1\n', "bogus"),
                           ('[retention.rooms]\ntsar = 1\n', "tsar"), ('[retention]\nrooms = "tsar"\n', "rooms"),
                           ('retention = 1\n', "retention")):
            with self.subTest(text=text), self.assertRaises(roomconfig.RoomConfigError) as e:
                roomconfig.parse(self.BASE + text)
            self.assertIn(word, str(e.exception))

    def test_the_shipped_room_toml_is_off_everywhere(self):
        """P49-15: the release carries no per-room retention row; a machine-local override sets one."""
        cfg = roomconfig.load(config.REPO / "room" / "room.toml")
        self.assertEqual((cfg.retention_for("tsar"), cfg.retention_for("website"), cfg.retention_for("steward")),
                         ("off", "off", "off"))


if __name__ == "__main__":
    unittest.main()
