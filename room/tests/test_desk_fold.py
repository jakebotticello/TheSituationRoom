"""P55-8 stage 1b.1 (orch#531, GO room:1471093, revw3 conditions room:1471073) and P55-10 e1: the Desk fold (room/deskfold.py) keeps the
asks to the owner that are not yet irrevocably closed. Every Desk reader takes its open set from desk.open_set (the fold, else the log's
own read, else the hot events), and a throttled cross-check compares the fold with the log's own all-arc read.

    python -m unittest room.tests.test_desk_fold
"""
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import db, desk, deskfold, eviction, gates, roomconfig, silence
from room.store import Store, StoreError

ARC = "T_arc"
OTHER = "Other_arc"
TWO = "- D1: first\n- D2: second"


def seat(*roles):
    return roomconfig.RoomConfig(chairs={"d1": roomconfig.Chair("claude", roles=roles, arc=ARC)})


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store()
        self.fold = self.store.register_fold("desk", ("desk",), deskfold.DeskFold)
        self.log = db.Log(pathlib.Path(self._tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.gate = gates.DeskGate(self.store, self.log)
        self.tally = self.store.desk_fold

    def ask(self, body="- D1: pick one", to=("jake",), arc=ARC, frm="c1", meta=None):
        return db.record(self.log, self.store, frm=frm, to=list(to), kind="ask", arc=arc, body=body, meta=meta or {})["id"]

    def answer(self, ask, frm="jake", tag="D1", meta=None, arc=ARC):
        meta = dict({"disposition": "done"}, **({"tag": tag} if tag else {}), **(meta or {}))
        return db.record(self.log, self.store, frm=frm, to=["c1"], kind="answer", arc=arc, body="ok", refs=[ask], meta=meta)["id"]

    def refold(self):
        self.gate.run()

    def cross(self):
        """One log cross-check now, the throttle off, on the Store's current revision."""
        self.fold.oracle_at = None
        deskfold.check(self.store, self.log, self.store.key_revision(("desk",)), roomconfig.current(), len(self.store.desk))

    def agree(self):
        """The fold and the log's own read agree on a fresh cross-check, with nothing counted against them."""
        self.cross()
        self.assertEqual((self.tally["oracle_mismatched"], self.tally["oracle_errors"], self.tally["oracle_inconclusive"], self.tally["errors"]),
                         (0, 0, 0, 0), self.tally)
        self.assertGreaterEqual(self.tally["oracle_compared"], 1)
        self.assertNotIn("desk_fold", self.store.errors)

    def unpublished(self, body=TWO, to=("jake",)):
        """An ask committed to the log whose publish failed; -> its id."""
        ev = self.log.transact(lambda tx: tx.event(frm="c1", to=list(to), kind="ask", arc=ARC, body=body, meta={}))
        with mock.patch.object(self.store, "upsert_event", side_effect=RuntimeError("boom")):
            self.assertFalse(db.publish(self.log, self.store, ev))
        return ev["id"]


class Keep(Base):
    def test_an_open_ask_is_kept_served_and_the_log_read_agrees(self):
        ask = self.ask()
        self.refold()
        self.assertEqual((list(self.fold.asks), [row["id"] for row in self.store.desk]), ([ask], [ask]))
        self.assertEqual((self.tally["oracle_compared"], self.tally["oracle_nonzero"], self.tally["oracle_mismatched"],
                          self.tally["oracle_errors"]), (1, 1, 0, 0))
        self.assertEqual((self.tally["retained_asks"], self.tally["retained_answers"], self.tally["retained_not_shown"]), (1, 0, 0))
        self.agree()

    def test_jakes_answer_to_every_item_drops_the_ask(self):
        ask = self.ask()
        self.refold()
        self.answer(ask)
        self.refold()
        self.assertEqual((self.fold.asks, self.fold.answers, self.fold.tags, self.store.desk), ({}, {}, {}, []))
        self.assertEqual(self.tally["retained_asks"], 0)
        self.agree()

    def test_a_partial_answer_keeps_the_ask_and_the_answer(self):
        ask = self.ask(TWO)
        done = self.answer(ask, tag="D1")
        self.refold()
        self.assertEqual(([a["id"] for a in self.fold.answers[ask]], self.fold.tags[ask]), ([done], ("D1", "D2")))
        self.assertEqual([it["tag"] for row in self.store.desk for it in row["items"] if it["state"] == "open"], ["D2"])
        self.assertEqual(self.tally["retained_answers"], 1)
        self.agree()
        self.answer(ask, tag="D2")
        self.refold()
        self.assertEqual(self.fold.asks, {})
        self.agree()

    def test_an_unparsed_ask_has_an_X_row_and_an_untagged_answer_closes_it(self):
        ask = self.ask("no item here at all")
        self.refold()
        self.assertEqual(self.fold.tags[ask], ("X",))
        self.assertEqual([it["tag"] for it in self.store.desk[0]["items"]], ["X"])
        self.answer(ask, tag=None)
        self.refold()
        self.assertEqual(self.fold.asks, {})
        self.agree()

    def test_a_candidate_line_that_is_not_an_item_adds_the_X_row_beside_the_items(self):
        ask = self.ask("- D1: fine\n## Decisions\n- not an item")
        self.assertEqual(self.fold.tags[ask], ("D1", "X"))
        self.answer(ask, tag="D1")
        self.assertIn(ask, self.fold.asks)                      # X is still open: one item's answer does not drop it
        self.answer(ask, tag="X")
        self.assertNotIn(ask, self.fold.asks)

    def test_an_ask_not_to_jake_and_an_answer_to_an_unknown_ask_are_ignored(self):
        self.ask(to=("c2",))
        self.answer("room:99999")
        self.assertEqual((self.fold.asks, self.fold.answers), ({}, {}))
        gone = self.ask()
        self.answer(gone)
        self.answer(gone, tag="D1")                             # a second answer to an ask that already left
        self.assertEqual(self.fold.asks, {})

    def test_asks_in_two_arcs_and_arc_null_are_one_set_numbered_together(self):
        self.ask("- D1: a", arc=ARC)
        self.ask("- D2: b", arc=OTHER)
        self.ask("- D3: c", arc=None)
        self.refold()
        self.assertEqual(len(self.store.desk), 3)
        self.assertEqual(deskfold.outputs(*self.fold.pair())["tops"], {"D": 3, "A": 0})
        self.assertEqual(sorted(map(str, deskfold.outputs(*self.fold.pair())["wait"])), sorted(["None", ARC, OTHER]))
        self.agree()


class Closers(Base):
    def test_every_irrevocable_closer_drops_the_ask_whoever_wrote_it(self):
        for name, who, meta in (("withdrawn", "c3", {"disposition": "withdrawn"}), ("administrative", "c3", {"administrative": True}),
                                ("import", "c3", {"source_file": f"{ARC}/f.md"}), ("jake", "jake", {})):
            with self.subTest(name):
                ask = self.ask()
                self.assertIn(ask, self.fold.asks)
                self.answer(ask, frm=who, meta=meta)
                self.assertNotIn(ask, self.fold.asks)

    def test_a_stranger_answer_is_kept_and_closes_nothing(self):
        ask = self.ask()
        self.answer(ask, frm="c3")
        self.refold()
        self.assertEqual(len(self.fold.answers[ask]), 1)
        self.assertEqual(len(self.store.desk), 1)
        self.agree()

    def test_an_addressed_chairs_answer_hides_the_ask_but_the_fold_still_holds_it(self):
        ask = self.ask(to=("jake", "c2"))
        self.answer(ask, frm="c2")
        self.refold()
        self.assertEqual((self.store.desk, list(self.fold.asks)), ([], [ask]))
        self.assertEqual((self.tally["retained_asks"], self.tally["retained_not_shown"]), (1, 1))
        self.agree()

    def test_a_role_change_reopens_an_item_and_the_fold_follows_it_both_ways(self):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(seat("ENG")))
        ask = self.ask(to=("jake", "@DESK"))
        self.answer(ask, frm="d1")
        self.refold()
        self.assertEqual(len(self.store.desk), 1)               # d1 holds no DESK: its answer hides nothing
        roomconfig.freeze(seat("ENG", "DESK"))
        self.refold()
        self.assertEqual(self.store.desk, [])                   # now it closes: the fold and the log read both say so
        self.agree()
        roomconfig.freeze(seat("ENG"))
        self.refold()
        self.assertEqual(len(self.store.desk), 1)               # and a later change reopens it: the fold kept the answer
        self.agree()


class Shape(Base):
    def test_a_republish_under_the_desk_key_raises_and_changes_nothing(self):
        self.ask()
        ev = next(iter(self.fold.asks.values()))
        with self.assertRaises(StoreError):
            self.store.upsert_event(dict(ev, body="- D1: edited"))
        self.assertEqual(next(iter(self.fold.asks.values()))["body"], "- D1: pick one")

    def test_a_replay_seeds_the_same_fold_as_the_live_feed(self):
        keep, partial = self.ask(), self.ask(TWO)
        self.answer(partial, tag="D1")
        self.answer(self.ask(), frm="jake")
        self.answer(keep, frm="c3")
        fresh = Store()
        eviction.register(fresh, self.log)
        db.replay(self.log, fresh)
        eviction.settle(fresh)
        seeded = fresh.eager("desk")
        shape = lambda f: ({k: v["id"] for k, v in f.asks.items()}, {k: [a["id"] for a in v] for k, v in f.answers.items()}, f.tags)
        self.assertEqual(shape(seeded), shape(self.fold))
        self.assertEqual(sorted(shape(seeded)[0]), sorted([keep, partial]))


class Oracle(Base):
    def test_the_log_cross_check_runs_once_per_window_and_agrees(self):
        self.ask()
        self.refold()
        self.ask("- D2: later")
        self.refold()
        self.assertEqual(self.tally["oracle_compared"], 1)
        with mock.patch.object(deskfold, "ORACLE_S", 0):
            self.ask("- D3: later still")
            self.refold()
        self.assertEqual((self.tally["oracle_compared"], self.tally["oracle_mismatched"]), (2, 0))

    def test_a_log_that_disagrees_is_counted_under_its_own_prefix_and_named(self):
        self.ask("- D1: SECRETBODY")
        with mock.patch.object(self.log, "jake_asks_all", return_value=([], {})):
            self.refold()
        self.assertEqual((self.tally["oracle_mismatched"], self.tally["oracle_compared"]), (1, 1))
        self.assertIn("oracle_rows", self.tally["readers"])
        self.assertIn("the log's", self.store.errors["desk_fold"]["detail"])
        self.assertNotIn("SECRETBODY", self.store.errors["desk_fold"]["detail"])
        self.assertEqual(len(self.store.desk), 1, "the Desk still serves the ask")

    def test_a_log_error_is_an_error_never_agreement_and_the_desk_still_publishes(self):
        ask = self.ask()
        with mock.patch.object(self.log, "jake_asks_all", side_effect=RuntimeError("SECRETBODY")):
            self.refold()
        self.assertEqual((self.tally["oracle_errors"], self.tally["oracle_compared"]), (1, 0))
        self.assertEqual(self.store.errors["desk_fold"]["detail"], "log cross-check failed: RuntimeError")
        self.assertEqual([row["id"] for row in self.store.desk], [ask])

    def test_the_first_named_error_stands(self):
        self.ask()
        self.store.set_error("desk_fold", "early answer dropped")
        with mock.patch.object(self.log, "jake_asks_all", side_effect=RuntimeError("x")):
            self.refold()
        self.assertEqual(self.store.errors["desk_fold"]["detail"], "early answer dropped")
        self.assertEqual(self.tally["oracle_errors"], 1)

    def test_a_desk_event_during_the_log_read_is_oracle_inconclusive(self):
        self.ask()
        real = self.log.jake_asks_all

        def read_then_write():
            out = real()
            self.ask("- D9: during")
            return out
        with mock.patch.object(self.log, "jake_asks_all", read_then_write):
            self.refold()
        self.assertEqual((self.tally["oracle_inconclusive"], self.tally["oracle_compared"], self.tally["oracle_mismatched"]), (1, 0, 0))
        self.assertNotIn("desk_fold", self.store.errors)

    def test_a_config_change_during_the_log_read_is_oracle_inconclusive(self):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(seat("ENG")))
        self.ask()
        real = self.log.jake_asks_all

        def read_then_freeze():
            out = real()
            roomconfig.freeze(seat("ENG", "DESK"))
            return out
        with mock.patch.object(self.log, "jake_asks_all", read_then_freeze):
            self.refold()
        self.assertEqual((self.tally["oracle_inconclusive"], self.tally["oracle_compared"], self.tally["oracle_mismatched"]), (1, 0, 0))

    def test_a_row_the_log_holds_that_the_store_has_not_published_is_inconclusive_never_a_mismatch(self):
        self.ask()
        self.refold()
        self.unpublished("- D2: committed, not yet published")
        self.log.pending.clear()                                # the window before the publish is noted: only `known` can tell
        self.cross()
        self.assertEqual((self.tally["oracle_inconclusive"], self.tally["oracle_mismatched"], self.tally["oracle_compared"]), (1, 0, 1))

    def test_an_answer_the_log_holds_that_the_store_has_not_published_is_inconclusive_too(self):
        ask = self.ask()
        self.refold()
        late = self.log.transact(lambda tx: tx.event(frm="jake", to=["c1"], kind="answer", arc=ARC, body="ok", refs=[ask],
                                                     meta={"disposition": "done", "tag": "D1"}))
        self.assertEqual(self.store.known(late["id"]), False)
        self.cross()
        self.assertEqual((self.tally["oracle_inconclusive"], self.tally["oracle_mismatched"]), (1, 0))

    def test_a_publish_pending_skips_the_pass_and_leaves_the_window_unstamped(self):
        self.ask()
        self.log.pending.add(10 ** 6)
        self.addCleanup(self.log.pending.clear)
        self.refold()
        self.assertEqual((self.tally["oracle_compared"], self.tally["oracle_inconclusive"], self.fold.oracle_at), (0, 0, None))
        self.log.pending.clear()
        self.cross()
        self.assertEqual(self.tally["oracle_compared"], 1)

    def test_the_log_read_never_waits_on_the_writer_lock(self):
        self.ask("- D1: a", arc=None)
        out = []
        with self.log._lock:
            reader = threading.Thread(target=lambda: out.append(self.log.jake_asks_all()))
            reader.start()
            reader.join(10)
            done = not reader.is_alive()
        reader.join()
        self.assertTrue(done)
        self.assertEqual(([e["arc"] for e in out[0][0]], out[0][1]), ([None], {}))

    def test_no_log_runs_no_cross_check_and_the_desk_still_publishes(self):
        gate = gates.DeskGate(self.store)
        self.ask()
        gate.run()
        self.assertEqual((self.tally["oracle_compared"], self.tally["oracle_inconclusive"], len(self.store.desk)), (0, 0, 1))

    def test_a_check_that_raises_is_counted_named_and_the_desk_still_publishes(self):
        self.ask()
        with mock.patch.object(deskfold, "check", side_effect=RuntimeError("boom")):
            self.refold()
        self.assertEqual((self.tally["errors"], len(self.store.desk)), (1, 1))
        self.assertIn("RuntimeError", self.store.errors["desk_fold"]["detail"])

    def test_a_pass_that_does_not_refold_does_not_run_the_check(self):
        self.ask()
        self.refold()
        with mock.patch.object(deskfold, "check", side_effect=AssertionError("no check expected")):
            self.assertFalse(self.gate.run())

    def test_no_fold_registered_serves_the_open_set_without_it_and_names_the_error(self):
        ask = self.ask()
        with mock.patch.object(self.store, "eager", return_value=None):
            self.refold()
        self.assertEqual(([row["id"] for row in self.store.desk], self.tally["errors"]), ([ask], 1))
        self.assertIn("no desk fold", self.store.errors["desk_fold"]["detail"])

    def test_the_state_snapshot_carries_the_tally(self):
        self.ask()
        self.refold()
        got = self.store.state()["desk_fold"]
        self.assertEqual((got["oracle_compared"], got["retained_asks"]), (1, 1))
        self.assertIsNot(got["readers"], self.tally["readers"])
        self.assertFalse({"compared", "nonzero", "mismatched", "inconclusive", "nonempty_pager", "nonempty_export"} & set(got),
                         "the hot-read parity counters are gone")


class LogRead(Base):
    """jake_asks_all: one read transaction, so the two SELECTs share a snapshot (P55-10 e1)."""
    class Spy:
        """The read connection, running `before_answers` just ahead of the answers SELECT, or raising there."""
        def __init__(self, conn, before_answers=None, fail=False):
            self.conn, self.before_answers, self.fail = conn, before_answers, fail

        @property
        def in_transaction(self):
            return self.conn.in_transaction

        def execute(self, sql, *args):
            if "answer_refs" in sql:
                if self.before_answers:
                    self.before_answers()
                if self.fail:
                    raise RuntimeError("mid-read")
            return self.conn.execute(sql, *args)

    def spy(self, **kw):
        return mock.patch.object(self.log, "_read_conn", self.Spy(self.log._read_conn, **kw))

    def test_a_commit_between_the_two_selects_is_in_neither_part_of_the_pair(self):
        ask = self.ask()
        with self.spy(before_answers=lambda: self.answer(ask)):
            asks, answers = self.log.jake_asks_all()
        self.assertEqual(([e["id"] for e in asks], answers), ([ask], {}), "the late answer is not in this snapshot")
        asks, answers = self.log.jake_asks_all()
        self.assertEqual([e["id"] for e in answers[ask]], [self.log.answers_of(ask)[0]["id"]], "and the next read has it")

    def test_a_raise_mid_read_closes_the_transaction_and_the_next_read_sees_a_later_commit(self):
        self.ask()
        with self.spy(fail=True), self.assertRaises(RuntimeError):
            self.log.jake_asks_all()
        self.assertFalse(self.log._read_conn.in_transaction)
        later = self.ask("- D2: after the raise")
        self.assertEqual([e["id"] for e in self.log.jake_asks_all()[0]][-1], later)


class Counters(Base):
    """The cross-check's stable nonempty samples (tops, wait), mismatches kept apart."""
    KEYS = ("oracle_nonempty_tops", "oracle_nonempty_wait")

    def counts(self):
        return tuple(self.tally[k] for k in self.KEYS)

    def lose(self, ask):
        """The fold forgets `ask` while the log still has it: a deliberate disagreement."""
        for held in (self.fold.asks, self.fold.answers, self.fold.tags):
            held.pop(ask, None)

    def test_the_counters_exist_and_start_at_zero_in_the_tally_and_the_state_snapshot(self):
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(tuple(self.store.state()["desk_fold"][k] for k in self.KEYS), (0, 0))

    def test_an_empty_desk_compares_and_counts_nothing_nonempty(self):
        self.refold()
        self.assertEqual((self.tally["oracle_nonzero"], self.tally["oracle_compared"]), (0, 1))
        self.assertEqual(self.counts(), (0, 0))

    def test_a_nonempty_desk_counts_tops_and_wait_once(self):
        self.ask("- D1: a")
        self.refold()
        self.assertEqual((self.tally["oracle_nonzero"], self.counts()), (1, (1, 1)))

    def test_an_unparsed_ask_has_a_wait_list_but_no_top(self):
        self.ask("no item here at all")                         # the X row: no D or A number to top
        self.refold()
        self.assertEqual((self.tally["oracle_nonzero"], self.counts()), (1, (0, 1)))

    def test_a_mismatch_is_counted_apart_and_the_nonempty_sample_still_counts(self):
        self.lose(self.ask("- D1: a"))
        self.refold()
        self.assertEqual((self.tally["oracle_mismatched"], self.counts()), (1, (1, 1)))
        self.assertTrue({"oracle_rows", "oracle_tops", "oracle_wait"} <= set(self.tally["readers"]), self.tally["readers"])

    def test_an_inconclusive_cross_check_leaves_the_counters_alone(self):
        self.ask("- D1: a")
        self.log.pending.add(10 ** 6)
        self.addCleanup(self.log.pending.clear)
        self.refold()
        self.assertEqual((self.tally["oracle_compared"], self.counts()), (0, (0, 0)))


class Hidden(Base):
    """An ask the Desk hides (a push approval) is kept for the pager's candidates() and appears in no Desk row."""
    def test_a_push_approval_is_a_candidate_only_and_in_log_order(self):
        first = self.ask()
        push = self.ask("- A1: push it", meta={"push_approval": True})
        last = self.ask("- D2: later")
        self.refold()
        self.assertEqual([ev["id"] for ev in self.fold.candidates()], [first, push, last])
        self.assertEqual([ev["id"] for ev in self.fold.pair()[0]], [first, last])
        self.assertEqual([row["id"] for row in self.store.desk], [first, last])
        self.assertEqual(deskfold.outputs(*self.fold.pair())["tops"], {"D": 2, "A": 0})
        self.agree()

    def test_a_hidden_asks_answers_stay_out_of_pair_and_jake_closes_it(self):
        push = self.ask("- A1: push it\n- A2: and that", meta={"push_approval": True})
        self.answer(push, tag="A1")
        self.assertEqual(self.fold.pair(), ([], {}))
        self.assertIn(push, self.fold.asks)
        self.answer(push, tag="A2")
        self.assertEqual(self.fold.candidates(), [])


class EarlyAnswer(Base):
    """An ask whose publish failed can be answered before db.catch_up delivers it."""
    def arrive(self):
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.refold()

    def open_tags(self):
        return [it["tag"] for row in self.store.desk for it in row["items"] if it["state"] == "open"]

    def test_an_answer_that_beats_its_ask_is_held_and_judged_when_the_ask_arrives(self):
        ask = self.unpublished()
        self.answer(ask, tag="D1")
        self.assertEqual((self.fold.asks, len(self.fold.early[ask])), ({}, 1))
        self.arrive()
        self.assertEqual((len(self.fold.answers[ask]), self.fold.early, self.open_tags()), (1, {}, ["D2"]))
        self.agree()

    def test_early_answers_that_close_every_item_never_keep_the_ask(self):
        ask = self.unpublished()
        self.answer(ask, tag="D1")
        self.answer(ask, tag="D2")
        self.arrive()
        self.assertEqual((self.fold.asks, self.fold.early, self.store.desk), ({}, {}, []))
        self.agree()

    def test_red_control_a_fold_that_drops_the_early_answer_keeps_the_ask_open_against_the_log(self):
        ask = self.unpublished()
        with mock.patch.object(self.store, "known", return_value=True):     # the fold before F-d: the answer is dropped
            self.answer(ask, tag="D1")
            self.answer(ask, tag="D2")
        self.arrive()                                                       # its refold runs the first cross-check
        self.assertEqual((list(self.fold.asks), self.tally["oracle_mismatched"]), ([ask], 1))

    def test_a_role_dependent_early_answer_is_kept_and_judged_by_the_live_roles(self):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(seat("ENG")))
        ask = self.unpublished("- D1: pick", to=("jake", "@DESK"))
        self.answer(ask, frm="d1")
        self.arrive()
        self.assertEqual(self.open_tags(), ["D1"])
        roomconfig.freeze(seat("ENG", "DESK"))
        self.refold()
        self.assertEqual(self.open_tags(), [])
        self.agree()

    def test_an_answer_to_an_ask_the_store_has_seen_is_never_held(self):
        self.answer(self.ask(to=("c2",)))
        gone = self.ask()
        self.answer(gone)
        self.answer(gone, tag="D1")
        self.answer("9de65bf9")                                     # a ref that is no room id
        self.assertEqual(self.fold.early, {})

    def test_past_the_bound_the_oldest_ref_is_dropped_counted_and_named(self):
        with mock.patch.object(deskfold, "EARLY_MAX", 2):
            for n in (900001, 900002, 900003):
                self.answer(f"room:{n}")
        self.assertEqual((list(self.fold.early), self.tally["early_dropped"]), (["room:900002", "room:900003"], 1))
        self.assertEqual(self.store.errors["desk_fold"]["detail"], "early answer dropped")

    def test_the_retained_counts_include_the_hidden_asks(self):
        push = self.ask("- A1: push it", meta={"push_approval": True})
        self.answer(push, frm="c3", tag="A1")                       # a stranger's: kept, closes nothing
        self.ask()
        self.refold()
        self.assertEqual((self.tally["retained_asks"], self.tally["retained_answers"], self.tally["retained_not_shown"]), (2, 1, 1))
        self.agree()

    def test_an_ask_that_is_not_to_jake_releases_the_answers_held_for_it(self):
        ask = self.unpublished(to=("c2",))
        self.answer(ask, tag="D1")
        self.assertEqual(len(self.fold.early[ask]), 1)
        self.arrive()
        self.assertEqual((self.fold.asks, self.fold.early), ({}, {}), "the ask is never kept, and nothing is left held for it")

    def test_a_late_published_answer_lands_in_rowid_order(self):
        ask = self.ask(TWO)
        first = self.log.transact(lambda tx: tx.event(frm="c3", to=["c1"], kind="answer", arc=ARC, body="a", refs=[ask],
                                                      meta={"disposition": "done", "tag": "D1"}))
        second = self.answer(ask, frm="c3", tag="D2")           # published first, though committed after
        db.publish(self.log, self.store, first)
        self.assertEqual([a["id"] for a in self.fold.answers[ask]], [first["id"], second])
        self.assertEqual([a["id"] for a in self.fold.answers[ask]], [a["id"] for a in self.log.answers_of(ask)], "the log's own order")

    def test_an_early_list_is_in_rowid_order_too(self):
        ask = self.unpublished()
        late = self.log.transact(lambda tx: tx.event(frm="c3", to=["c1"], kind="answer", arc=ARC, body="a", refs=[ask],
                                                     meta={"disposition": "done", "tag": "D1"}))
        second = self.answer(ask, frm="c3", tag="D2")
        db.publish(self.log, self.store, late)
        self.assertEqual([a["id"] for a in self.fold.early[ask]], [late["id"], second])


class OpenSet(Base):
    """desk.open_set: the fold, else the log's own read (Store.cold), else the hot events."""
    def setUp(self):
        super().setUp()
        self.store.cold = self.log

    def ids(self, got):
        return [ev["id"] for ev in got[0]]

    def test_the_fold_serves_while_no_error_is_named_and_the_log_when_one_is(self):
        ask = self.ask("- D3: open")
        self.fold.asks.clear()                                  # make the fold differ from the log on purpose
        self.assertEqual(self.ids(desk.open_set(self.store)), [], "the fold (empty) served it")
        self.store.set_error("desk_fold", "the fold's read differs from the log's: rows")
        self.assertEqual(self.ids(desk.open_set(self.store)), [ask], "a named error: the log served it")

    def test_no_fold_registered_reads_the_log(self):
        ask = self.ask("- D3: open")
        with mock.patch.object(self.store, "eager", return_value=None):
            self.assertEqual(self.ids(desk.open_set(self.store)), [ask])

    def test_with_no_cold_reader_the_hot_events_serve_it(self):
        ask = self.ask("- D3: open")
        self.store.cold = None
        self.fold.asks.clear()
        self.store.set_error("desk_fold", "named")
        self.assertEqual(self.ids(desk.open_set(self.store)), [ask])

    def test_an_ask_the_store_no_longer_holds_is_still_served_from_the_log(self):
        ask = self.ask("- D3: open")
        self.answer(ask, frm="c3", tag="D3")
        self.store.set_error("desk_fold", "named")
        del self.store.events[ask]                              # the hot set has lost the ask
        asks, answers = desk.open_set(self.store)
        self.assertEqual(([ev["id"] for ev in asks], len(answers[ask])), ([ask], 1))

    def test_a_sql_raise_reaches_the_reader_and_is_never_an_empty_desk(self):
        self.ask()
        self.store.set_error("desk_fold", "named")
        with mock.patch.object(self.log, "jake_asks_all", side_effect=RuntimeError("sql")):
            with self.assertRaises(RuntimeError):
                desk.open_set(self.store)
            with self.assertRaises(RuntimeError):
                desk.retag(self.store, ["D1: x"])

    def test_the_fold_set_holds_the_hidden_asks_and_only_the_asks_that_have_answers(self):
        shown = self.ask()
        push = self.ask("- A1: push it", meta={"push_approval": True})
        self.answer(push, frm="c3", tag="A1")
        asks, answers = desk.open_set(self.store)
        self.assertEqual(([ev["id"] for ev in asks], sorted(answers)), ([shown, push], [push]))

    def test_the_fold_set_is_a_copy(self):
        ask = self.ask()
        self.answer(ask, frm="c3")
        asks, answers = desk.open_set(self.store)
        asks.clear()
        answers[ask].clear()
        self.assertEqual((list(self.fold.asks), len(self.fold.answers[ask])), ([ask], 1))

    def test_the_fold_set_is_taken_under_the_store_lock(self):
        self.ask()
        owned = []
        real = self.fold.candidates
        self.fold.candidates = lambda: (owned.append(self.store.lock._is_owned()), real())[1]
        desk.open_set(self.store)
        self.assertEqual(owned, [True])


class Retag(Base):
    """desk.retag numbers from the Desk's open set: the fold while one is registered and no desk_fold error is named, else the log."""
    def setUp(self):
        super().setUp()
        self.store.cold = self.log

    def reference(self, items):
        """What the log alone says: the open tops of its own all-arc read, numbered above."""
        top, out = desk.open_tops(desk.desk_rows(*self.log.jake_asks_all())), []
        for item in items:
            top[item[0]] += 1
            out.append(f"{item[0]}{top[item[0]]}:{item.partition(':')[2]}")
        return out

    def both(self, *items):
        """retag's answer, which must equal the log's for the same Desk."""
        got = desk.retag(self.store, list(items))
        self.assertEqual(got, self.reference(items))
        return got

    def test_the_fold_numbers_when_no_error_is_named_and_the_log_when_one_is(self):
        self.ask("- D3: open")
        self.fold.asks.clear()                                  # make the fold differ from the log on purpose
        self.assertEqual(desk.retag(self.store, ["D1: x"]), ["D1: x"], "the fold (empty) numbered it")
        self.store.set_error("desk_fold", "the fold's read differs from the log's: rows")
        self.assertEqual(desk.retag(self.store, ["D1: x"]), ["D4: x"], "a named error: the log numbered it")

    def test_no_fold_registered_reads_the_log(self):
        self.ask("- D3: open")
        with mock.patch.object(self.store, "eager", return_value=None):
            self.assertEqual(desk.retag(self.store, ["D1: x"]), ["D4: x"])

    def test_ask_retag_answer_retag_follows_the_open_tags_and_agrees_with_the_log(self):
        first = self.both("D1: a", "A1: b")
        self.assertEqual(first, ["D1: a", "A1: b"])
        one = self.ask("- D1: a\n- A1: b")
        self.assertEqual(self.both("D1: c", "A1: d"), ["D2: c", "A2: d"])
        two = self.ask("- D2: c\n- A2: d")
        self.answer(one, tag="D1")
        self.answer(one, tag="A1")                              # the owner's, irrevocable: the first ask leaves
        self.assertNotIn(one, self.fold.asks)
        self.assertEqual(self.both("D1: e", "A1: f"), ["D3: e", "A3: f"], "the second ask still holds D2 and A2")
        self.answer(two, tag="D2")
        self.assertEqual(self.both("D1: g", "A1: h"), ["D1: g", "A3: h"], "D2 closed and freed its number, A2 is still open")
        self.refold()
        self.agree()

    def test_a_role_dependent_answer_moves_the_numbers_with_the_live_roles(self):
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(seat("ENG")))
        ask = self.ask("- D5: z", to=("jake", "@DESK"))
        self.answer(ask, frm="d1", tag="D5")
        self.assertEqual(self.both("D1: n"), ["D6: n"], "d1 holds no DESK: its answer closes nothing")
        roomconfig.freeze(seat("ENG", "DESK"))
        self.assertEqual(self.both("D1: n"), ["D1: n"], "now it closes the item")
        roomconfig.freeze(seat("ENG"))
        self.assertEqual(self.both("D1: n"), ["D6: n"], "and a later change reopens it: the fold kept the answer")


class SilenceWait(Base):
    """The silence alarm's owner wait reads the Desk's open set: the fold while one is registered and no desk_fold error is named, else the
    log; the fold-or-error choice and the events copy are taken under one store.lock."""
    def setUp(self):
        super().setUp()
        self.store.cold = self.log
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.RoomConfig(
            chairs={"oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC)})))
        patch = mock.patch.object(silence, "PATH", pathlib.Path(self._tmp.name) / "silence.json")      # never the real state/silence.json
        patch.start()
        self.addCleanup(patch.stop)

    def wake(self):
        """One pass an hour after the asks, with the OC reachable: the summary the alarm recorded."""
        s = silence.Silence(self.store, self.log, ARC, reachable=lambda c: True, seat_of=lambda c: "room chair",
                            turn_at=lambda c: None, now=lambda: time.time() + 3600)
        return s.pass_()

    def test_the_fold_gives_the_wait_when_no_error_is_named(self):
        self.ask("- D1: open")
        self.fold.asks.clear()                                  # make the fold differ from the log on purpose
        self.assertEqual(self.wake()["meta"]["jake_wait"], [], "the fold (empty) gave the wait")

    def test_a_named_desk_fold_error_moves_the_wait_to_the_log(self):
        ask = self.ask("- D1: open")
        self.fold.asks.clear()
        self.store.set_error("desk_fold", "the fold's read differs from the log's: rows")
        self.assertEqual(self.wake()["meta"]["jake_wait"], [f"{ask}:D1"], "the log gave it")

    def test_no_fold_registered_reads_the_log(self):
        ask = self.ask("- D1: open")
        with mock.patch.object(self.store, "eager", return_value=None):
            self.assertEqual(self.wake()["meta"]["jake_wait"], [f"{ask}:D1"])

    def test_the_fold_and_the_log_wait_agree_on_a_partly_answered_two_arc_desk(self):
        two = self.ask(TWO)
        self.ask("- D1: elsewhere", arc=OTHER)
        self.answer(two, tag="D1")
        self.ask("- A1: act", meta={"ask_type": "action"})
        for arc in (ARC, OTHER):
            self.assertEqual(silence.Silence._jake_wait(self.fold.pair(), arc), silence.Silence._jake_wait(self.log.jake_asks_all(), arc), arc)
        self.assertEqual(len(silence.Silence._jake_wait(self.fold.pair(), ARC)), 2, "D2 and A1 are open on the arc")

    def test_the_fold_choice_and_the_events_copy_share_one_lock_hold(self):
        self.ask("- D1: open")
        owned = []
        real = self.fold.candidates
        self.fold.candidates = lambda: (owned.append(self.store.lock._is_owned()), real())[1]
        real_eager = self.store.eager
        mine = lambda name: (owned.append(self.store.lock._is_owned()) if name == "desk" else None, real_eager(name))[1]
        with mock.patch.object(self.store, "eager", side_effect=mine):
            self.wake()
        self.assertEqual(owned, [True, True], "the registry read and the fold's candidates, both under store.lock")


if __name__ == "__main__":
    unittest.main()
