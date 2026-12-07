"""The ledger_* room tools (orch#155): compact paged reads and versioned writes through the one OC gate, and the derived pass.

    python -m unittest room.tests.test_ledger_tools
"""
import threading
import types
import unittest
from unittest import mock

from room import db, ledger_tools, mcp, phases, roomconfig
from room.occupancy import Principal
from room.tests.test_phases import LedgerCase

OC = Principal("oc", 7, "current")
AUTH = ["room:1"]


def fields(n, name=None, acceptance=None):
    return {"name": name or f"Item {n}", "description": "d", "acceptance": f"{acceptance}{n}" if acceptance else f"requirement {n}",
            "board_keys": []}


class Base(LedgerCase):
    def setUp(self):
        super().setUp()
        self.imported()
        self.cut()

    def add(self, count, phase_id=16, **kw):
        """`count` new items in a phase through add_next; -> their ids."""
        ids = []
        for n in range(count):
            self.counter += 1
            ids.append(self.service.add_next("oc", 7, {"op": "add_item", "phase_id": phase_id, "request_id": f"add{self.counter}",
                                                       "expected_version": self.service.snapshot()["version"], "authority": AUTH,
                                                       "evidence": "walk", "fields": fields(n, **kw)})["item_id"])
        return ids


class Reads(Base):
    def test_open_pages_cover_every_open_row_once_with_counts_and_version(self):
        ids = self.add(30)
        first = ledger_tools.opened(self.service.read(), limit=15)
        second = ledger_tools.opened(self.service.read(), limit=15, after=first["next"])
        self.assertEqual((first["total"], first["shown"], second["shown"], second["next"]), (30, 15, 15, None))
        self.assertEqual([r["item_id"] for r in first["rows"] + second["rows"]], ids)
        self.assertEqual(first["counts"], {"open": 30, "checked": 2, "deferred": 1})
        self.assertEqual((first["version"], first["cursor"]), (self.service.snapshot()["version"], self.service.snapshot()["cursor"]))

    def test_a_changed_version_is_visible_between_pages_so_the_caller_can_restart(self):
        self.add(20)
        first = ledger_tools.opened(self.service.read(), limit=10)
        self.set_state("P16-9", "checked")
        second = ledger_tools.opened(self.service.read(), limit=10, after=first["next"])
        self.assertGreater(second["version"], first["version"])

    def test_rows_clip_by_utf8_bytes_and_the_full_text_is_in_ledger_item(self):
        name = "é" * 60                          # 120 bytes
        item_id = self.add(1, name=name, acceptance="ü" * 200)[0]
        row = ledger_tools.opened(self.service.read())["rows"][0]
        self.assertTrue(row["clipped"])
        self.assertLessEqual(len(row["name"].encode()), ledger_tools.NAME_B)
        self.assertLessEqual(len(row["acceptance"].encode()), ledger_tools.ACCEPT_B)
        self.assertTrue(row["name"].endswith("…"))
        full = ledger_tools.item(self.service.read(), item_id)
        self.assertEqual((full["name"], full["acceptance"]), (name, "ü" * 200 + "0"))

    def test_bad_cursors_limits_and_selectors_are_refused_by_name(self):
        data = self.service.read()
        for call, text in ((lambda: ledger_tools.opened(data, after="x"), "cursor"), (lambda: ledger_tools.opened(data, after="1:2:3"), "cursor"),
                           (lambda: ledger_tools.opened(data, limit=0), "limit"), (lambda: ledger_tools.opened(data, limit=51), "limit"),
                           (lambda: ledger_tools.opened(data, limit=True), "limit"), (lambda: ledger_tools.phase(data, 99), "unknown phase"),
                           (lambda: ledger_tools.phase(data, "12"), "phase requires"), (lambda: ledger_tools.item(data, "P99-1"), "unknown item"),
                           (lambda: ledger_tools.item(data, "nope"), "item id"), (lambda: ledger_tools.history(data, after=0), "after"),
                           (lambda: ledger_tools.history(data, limit=101), "limit")):
            with self.subTest(text=text), self.assertRaisesRegex(phases.PhaseError, text):
                call()

    def test_phase_view_filters_the_rows_and_reports_counts_and_passed(self):
        self.add(3)
        view = ledger_tools.phase(self.service.read(), 16)
        self.assertEqual((view["total"], view["counts"], view["passed"]), (4, {"open": 3, "checked": 1, "deferred": 0, "total": 4}, False))
        self.assertEqual(ledger_tools.phase(self.service.read(), 12)["passed"], True)
        self.assertEqual({r["phase"] for r in view["rows"]}, {16})

    def test_phase_lists_every_state_in_one_default_page_and_an_explicit_limit_still_pages(self):
        ids = self.add(20)                      # 21 rows in phase 16 with the imported checked one: more than the old default 15
        self.mutate("update", item_id=ids[0], set={"state": "deferred", "home": "later", "trigger": "when"},
                    expected_row_version=self.row_version(ids[0]))
        view = ledger_tools.phase(self.service.read(), 16)
        states = {r["item_id"]: r["state"] for r in view["rows"]}
        self.assertEqual((view["total"], view["shown"], view["next"], len(states)), (21, 21, None, 21))
        self.assertEqual((states[ids[0]], states["P16-8"], sorted(set(states.values()))), ("deferred", "checked", ["checked", "deferred", "open"]))
        self.assertEqual(view["counts"], {"open": 19, "checked": 1, "deferred": 1, "total": 21})
        first = ledger_tools.phase(self.service.read(), 16, limit=10)
        second = ledger_tools.phase(self.service.read(), 16, limit=10, after=first["next"])
        last = ledger_tools.phase(self.service.read(), 16, limit=10, after=second["next"])
        self.assertEqual((first["shown"], second["shown"], last["shown"], last["next"]), (10, 10, 1, None))
        self.assertEqual([r["item_id"] for r in first["rows"] + second["rows"] + last["rows"]], [r["item_id"] for r in view["rows"]])

    def test_history_filters_and_pages_by_pos(self):
        self.add(3)
        data = self.service.read()
        page = ledger_tools.history(data, phase_id=16, limit=2)
        self.assertEqual((page["shown"], page["total"]), (2, len(ledger_tools.history(data, phase_id=16, limit=100)["rows"])))
        rest = ledger_tools.history(data, phase_id=16, after=page["next"], limit=100)
        self.assertEqual([r["pos"] for r in page["rows"] + rest["rows"]],
                         [r["pos"] for r in ledger_tools.history(data, phase_id=16, limit=100)["rows"]])
        self.assertEqual({r["item"] for r in ledger_tools.history(data, item_id="P16-8")["rows"]}, {"P16-8"})

    def test_rulings_that_share_one_cursor_page_without_loss_or_repeat(self):
        data = self.service.read()
        shared = [r["cursor"] for r in data["history"]]
        self.assertGreater(len(shared) - len(set(shared)), 0, "the import fixture must put several rulings on one cursor")
        for kw in ({}, {"phase_id": 12}, {"phase_id": 16}):
            whole = ledger_tools.history(data, limit=100, **kw)["rows"]
            seen, after = [], None
            while True:
                page = ledger_tools.history(data, limit=1, after=after, **kw)
                seen += page["rows"]
                if page["next"] is None:
                    break
                after = page["next"]
            self.assertEqual([r["pos"] for r in seen], [r["pos"] for r in whole], kw)
            self.assertEqual(len({r["pos"] for r in seen}), len(seen))

    def test_a_hundred_item_phase_pages_under_the_wire_budget(self):
        self.add(100, name="n" * 90, acceptance="a" * 300)
        import json
        size = len(json.dumps(ledger_tools.opened(self.service.read())).encode())
        self.assertLess(size, 6000)

    def test_unhomed_pages_filtered_entries_by_key_and_names_a_failed_advisory(self):
        entry = lambda key, state, homes, landings: {"key": key, "state": state, "homes": homes, "landings": landings,
                                                       "attention": "", "board_refs": []}
        result = {"entries": [entry("a#1", "tobuild", [], []), entry("a#2", "tobuild", [{"x": 1}], []), entry("a#3", "built", [], []),
                              entry("a#4", "tobuild", [], []),
                              entry("b#1", "built", [], [{"id": "c1", "sha": "f" * 40}] * 5)],
                  "file_only": [{"id": "c9", "sha": "e" * 40}], "source": {"version": 3, "cursor": 9}, "window": None}
        board = ledger_tools.unhomed(result, "board", None, 1)
        self.assertEqual(([r["key"] for r in board["rows"]], board["total"], board["next"]), (["a#1"], 2, "a#1"))
        self.assertEqual([r["key"] for r in ledger_tools.unhomed(result, "board", "a#1", 5)["rows"]], ["a#4"])
        landings = ledger_tools.unhomed(result, "landings", None, 5)
        self.assertEqual([r["key"] for r in landings["rows"]], ["b#1", "file-only:c9"])
        self.assertEqual((landings["rows"][0]["landings"], landings["rows"][0]["more"]), (["c1@" + "f" * 12] * 3, 2))
        with self.assertRaisesRegex(phases.PhaseError, "unavailable: boom"):
            ledger_tools.unhomed({"error": "boom"}, "board", None, 5)
        with self.assertRaisesRegex(phases.PhaseError, "kind"):
            ledger_tools.unhomed(result, "x", None, 5)

    def test_a_landed_key_the_ledger_can_never_hold_is_listed_flagged_and_never_blocks(self):
        bad = "orch#180 P23-161 huddle turns"
        entry = lambda key: {"key": key, "state": "built", "homes": [], "landings": [{"id": "room:5", "sha": "a" * 40}],
                             "attention": "", "board_refs": []}
        result = {"entries": [entry("oc#1"), entry(bad)], "file_only": [], "source": {"version": 1, "cursor": 1}, "window": None}
        keyed, keyless, error = ledger_tools.pending(result)
        self.assertEqual(([r["key"] for r in keyed], [r["key"] for r in keyless], error), (["oc#1"], [bad], None))
        self.assertEqual((keyless[0]["keyless"], keyless[0]["landings"]), (True, ["room:5@" + "a" * 12]))
        out = ledger_tools.unhomed(result, "pending", None, 5)
        self.assertEqual((out["total"], out["blocking"]), (2, 1))


class Query(Base):
    def test_filters_combine_counts_cover_the_whole_set_and_pages_cover_it_once(self):
        ids = self.add(5)
        self.mutate("update", item_id=ids[0], set={"state": "deferred", "home": "later", "trigger": "when"}, expected_row_version=self.row_version(ids[0]))
        data = self.service.read()
        deferred = ledger_tools.query(data, {"state": "deferred", "fields": ["item_id", "state", "home", "trigger"]})
        self.assertEqual(deferred["rows"], [{"item_id": "P12-5", "state": "deferred", "home": None, "trigger": None},
                                            {"item_id": ids[0], "state": "deferred", "home": "later", "trigger": "when"}])
        self.assertEqual(deferred["counts"], {"open": 0, "checked": 0, "deferred": 2})
        by_text = ledger_tools.query(data, {"text": "ITEM 3", "in": ["name"], "fields": ["item_id"]})
        self.assertEqual([r["item_id"] for r in by_text["rows"]], [ids[3]])
        self.assertEqual(ledger_tools.query(data, {"phase_id": [12, 16], "state": ["open"], "limit": 2})["counts"]["open"], 4)
        seen, after = [], None
        while True:
            page = ledger_tools.query(data, {"fields": ["item_id"], "limit": 3, "after": after})
            seen += [r["item_id"] for r in page["rows"]]
            if page["next"] is None:
                break
            after = page["next"]
        self.assertEqual(seen, ["P12-1", "P12-5", "P16-8"] + ids)
        self.assertEqual(ledger_tools.query(data, {"item_id": ids[1], "fields": ["row_version"]})["rows"], [{"row_version": 1}])

    def test_clipping_is_the_default_and_full_unclips(self):
        item_id = self.add(1, name="n" * 90)[0]
        data = self.service.read()
        short = ledger_tools.query(data, {"item_id": item_id})["rows"][0]
        self.assertEqual((len(short["name"].encode()), short["clipped"]), (ledger_tools.NAME_B, True))
        self.assertEqual(ledger_tools.query(data, {"item_id": item_id, "full": True})["rows"][0]["name"], "n" * 90)

    def test_bad_filters_fields_and_paging_are_refused_by_name(self):
        data = self.service.read()
        for args, text in (({"bogus": 1}, "does not take"), ({"state": "maybe"}, "state requires"), ({"phase_id": -1}, "phase_id requires"),
                           ({"phase_id": 99}, "unknown phase"), ({"item_id": "x"}, "item_id requires"), ({"board_key": "nope"}, "board_key"),
                           ({"text": " "}, "text requires"), ({"in": ["state"]}, "in requires"), ({"fields": ["nope"]}, "fields requires"),
                           ({"full": "yes"}, "full requires"), ({"limit": 51}, "limit"), ({"after": "x"}, "cursor")):
            with self.subTest(args=args), self.assertRaisesRegex(phases.PhaseError, text):
                ledger_tools.query(data, args)


class Writes(Base):
    def setUp(self):
        super().setUp()
        cfg = roomconfig.RoomConfig(chairs={name: roomconfig.Chair("codex", roles=(role,), arc=arc)
                                           for name, role, arc in (("oc", "OC", "T_arc"), ("eng", "ENG", "T_arc"), ("other", "OC", "other"))})
        old = roomconfig.freeze(cfg)
        self.addCleanup(roomconfig.freeze, old)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        self.room.phase_ledger = self.service
        self.ref = types.SimpleNamespace(generation=7, session_id="session", stopping=False, booting=False)
        self.room.occupancy = types.SimpleNamespace(ref=lambda chair: self.ref, chair_lock=lambda chair: threading.RLock(),
                                                    lease_denies=lambda who, name: "not current")

    def call(self, tool, /, **args):
        return self.room.call(OC, tool, args)

    def state(self, item_id):
        return ledger_tools.item(self.service.read(), item_id)["state"]

    def version(self, item_id):
        return self.room.call("eng", "ledger_query", {"item_id": item_id, "fields": ["row_version"]})["rows"][0]["row_version"]

    def test_update_sets_the_row_with_its_version_and_a_moved_row_refuses_by_name(self):
        item_id = self.add(2)[0]
        seen = self.version(item_id)
        out = self.call("ledger_update", item=item_id, expected_row_version=seen, state="deferred", home="later", trigger="when",
                        evidence="walk", authority=AUTH)
        self.assertEqual(out["item"], item_id)
        self.assertEqual(self.state(item_id), "deferred")
        self.assertEqual(self.room.call("eng", "ledger_item", {"item": item_id})["row_version"], seen + 1)    # the fence's other source
        head = self.log.head()
        with self.assertRaisesRegex(mcp.ToolError, "row moved"):
            self.call("ledger_update", item=item_id, expected_row_version=seen, state="checked", evidence="walk", authority=AUTH)
        with self.assertRaises(mcp.ToolError):
            self.call("ledger_update", item=item_id, expected_row_version=seen + 1, bogus=1, evidence="walk", authority=AUTH)
        self.assertEqual((self.log.head(), self.state(item_id)), (head, "deferred"))

    def test_update_is_the_same_gate_as_the_other_writes(self):
        item_id = self.add(1)[0]
        args = {"item": item_id, "expected_row_version": 1, "state": "checked", "evidence": "walk", "authority": AUTH}
        for who in ("oc", Principal("oc", 6, "current"), Principal("oc", 7, "prev"), Principal("eng", 7, "current"), Principal("other", 7, "current")):
            with self.subTest(who=who), self.assertRaises(mcp.ToolError):
                self.room.call(who, "ledger_update", args)

    def test_any_seat_reads_what_only_the_current_oc_writes(self):
        self.assertEqual(self.room.call("eng", "ledger_open", {})["counts"]["checked"], 2)
        self.assertEqual(self.room.call("eng", "ledger_item", {"item": "P16-8"})["state"], "checked")

    def test_the_last_observed_item_passes_its_phase_in_the_same_transaction(self):
        first, second = self.add(2)
        out = self.call("ledger_update", item=first, expected_row_version=self.version(first), state="checked", evidence="walk one", authority=AUTH)
        self.assertNotIn("derived", out)
        self.assertNotIn(16, self.passed())
        version = self.service.snapshot()["version"]
        out = self.call("ledger_update", item=second, expected_row_version=self.version(second), state="checked", evidence="walk two", authority=AUTH)
        self.assertEqual((out["derived"], out["version"]), ([{"phase_id": 16, "op": "pass"}], version + 2))
        self.assertEqual((self.passed()[-1], self.service.snapshot()["version"]), (16, out["version"]))
        closing = self.service.history()[-1]
        self.assertEqual((closing["kind"], closing["record"]["authority"], closing["cursor"]), ("pass", AUTH, out["cursor"]))
        self.assertEqual((closing["record"]["evidence"], closing["record"]["derived"]), ("derived: walk two", True))

    def test_completing_a_deferred_item_in_a_passed_phase_needs_no_reopen_and_passes_nothing_again(self):
        self.assertEqual(self.state("P12-5"), "deferred")
        passes = [r["kind"] for r in self.service.history() if r["phase_id"] == 12].count("pass")
        out = self.call("ledger_update", item="P12-5", expected_row_version=self.version("P12-5"), state="checked", evidence="built", authority=AUTH)
        self.assertEqual((self.state("P12-5"), "derived" in out), ("checked", False))
        self.assertEqual([r["kind"] for r in self.service.history() if r["phase_id"] == 12].count("pass"), passes)
        self.assertIn(12, self.passed())
        head = self.log.head()
        with self.assertRaisesRegex(mcp.ToolError, "already holds"):                    # a checked item refuses the same state, nothing written
            self.call("ledger_update", item="P12-5", expected_row_version=self.version("P12-5"), state="checked", evidence="again", authority=AUTH)
        self.assertEqual(self.log.head(), head)

    def test_an_open_row_in_a_passed_phase_unpasses_it(self):
        out = self.call("ledger_update", item="P12-1", expected_row_version=self.version("P12-1"), state="open", evidence="walk", authority=AUTH)
        self.assertEqual((out["derived"], 12 in self.passed()), ([{"phase_id": 12, "op": "reopen"}], False))

    def test_evidence_and_authority_stay_required(self):
        item_id = self.add(1)[0]
        head = self.log.head()
        for args in ({"evidence": "", "authority": AUTH}, {"evidence": "walk", "authority": []}, {"evidence": "walk", "authority": ["nope"]}):
            with self.subTest(args=args), self.assertRaises(mcp.ToolError):
                self.call("ledger_update", item=item_id, expected_row_version=self.version(item_id), state="checked", **args)
        self.assertEqual(self.log.head(), head)

    def test_add_picks_max_n_plus_one_across_moved_and_suffixed_ids_inside_the_transaction(self):
        self.mutate("add_phase", phase_id=17, fields={"name": "Later"})
        self.assertEqual(self.add(2), ["P16-9", "P16-10"])
        self.call("ledger_update", item="P16-10", expected_row_version=self.version("P16-10"), phase_id=17, evidence="walk", authority=AUTH)   # keeps its id
        self.mutate("add_item", phase_id=16, item_id="P16-11a", fields=fields(11))
        out = self.call("ledger_add", phase=16, evidence="walk", authority=AUTH, **fields(5))
        self.assertEqual((out["item_id"], self.state(out["item_id"])), ("P16-12", "open"))
        out = self.call("ledger_add", phase=12, evidence="walk", authority=AUTH, **fields(6))       # a passed phase takes a row and unpasses
        self.assertEqual((out["derived"], 12 in self.passed()), ([{"phase_id": 12, "op": "reopen"}], False))

    def test_a_concurrent_add_fails_stale_after_one_pick(self):
        seen = self.service.snapshot()["version"]
        self.call("ledger_add", phase=16, evidence="walk", authority=AUTH, **fields(1))
        head = self.log.head()
        with self.assertRaisesRegex(mcp.ToolError, f"the ledger moved: it is at version [0-9]+ and you sent {seen}; nothing was written; re-read"):
            self.call("ledger_add", phase=16, evidence="walk", authority=AUTH, expected_version=seen, **fields(2))
        self.assertEqual(self.log.head(), head)

    def passed(self):
        return [p["phase"] for p in self.service.snapshot()["passed"]]

    def test_a_derived_pass_in_another_arc_cites_only_that_arcs_own_authority(self):
        db.record(self.log, self.store, frm="jake", to=["room"], kind="say", arc="Other", body="other arc's word")
        local = f"room:{self.log.head()}"
        other = phases.Ledger(self.log, self.store, "Other", self.root)
        other.import_data(self.source, self.mapping, {"sha256": "fixture"}, "oc", 7)
        other.mutate("oc", 7, {"op": "cutover", "dispositions": [{"phase_id": 16, "action": "pass"}], "expected_version": 1,
                               "request_id": "o-cut", "authority": [local], "evidence": "walk"})
        added = other.add_next("oc", 7, {"op": "add_item", "phase_id": 16, "request_id": "o0", "authority": [local], "evidence": "walk",
                                         "expected_version": other.snapshot()["version"], "fields": fields(1)})["item_id"]
        row = self.log.phase_read("SELECT row_version FROM phase_item_state WHERE arc='Other' AND item_id=?", (added,))[0][0]
        out = other.mutate("oc", 7, {"op": "update", "item_id": added, "set": {"state": "checked"}, "expected_row_version": row,
                                     "request_id": "o1", "authority": [local], "evidence": "walk"})
        self.assertEqual(out["derived"], [{"phase_id": 16, "op": "pass"}])
        closing = other.history()[-1]
        self.assertEqual((closing["kind"], closing["record"]["authority"]), ("pass", [local]))
        derived = [ev for ev in self.store.events.values() if (ev.get("meta") or {}).get("derived_from") == "o1"]
        self.assertEqual([(ev["arc"], ev["refs"]) for ev in derived], [("Other", [local])])

    def test_a_failure_while_deriving_leaves_neither_event(self):
        item_id = self.add(1)[0]
        before, head = self.service.snapshot(), self.log.head()
        with mock.patch.object(phases, "utc_now", side_effect=["2026-01-01T00:00:00Z", RuntimeError("boom")]):
            with self.assertRaises(RuntimeError):
                self.set_state(item_id, "checked")
        self.assertEqual((self.log.head(), self.service.snapshot()), (head, before))


if __name__ == "__main__":
    unittest.main()
