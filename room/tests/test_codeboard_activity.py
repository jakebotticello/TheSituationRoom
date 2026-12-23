"""Presence and edit marks over the real board store, against a temporary database."""
import time
import unittest

from room import codeboard_activity, codeboard_model as model
from room.tests.test_codeboard_store import ENGI, OWNER, StoreCase, board, text


class ActivityCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.now = time.time()                       # edit marks are measured against the versions' real stamps
        self.activity = codeboard_activity.Activity(self.boards, clock=lambda: self.now)

    def on(self, call, args, ctx=ENGI):
        out = model.dispatch(self.activity.handlers(), ctx, call, args)
        self.assertEqual(model.check("ErrorBody" if "error" in out else model.CALLS[call]["result"], out), [], out)
        return out

    def listing(self, ctx=ENGI):
        return self.on("activity.list", {"boardId": "board-a"}, ctx)

    def marked(self):
        return [(m["blockId"], m["version"], m["actor"]["id"]) for m in self.listing()["edits"]]


class Presence(ActivityCase):
    def test_requests_expire_only_their_board_and_maintenance_reaps_abandoned_boards(self):
        self.create()
        self.activity.note(ENGI, "board-a", "board")
        self.activity.note(ENGI, "board-b", "board")
        self.now += codeboard_activity.EXPIRY_SECONDS
        self.assertEqual(self.listing()["activities"], [])
        self.assertNotIn((ENGI.arc, "board-a"), self.activity._present)
        self.assertIn((ENGI.arc, "board-b"), self.activity._present)
        self.activity.note(ENGI, "board-a", "map")
        self.assertIn((ENGI.arc, "board-b"), self.activity._present)
        self.activity.sweep()
        self.assertNotIn((ENGI.arc, "board-b"), self.activity._present)
        self.assertEqual([row["surface"] for row in self.listing()["activities"]], ["map"])

    def test_refresh_keeps_the_actor_live_when_older_presence_expires(self):
        self.create()
        self.activity.note(ENGI, "board-a", "board")
        self.activity.note(OWNER, "board-a", "board")
        self.now += 30
        self.activity.note(ENGI, "board-a", "map")
        self.now += 30
        self.activity.sweep()
        self.assertEqual([row["actor"] for row in self.listing()["activities"]], [ENGI.actor])

    def test_focus_is_shown_locks_nothing_and_expires(self):
        self.create()
        said = self.on("activity.focus", {"boardId": "board-a", "surface": "board", "blockId": "m1"})["activity"]
        self.assertEqual(self.listing(OWNER)["activities"], [said])
        self.assertEqual(self.mutate(1, [{"op": "update", "id": "m1", "set": {"text": "mine"}}], ctx=OWNER)["version"], 2)
        self.on("activity.focus", {"boardId": "board-a", "surface": "map"})
        self.assertEqual([a["surface"] for a in self.listing()["activities"]], ["map"])
        self.now += codeboard_activity.EXPIRY_SECONDS
        self.assertEqual(self.listing()["activities"], [])

    def test_focus_names_a_real_block_of_a_board_in_the_callers_arc(self):
        self.create()
        events = len(self.log.since(0))
        self.assertEqual(self.on("activity.focus", {"boardId": "board-a", "surface": "board", "blockId": "no"})["error"],
                         "not_found")
        elsewhere = model.Ctx("HARNESS_other", ENGI.actor)
        for call, args in (("activity.focus", {"boardId": "board-a", "surface": "board"}),
                           ("activity.list", {"boardId": "board-a"})):
            self.assertEqual(self.on(call, args, elsewhere)["error"], "not_found")
        self.on("activity.focus", {"boardId": "board-a", "surface": "board"})
        self.assertEqual(len(self.log.since(0)), events)             # presence is never a log event


class Edits(ActivityCase):
    def test_each_edited_block_is_marked_once_by_its_newest_edit(self):
        self.create(board(blocks=[text("m1"), text("m2")]))
        self.mutate(1, [{"op": "update", "id": "m1", "set": {"text": "one"}}])
        self.mutate(2, [{"op": "update", "id": "m1", "set": {"text": "two"}},
                        {"op": "insert", "block": text("m3")}], ctx=OWNER)
        self.assertEqual(self.marked(), [("m1", 3, "jake"), ("m3", 3, "jake")])
        self.now += codeboard_activity.EDIT_SECONDS + 60
        self.assertEqual(self.marked(), [])

    def test_a_block_spelled_like_the_board_is_marked_only_when_it_changed(self):
        self.create(board(blocks=[text("board-a"), text("m1")]))
        self.assertEqual(self.mutate(1, [{"op": "set_title", "title": "Renamed"}])["changed"], ["board-a"])
        self.assertEqual([m for m in self.marked() if m[1] > 1], [])
        self.assertEqual(self.mutate(2, [{"op": "update", "id": "board-a", "set": {"text": "edited"}}])["version"], 3)
        self.assertEqual(self.marked()[0], ("board-a", 3, "engi1"))


if __name__ == "__main__":
    unittest.main()
