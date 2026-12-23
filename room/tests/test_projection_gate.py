"""R2 (outside review 03, REV room:163019): the board and Desk passes fold only when their inputs moved, publish only a changed
output, and always agree with a fold of the whole log.

    python -m unittest room.tests.test_projection_gate
"""
import unittest
from unittest import mock

from room import board, desk, deskfold, gates, roomconfig
from room.store import Store

ARC = "T_arc"
ASK = "- D1: pick one\n  options: a | b"


def board_ev(i, key, lede="x", op="add", owner="c1"):
    return {"id": f"room:{i}", "arc": ARC, "from": owner, "to": ["room"], "kind": "system", "ts": "2026-10-02T00:00:00Z",
            "source": {"type": "room", "rowid": i},
            "meta": {"event": "board", "op": op, "key": key, "owner": owner, "project": ARC, "item": {"lede": lede}}}


def ask_ev(i, body=ASK):
    return {"id": f"room:{i}", "arc": ARC, "from": "c1", "to": ["jake"], "kind": "ask", "ts": "2026-10-02T00:00:00Z",
            "source": {"type": "room", "rowid": i}, "body": body, "meta": {"ask_type": "decision"}}


def answer_ev(i, ask_id):
    return {"id": f"room:{i}", "arc": ARC, "from": "jake", "to": ["c1"], "kind": "answer", "ts": "2026-10-02T00:01:00Z",
            "source": {"type": "room", "rowid": i}, "refs": [ask_id], "body": "ok",
            "meta": {"tag": "D1", "disposition": "answered"}}


def without_age(rows):
    return [{k: v for k, v in r.items() if k != "age_s"} for r in rows]


class Base(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.fold = self.store.register_fold("desk", ("desk",), deskfold.DeskFold)      # the room registers it before the gate (eviction.register)
        self.published = []
        real = self.store.publish
        self.store.publish = lambda name, data: (self.published.append(name), real(name, data))[1]
        self.board_gate, self.desk_gate = gates.BoardGate(self.store), gates.DeskGate(self.store)

    def count(self, name):
        return self.published.count(name)

    def full_board(self, roster=(), problems=None):
        return board.build_board(list(self.store.events.values()), roster, problems)

    def full_desk(self):
        return desk.build_desk(list(self.store.events.values()))[0]


class BoardGate(Base):
    def test_a_same_id_republish_refolds_in_seq_order_and_matches_the_full_fold(self):
        for ev in (board_ev(1, "c1#1", "first"), board_ev(2, "c1#2", "second")):
            self.store.upsert_event(ev)
        self.assertTrue(self.board_gate.run([], []))
        self.store.upsert_event(board_ev(1, "c1#1", "first, edited"))       # id 1 now has the newest seq
        self.assertTrue(self.board_gate.run([], []))
        self.assertEqual([e["id"] for e in board.events(self.store)], ["room:2", "room:1"])
        self.assertEqual(self.store.board, self.full_board())
        self.assertEqual({it["key"]: it["lede"] for b in self.store.board["boards"] for it in b["items"]},
                         {"c1#1": "first, edited", "c1#2": "second"})

    def test_an_unchanged_pass_neither_folds_nor_publishes(self):
        self.store.upsert_event(board_ev(1, "c1#1"))
        self.assertTrue(self.board_gate.run([], []))
        before = self.count("board")
        with mock.patch.object(board, "build_board", side_effect=AssertionError("no fold expected")):
            self.assertFalse(self.board_gate.run([], []))
        self.assertEqual(self.count("board"), before)

    def test_a_roster_only_live_change_refolds_and_publishes(self):
        self.store.upsert_event(board_ev(1, "c1#1"))
        self.board_gate.run([], [])
        self.assertFalse(self.store.board["boards"][0]["live"])
        roster = [{"chair": "c1", "session_id": "s1"}]
        before = self.count("board")
        self.assertTrue(self.board_gate.run(roster, []))
        self.assertTrue(self.store.board["boards"][0]["live"])
        self.assertEqual((self.store.board, self.count("board")), (self.full_board(roster), before + 1))
        self.assertFalse(self.board_gate.run([dict(r) for r in roster], []))            # the same set again

    def test_a_roster_row_that_only_changes_other_fields_does_not_refold(self):
        self.store.upsert_event(board_ev(1, "c1#1"))
        self.board_gate.run([{"chair": "c1", "session_id": "s1", "state": "idle"}], [])
        self.assertFalse(self.board_gate.run([{"chair": "c1", "session_id": "s1", "state": "busy"}], []))

    def test_an_import_problem_only_change_refolds_and_publishes(self):
        self.store.upsert_event(board_ev(1, "c1#1"))
        self.board_gate.run([], [])
        before = self.count("board")
        self.assertTrue(self.board_gate.run([], ["boards dir not found"]))
        self.assertEqual(self.store.board["error"], "boards dir not found")
        self.assertEqual((self.store.board, self.count("board")),
                         (self.full_board(problems=["boards dir not found"]), before + 1))


class DeskGate(Base):
    def test_an_age_only_change_stores_fresh_ages_but_publishes_nothing_and_mutates_nothing(self):
        self.store.upsert_event(ask_ev(1))
        with mock.patch.object(desk, "_age_s", return_value=10):
            self.assertTrue(self.desk_gate.run())
        handed_out, before = self.store.desk, self.count("desk")
        self.assertEqual((before, handed_out[0]["age_s"]), (1, 10))
        with mock.patch.object(desk, "_age_s", return_value=70):
            self.assertFalse(self.desk_gate.run())                                    # no new ask or answer: no fold
        self.assertEqual(self.count("desk"), before)
        self.assertEqual(self.store.desk[0]["age_s"], 70)                              # a state read has the fresh age
        self.assertEqual(handed_out[0]["age_s"], 10)                                   # the published rows are untouched
        self.assertIsNot(self.store.desk[0], handed_out[0])

    def test_an_answer_refolds_closes_the_item_and_publishes(self):
        self.store.upsert_event(ask_ev(1))
        self.desk_gate.run()
        self.store.upsert_event(answer_ev(2, "room:1"))
        before = self.count("desk")
        self.assertTrue(self.desk_gate.run())
        self.assertEqual((self.store.desk, self.count("desk")), ([], before + 1))
        self.assertEqual(without_age(self.store.desk), without_age(self.full_desk()))

    def test_a_same_id_republish_of_an_ask_refolds(self):
        """On a bare Store (no Desk fold): the room's events are append-only and the fold refuses a republish (StoreError), so only
        the gate's own revision rule is under test here."""
        bare = Store()
        gate = gates.DeskGate(bare)
        bare.upsert_event(ask_ev(1))
        gate.run()
        bare.upsert_event(ask_ev(1, "- D1: pick one, edited"))
        self.assertTrue(gate.run())
        self.assertEqual(bare.desk[0]["items"][0]["text"], "pick one, edited")
        self.assertEqual(without_age(bare.desk), without_age(desk.build_desk(list(bare.events.values()))[0]))

    def test_a_live_role_change_refolds_with_no_new_desk_event(self):
        """F1 (Fable on gates.py): closes() reads who holds a role NOW, and seatreg re-freezes the config live."""
        def seat(*roles):
            return roomconfig.RoomConfig(chairs={"d1": roomconfig.Chair("claude", roles=roles, arc=ARC)})
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(seat("ENG")))
        asked = dict(ask_ev(1), to=["jake", "@DESK"])
        self.store.upsert_event(asked)
        self.store.upsert_event(dict(answer_ev(2, "room:1"), **{"from": "d1"}))
        self.assertTrue(self.desk_gate.run())
        self.assertEqual(len(self.store.desk), 1)                                       # d1 holds no DESK: its answer hides nothing
        roomconfig.freeze(seat("ENG", "DESK"))
        self.assertTrue(self.desk_gate.run())                                           # no ask or answer moved, the holder did
        self.assertEqual(self.store.desk, [])
        self.assertFalse(self.desk_gate.run())                                          # and an unchanged config does not refold

    # ---- e1: the rows are the Desk's open set (the fold, else the log, else the hot events); the cross-check runs beside them.
    def lose_ask(self, ask_id):
        """The fold forgets an ask the hot bucket still has: a deliberate disagreement."""
        for held in (self.fold.asks, self.fold.answers, self.fold.tags):
            held.pop(ask_id, None)

    def test_the_served_rows_are_the_folds_and_the_check_is_told_how_many(self):
        self.store.upsert_event(ask_ev(1))
        real, seen = deskfold.check, []

        def spy(*args):
            seen.append(args)
            return real(*args)
        with mock.patch.object(deskfold, "check", spy), mock.patch.object(desk, "_age_s", return_value=10):
            self.assertTrue(self.desk_gate.run())
        self.assertEqual(len(seen), 1)
        self.assertEqual((seen[0][0], seen[0][1], seen[0][4]), (self.store, None, 1))
        self.assertEqual(self.store.desk, [dict(row, age_s=10) for row in desk.desk_rows(*self.fold.pair())])
        self.assertEqual(without_age(self.store.desk), without_age(self.full_desk()))

    def test_the_gate_serves_the_fold_not_the_hot_bucket(self):
        self.store.upsert_event(ask_ev(1))
        self.lose_ask("room:1")                                                          # the fold and the hot bucket now differ
        self.assertTrue(self.desk_gate.run())
        self.assertEqual(self.store.desk, [])                                            # the fold's rows

    def test_a_named_desk_fold_error_moves_the_gate_to_the_events_a_store_without_a_log_holds(self):
        self.store.upsert_event(ask_ev(1))
        self.lose_ask("room:1")
        self.store.set_error("desk_fold", "named")
        self.assertTrue(self.desk_gate.run())
        self.assertEqual([row["id"] for row in self.store.desk], ["room:1"])              # the ask is still on the owner's Desk

    def test_a_check_that_raised_is_named_counted_and_the_rows_are_still_served(self):
        self.store.upsert_event(ask_ev(1))
        with mock.patch.object(deskfold, "check", side_effect=RuntimeError("boom")):
            self.desk_gate.run()
        self.assertEqual([row["id"] for row in self.store.desk], ["room:1"])
        self.assertEqual(self.store.desk_fold["errors"], 1)
        self.assertEqual(self.store.errors["desk_fold"]["detail"], "cross-check: RuntimeError: boom")

    def test_an_error_the_check_names_this_pass_serves_the_log_at_once_with_no_new_desk_event(self):
        self.store.upsert_event(ask_ev(1))
        self.lose_ask("room:1")                                                          # the fold omits an ask the log holds

        def names(store, *_):
            store.set_error("desk_fold", "mismatch")                                     # naming moves neither the revision nor the config
        with mock.patch.object(deskfold, "check", side_effect=names):
            self.assertTrue(self.desk_gate.run())
        self.assertEqual([row["id"] for row in self.store.desk], ["room:1"])              # served in the same pass
        self.assertFalse(self.desk_gate.run())                                           # and the next pass keeps it, no refold
        self.assertEqual([row["id"] for row in self.store.desk], ["room:1"])

    def test_no_registered_fold_serves_the_open_set_without_it_and_names_the_error(self):
        bare = Store()
        gate = gates.DeskGate(bare)
        bare.upsert_event(ask_ev(1))
        self.assertTrue(gate.run())
        self.assertEqual([row["id"] for row in bare.desk], ["room:1"])
        self.assertEqual(bare.desk_fold["errors"], 1)
        self.assertIn("no desk fold", bare.errors["desk_fold"]["detail"])

    def test_asks_in_two_arcs_and_arc_null_with_every_kind_of_answer_serve_what_the_hot_read_serves(self):
        def put(i, body, arc):
            self.store.upsert_event(dict(ask_ev(i, body), arc=arc))
        put(1, "- D1: kept in the arc", ARC)
        put(2, "- D2: other arc", "Other_arc")
        put(3, "- D3: no arc", None)
        put(4, "- D4: closed by the owner", ARC)
        put(5, "- D5: closed by an import", ARC)
        put(6, "- D6: a stranger answers", ARC)
        self.store.upsert_event(dict(answer_ev(7, "room:4"), meta={"tag": "D4", "disposition": "answered"}))
        self.store.upsert_event(dict(answer_ev(8, "room:5"), **{"from": "c9"},
                                     meta={"tag": "D5", "disposition": "done", "source_file": f"{ARC}/f.md"}))
        self.store.upsert_event(dict(answer_ev(9, "room:6"), **{"from": "stranger"}, meta={"tag": "D6", "disposition": "done"}))
        self.assertTrue(self.desk_gate.run())
        self.assertEqual([row["id"] for row in self.store.desk], ["room:1", "room:2", "room:3", "room:6"])
        self.assertEqual(without_age(self.store.desk), without_age(self.full_desk()))

    def test_only_a_room_ask_or_answer_is_a_desk_input(self):
        say = {"id": "room:3", "arc": ARC, "from": "c1", "to": ["jake"], "kind": "say", "source": {"type": "room"}}
        relay = {"id": "relay:A/f.md", "arc": ARC, "kind": "ask", "source": {"type": "relay_file"}}
        for ev in (ask_ev(1), say, relay, board_ev(4, "c1#1")):
            self.store.upsert_event(ev)
        self.assertEqual([e["id"] for e in self.store.bucket(("desk",))], ["room:1"])


if __name__ == "__main__":
    unittest.main()
