"""The Desk numbers a decision ask to the owner on its own count (owner room:1220942, revw3 conditional PLAN YES room:1221311):
each item keeps its letter, text, options and order and takes the next number above the highest OPEN tag of that
letter, an approval ask keeps the tags its caller wrote, and the ask's return echoes the tags it stored.

    python -m unittest room.tests.test_desk_tags
"""
import threading
import time
import unittest
from unittest.mock import patch

from room import desk, mcp, writes
from room.desk import APPROVAL, build_desk, parse_ask
from room.tests import test_desk, test_guest_full


def open_tags(store):
    return [(row["ask"], [it["tag"] for it in row["items"] if it["state"] == "open"])
            for row in build_desk(list(store.events.values()))[0]]


class ChairAsks(test_desk.Base):
    def ask(self, *items, to="jake", chair="c1"):
        return self.call("ask", {"to": to, "items": list(items)}, chair=chair)["structuredContent"]

    def stored(self, out):
        return [(it["tag"], it["text"], it["options"]) for it in parse_ask(self.store.events[out["id"]]["body"])[0]]

    def test_each_ask_takes_the_next_number_and_the_return_echoes_what_was_stored(self):
        first, second, third = self.ask("D1: a"), self.ask("D1: b"), self.ask("D1: c")
        self.assertEqual([first["tags"], second["tags"], third["tags"]], [["D1"], ["D2"], ["D3"]])
        self.assertEqual([self.stored(o)[0][0] for o in (first, second, third)], ["D1", "D2", "D3"])
        self.assertEqual(self.store.events[third["id"]]["body"], "- D3: c")

    def test_a_mixed_batch_numbers_each_letter_apart_and_keeps_text_options_and_order(self):
        self.ask("D1: a", "A1: x")
        out = self.ask("A1: y", "D1: b\n  options: yes | no", "D2: c", "A2: z")
        self.assertEqual(out["tags"], ["A2", "D2", "D3", "A3"])
        self.assertEqual(self.stored(out), [("A2", "y", []), ("D2", "b", ["yes", "no"]), ("D3", "c", []), ("A3", "z", [])])
        self.assertEqual(out["items"], 4)

    def test_only_open_items_count_so_a_closed_one_frees_its_number(self):
        two = self.ask("D1: a", "D2: b")
        writes.desk_answer({"ask": two["id"], "answers": [{"tag": "D2", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(self.ask("D1: c")["tags"], ["D2"], "D1 is still open, D2 closed")
        writes.desk_answer({"ask": two["id"], "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(self.ask("D1: d")["tags"], ["D3"], "D1 closed, but the D2 just asked above is open")

    def test_an_empty_desk_starts_again_at_one(self):
        one = self.ask("D1: a")
        writes.desk_answer({"ask": one["id"], "answers": [{"tag": "D1", "disposition": "done"}]}, self.store, self.log)
        self.assertEqual(self.ask("D5: b")["tags"], ["D1"])

    def test_an_approval_ask_and_an_ask_to_a_chair_keep_the_tags_they_were_given(self):
        self.chairs.mint("c2")
        self.ask("D1: a")
        out = self.room._ask("c1", {"to": "jake", "items": ["D1: allow x"]}, ask_type=APPROVAL)
        self.assertEqual((out["tags"], self.stored(out)[0][0]), (["D1"], "D1"))
        to_chair = self.ask("D1: b", to="c2")
        self.assertEqual((to_chair["tags"], self.stored(to_chair)[0][0]), (["D1"], "D1"))
        self.assertEqual(self.ask("D1: c")["tags"], ["D2"], "the approval's D1 and the chair ask never moved the count")

    def test_asks_at_the_same_moment_never_take_the_same_tag(self):
        real = desk.retag

        def slow(store, items):         # widen the gap between reading the Desk and recording, as a busy room would
            out = real(store, items)
            time.sleep(0.03)
            return out

        got, errors = [], []

        def go(n):
            try:
                got.append(self.ask(f"D1: q{n}")["tags"][0])
            except Exception as e:      # noqa: BLE001 - reported below
                errors.append(e)

        with patch.object(mcp, "retag", slow):
            threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual((errors, sorted(got)), ([], [f"D{n}" for n in range(1, 7)]))
        self.assertEqual(len({t for _, tags in open_tags(self.store) for t in tags}), 6)


class GuestAsks(test_guest_full.GuestFull):
    def test_a_guest_ask_shares_the_count_with_a_chair_ask_and_echoes_its_tags(self):
        chair = self.chair("cc1", "ask", to="jake", items=["D1: from the chair"])["structuredContent"]
        guest = self.ok("ask", {"to": "jake", "items": ["D1: from the guest", "A1: and an action"]})
        self.assertEqual((chair["tags"], guest["tags"]), (["D1"], ["D2", "A1"]))
        self.assertEqual(self.store.events[guest["id"]]["body"], "- D2: from the guest\n- A1: and an action")
        self.assertEqual(self.ok("ask", {"to": "@OC", "items": ["D1: to a role"]})["tags"], ["D1"])

    def test_guest_and_chair_asks_at_the_same_moment_never_take_the_same_tag(self):
        real = desk.retag

        def slow(store, items):
            out = real(store, items)
            time.sleep(0.03)
            return out

        got = []

        def chair():
            got.append(self.chair("cc1", "ask", to="jake", items=["D1: c"])["structuredContent"]["tags"][0])

        def guest():
            got.append(self.ok("ask", {"to": "jake", "items": ["D1: g"]})["tags"][0])

        with patch.object(mcp, "retag", slow), patch("room.guest_room.retag", slow):
            threads = [threading.Thread(target=f) for f in (chair, guest, chair, guest)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual(sorted(got), ["D1", "D2", "D3", "D4"])


if __name__ == "__main__":
    unittest.main()
