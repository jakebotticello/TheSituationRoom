"""R2 (outside review 03, REV room:163019): the board and Desk passes fold only when their inputs moved, publish only a changed
output, and always agree with a fold of the whole log.

    python -m unittest room.tests.test_projection_gate
"""
import unittest
from unittest import mock

from room import board, desk, gates, roomconfig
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
        self.store.upsert_event(ask_ev(1))
        self.desk_gate.run()
        self.store.upsert_event(ask_ev(1, "- D1: pick one, edited"))
        self.assertTrue(self.desk_gate.run())
        self.assertEqual(self.store.desk[0]["items"][0]["text"], "pick one, edited")
        self.assertEqual(without_age(self.store.desk), without_age(self.full_desk()))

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

    def test_only_a_room_ask_or_answer_is_a_desk_input(self):
        say = {"id": "room:3", "arc": ARC, "from": "c1", "to": ["jake"], "kind": "say", "source": {"type": "room"}}
        relay = {"id": "relay:A/f.md", "arc": ARC, "kind": "ask", "source": {"type": "relay_file"}}
        for ev in (ask_ev(1), say, relay, board_ev(4, "c1#1")):
            self.store.upsert_event(ev)
        self.assertEqual([e["id"] for e in self.store.bucket(("desk",))], ["room:1"])


if __name__ == "__main__":
    unittest.main()
