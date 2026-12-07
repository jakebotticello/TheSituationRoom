"""P42-3 one-shot planner: unowned threads only, every doubt left and counted, nothing cleared while a room is missing.

    python -m unittest room.tests.test_codex_oneshot
"""
import os
import unittest
from unittest import mock

from room import codex_oneshot as oneshot

NOW = 1_800_000_000
D = 86400
BASE = os.path.abspath(os.path.join(os.sep, "tsar-test"))
HOME_T, PROJ_T = os.path.join(BASE, "home-tsar"), os.path.join(BASE, "proj-tsar")
HOME_J, PROJ_J = os.path.join(BASE, "home-kestrel"), os.path.join(BASE, "proj-kestrel")
OUT = os.path.join(BASE, "desktop")
REG = {"tsar": {"project_dir": PROJ_T, "room_home": HOME_T}, "kestrel": {"project_dir": PROJ_J, "room_home": HOME_J}}


def inv(ids=(), roots=(), complete=True):
    return {"complete": complete, "ids": list(ids), "roots": list(roots)}


def row(tid, cwd=OUT, name="plain chat", age=40 * D, **extra):
    return dict({"id": tid, "cwd": cwd, "name": name, "updatedAt": NOW - age, "status": {"type": "notLoaded"}}, **extra)


class Planner(unittest.TestCase):
    def plan(self, rows, inventories=None, registry=REG):
        return oneshot.plan(rows, registry, inventories if inventories is not None else {"tsar": inv(), "kestrel": inv(), "steward": inv()}, NOW)

    def test_rule_a_takes_an_old_unowned_thread_and_rule_b_a_room_titled_one_over_a_day(self):
        out = self.plan([row("old"), row("seat", name="ENGI3-cx.g52.tsar", age=2 * D), row("boot", name="booted tsar x", age=2 * D),
                         row("plain", age=2 * D)])
        self.assertEqual((out["cleared"], dict(out["by_rule"])), (["old", "seat", "boot"], {"a": 1, "b": 2}))
        self.assertEqual(dict(out["left"]), {"no rule matches": 1})

    def test_under_24_hours_unknown_age_and_guests_are_never_taken(self):
        out = self.plan([row("fresh", age=D - 60), row("noage", updatedAt=None, createdAt=None), row("g", name="a guest room chat"),
                         row("g2", cwd=os.path.join(OUT, "guest-room"))])
        self.assertEqual((out["cleared"], dict(out["left"])), ([], {"updated within 24 h": 1, "unknown age": 1, "guest": 2}))

    def test_owned_threads_are_counted_per_room_and_never_taken(self):
        out = self.plan([row("t", cwd=os.path.join(PROJ_T, "x")), row("j", cwd=HOME_J), row("c", cwd=os.path.join(BASE, "ws-j", "w"))],
                        {"tsar": inv(), "kestrel": inv(roots=[os.path.join(BASE, "ws-j")]), "steward": inv()})
        self.assertEqual((out["cleared"], out["owned_remainder"]), ([], {"tsar": 1, "kestrel": 2}))

    def test_a_thread_a_room_holds_or_whose_parent_is_held_or_unreadable_is_left(self):
        out = self.plan([row("held"), row("kid", parentThreadId="held"), row("orphan", parentThreadId="gone"), row("free")],
                        {"tsar": inv(ids=["held"]), "kestrel": inv(), "steward": inv()})
        self.assertEqual((out["cleared"], out["left"]["held by a room or an ancestor is"]), (["free"], 3))

    def test_a_missing_or_incomplete_room_clears_nothing_but_shows_what_would_go(self):
        for invs in ({"tsar": inv(), "steward": inv()}, {"tsar": inv(), "kestrel": inv(complete=False), "steward": inv()},
                     {"tsar": inv(), "kestrel": {"complete": True}, "steward": inv()}):
            with self.subTest(invs=invs):
                out = self.plan([row("old")], invs)
                self.assertEqual((out["cleared"], out["would_archive"], out["incomplete"]), ([], ["old"], ["kestrel"]))

    def test_a_guest_room_needs_no_inventory(self):
        reg = dict(REG, guest_x={"project_dir": os.path.join(BASE, "g"), "room_home": os.path.join(BASE, "gh")})
        self.assertEqual(self.plan([row("old")], registry=reg)["cleared"], ["old"])

    def test_only_a_known_notloaded_thread_is_cleared(self):
        out = self.plan([row("run", status={"type": "active"}), row("none", status=None), row("bare", status="notLoaded"), row("ok")])
        self.assertEqual((out["cleared"], dict(out["left"])), (["bare", "ok"], {"status not notLoaded (running or unknown)": 2}))

    def test_the_steward_is_a_required_owner_and_its_roots_own_a_thread(self):
        full = {"tsar": inv(), "kestrel": inv()}
        out = self.plan([row("old")], full)
        self.assertEqual((out["cleared"], out["would_archive"], out["incomplete"]), ([], ["old"], ["steward"]))
        out = self.plan([row("s", cwd=os.path.join(OUT, "stew-ws", "w"))], dict(full, steward=inv(roots=[os.path.join(OUT, "stew-ws")])))
        self.assertEqual((out["cleared"], out["owned_remainder"]), ([], {"steward": 1}))

    def test_a_path_that_will_not_resolve_never_reads_as_unowned(self):
        def boom(path):                       # realpath on Windows swallows most bad input, so make it raise on a marker
            if "BOOM" in path:
                raise OSError("will not resolve")
            return path
        with mock.patch.object(oneshot.os.path, "realpath", boom):
            out = self.plan([row("bad", cwd=os.path.join(OUT, "BOOM")), row("ok")])
            self.assertEqual((out["cleared"], dict(out["left"])), (["ok"], {"cwd would not resolve": 1}))
            out = self.plan([row("ok")], {"tsar": inv(), "kestrel": inv(roots=[os.path.join(BASE, "BOOM")]), "steward": inv()})
            self.assertEqual((out["cleared"], out["would_archive"], out["incomplete"]), ([], ["ok"], ["kestrel"]))

    def test_a_stew_or_steward_title_is_never_taken(self):
        out = self.plan([row("a", name="STEW session"), row("b", name="the Steward room g59"), row("ok")])
        self.assertEqual((out["cleared"], dict(out["left"])), (["ok"], {"steward title": 2}))

    def test_only_a_real_updatedat_counts_as_the_age(self):
        out = self.plan([dict(row("c"), updatedAt=None, createdAt=NOW - 40 * D), row("ok")])
        self.assertEqual((out["cleared"], dict(out["left"])), (["ok"], {"unknown age": 1}))

    def test_a_row_with_no_id_or_cwd_is_left(self):
        out = self.plan([{"cwd": OUT, "updatedAt": NOW - 40 * D}, row("nocwd", cwd=None)])
        self.assertEqual((out["cleared"], dict(out["left"])), ([], {"no id": 1, "no cwd": 1}))

    def test_a_millisecond_stamp_reads_as_seconds(self):
        self.assertEqual(self.plan([row("ms", updatedAt=(NOW - 40 * D) * 1000)])["cleared"], ["ms"])


if __name__ == "__main__":
    unittest.main()
