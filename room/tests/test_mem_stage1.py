"""test_mem_stage1.py v1.1: fixed-root safety and bounded, explicitly partial sizing."""
import collections
import json
import queue
import sys
import threading
import tracemalloc
import unittest
from unittest import mock

from room import activity, adapter, anchor, codeboard_activity, codeboard_index, codeboard_languages, codex, fable, jsonstore, mcp, mem_stage1, transcript
from room.store import Store


_ARMED = False


class _HostileMeta(type):
    def __eq__(cls, other):
        if _ARMED:
            raise AssertionError("metaclass equality hook called")
        return type.__eq__(cls, other)

    def __hash__(cls):
        if _ARMED:
            raise AssertionError("metaclass hash hook called")
        return type.__hash__(cls)


class Hostile(metaclass=_HostileMeta):
    def __sizeof__(self):
        if _ARMED:
            raise AssertionError("sizeof hook called")
        return object.__sizeof__(self)

    def __iter__(self):
        if _ARMED:
            raise AssertionError("iter hook called")
        return iter(())

    def __repr__(self):
        if _ARMED:
            raise AssertionError("repr hook called")
        return object.__repr__(self)

    @property
    def state(self):
        raise AssertionError("descriptor called")


class Stage1(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.act = activity.Activity(self.store, {})
        self.room = object.__new__(mcp.Room)
        self.room.store = self.store
        self.room.anchor_service = object.__new__(anchor.Anchor)
        self.room.anchor_service.activity = self.act
        self.room.fable = object.__new__(fable.Fable)
        self.room.fable.work = queue.Queue()
        self.fleet = codex.Fleet((), lambda _: "", lambda *a: None, validate=False)
        self.languages = object.__new__(codeboard_languages.LanguageServices)
        self.languages._slots, self.languages._lock = {}, threading.Lock()
        self.overview = codeboard_index.MapIndex(None, None, None, None)
        self.presence = codeboard_activity.Activity(None)
        self.claude = transcript.TranscriptTailer()
        self.codex = transcript.TranscriptTailer()
        self.enterContext(mock.patch.object(adapter.ClaudeAdapter, "TAILER", self.claude))
        self.enterContext(mock.patch.object(codex.CodexAdapter, "TAILER", self.codex))
        self.enterContext(mock.patch.object(jsonstore, "_cache", {}))
        self.enterContext(mock.patch.object(jsonstore, "_update_locks", {}))

    def read(self):
        return mem_stage1.read(self.room, self.fleet, self.languages, overview=self.overview, presence=self.presence)

    @staticmethod
    def row(out, name):
        return next(row for row in out["roots"] if row["name"] == name)

    def test_json_values_are_never_walked(self):
        jsonstore._cache["CREDENTIAL_PATH_SENTINEL"] = {"TOKEN_SENTINEL": "x" * 100_000}
        out = self.read()
        row = self.row(out, "json_cache")
        self.assertEqual(row["entries"], 1)
        self.assertEqual(row["visited"], 1)
        self.assertEqual(row["unique_bytes"], sys.getsizeof(jsonstore._cache))
        self.assertNotIn("SENTINEL", json.dumps(out))
        self.assertTrue(out["json_values_excluded"])

    def test_codeboard_roots_are_appended_without_reordering_prior_roots(self):
        before = ("claude_transcripts_files", "claude_transcripts_locks", "codex_transcripts_files", "codex_transcripts_locks",
                  "json_cache", "json_update_locks", "lazy_folds", "activity_rings", "activity_tails", "activity_codex",
                  "store__cached", "store_roster", "store_board", "store_desk", "store_tests", "store_tests_by_arc",
                  "store_usage", "store_reviews", "store_reviews_by_arc", "store_phases", "sse_queues", "fable_queue",
                  "fleet_changes", "lsp_replies")
        out = self.read()
        self.assertEqual([row["name"] for row in out["roots"]],
                         [*before, "codeboard_map_cache", "codeboard_presence", "lsp_slots"])
        self.assertEqual(out["expected_roots"], 27)
        self.assertEqual(out["limits"], {"seconds": 5.0, "objects": 250_000, "edges": 250_000,
                                         "depth": 64, "owner_lock_ms": 10})

    def test_map_presence_and_slots_count_values_without_exposing_content(self):
        map_text, presence_text, failure = ("MAP_BODY_SENTINEL" * 100, "PRESENCE_SENTINEL" * 100, "SLOT_FAILURE_SENTINEL" * 100)
        self.overview._cache["MAP_KEY_SENTINEL"] = {"document": {"text": map_text}}
        self.presence._present["ARC_SENTINEL", "BOARD_SENTINEL"] = {
            ("human", "ACTOR_SENTINEL"): (123.0, {"surface": presence_text})}
        slot = codeboard_languages._Slot()
        slot.failure = failure
        server = object.__new__(codeboard_languages.Server)
        server._replies = queue.Queue()
        server.launch, server.process, server._job = Hostile(), Hostile(), Hostile()
        slot.server = server
        slot.extra = Hostile()
        self.languages._slots["CHECKOUT_SENTINEL", "python"] = slot
        with mock.patch(__name__ + "._ARMED", True):
            out = self.read()
        for name, text in (("codeboard_map_cache", map_text), ("codeboard_presence", presence_text), ("lsp_slots", failure)):
            row = self.row(out, name)
            self.assertTrue(row["complete"], row)
            self.assertEqual((row["entries"], row["flags"]), (1, []))
            self.assertGreaterEqual(row["unique_bytes"], sys.getsizeof(text))
        self.assertNotIn("SENTINEL", json.dumps(out))

    def test_new_roots_never_wait_for_busy_owner_locks(self):
        for name, lock in (("codeboard_map_cache", self.overview._lock),
                           ("codeboard_presence", self.presence._lock), ("lsp_slots", self.languages._lock)):
            with self.subTest(root=name), lock:
                row = self.row(self.read(), name)
                self.assertFalse(row["complete"])
                self.assertEqual(row["unique_bytes"], 0)
                self.assertIn("busy", row["flags"])

    def test_cache_and_slot_descriptors_are_rejected_without_invocation(self):
        slot = codeboard_languages._Slot()
        self.languages._slots["checkout", "python"] = slot

        def forbidden(_owner):
            raise AssertionError("descriptor must not run")

        with mock.patch.object(codeboard_index.MapIndex, "_cache", property(forbidden), create=True), \
                mock.patch.object(codeboard_languages._Slot, "failure", property(forbidden), create=True):
            out = self.read()
        self.assertIn("missing", self.row(out, "codeboard_map_cache")["flags"])
        self.assertIn("missing", self.row(out, "lsp_slots")["flags"])
        with mock.patch(__name__ + "._ARMED", True):
            out = mem_stage1.read(self.room, self.fleet, self.languages, overview=Hostile(), presence=Hostile())
        for name in ("codeboard_map_cache", "codeboard_presence"):
            self.assertIn("missing_lock", self.row(out, name)["flags"])

    def test_ordered_cache_subclasses_remain_opaque(self):
        class Foreign(collections.OrderedDict):
            def items(self):
                raise AssertionError("foreign mapping hook called")

            def __sizeof__(self):
                raise AssertionError("foreign mapping hook called")

        self.overview._cache = Foreign({"key": "FOREIGN_SENTINEL"})
        out = self.read()
        self.assertIn("opaque", self.row(out, "codeboard_map_cache")["flags"])
        self.assertNotIn("FOREIGN_SENTINEL", json.dumps(out))

    def test_exact_ordered_cache_does_not_call_an_instance_shadowed_items_hook(self):
        text = "ORDERED_VALUE_SENTINEL" * 100
        self.overview._cache["key"] = text

        def forbidden():
            raise AssertionError("instance items hook called")

        self.overview._cache.items = forbidden
        out = self.read()
        row = self.row(out, "codeboard_map_cache")
        self.assertTrue(row["complete"], row)
        self.assertGreaterEqual(row["unique_bytes"], sys.getsizeof(text))
        self.assertNotIn("ORDERED_VALUE_SENTINEL", json.dumps(out))

    def test_deque_and_tail_text_are_counted_without_content_output(self):
        text = "PRIVATE_TEXT_SENTINEL" * 100
        self.act._rings["chair"] = collections.deque([{"body": text}])
        tail = activity._Tail("unused", 0, 0)
        tail.last_text = text
        self.act._tails["chair"] = tail
        out = self.read()
        self.assertGreaterEqual(self.row(out, "activity_rings")["unique_bytes"], sys.getsizeof(text))
        self.assertLess(self.row(out, "activity_tails")["unique_bytes"], sys.getsizeof(text))
        self.assertNotIn("PRIVATE_TEXT_SENTINEL", json.dumps(out))
        self.assertEqual(out["attribution"], "first root among selected roots only")

    def test_unknown_values_and_properties_do_not_execute_hooks(self):
        hostile = Hostile()
        self.store.board = {"opaque": hostile}
        # A failed test may leave a traceback/object in the runner's GC graph. Always
        # disarm its hostile hooks before another module's real GC census can see it.
        with mock.patch(__name__ + "._ARMED", True):
            out = self.read()
            self.assertIn("opaque", self.row(out, "store_board")["flags"])
            self.assertIs(mem_stage1._field(hostile, "state"), mem_stage1._MISSING)
            def forbidden_property(_owner):
                raise AssertionError("descriptor called")
            with mock.patch.object(codex.CodexChair, "state", property(forbidden_property), create=True):
                self.assertIs(mem_stage1._field(object.__new__(codex.CodexChair), "state"), mem_stage1._MISSING)
        self.assertFalse(out["complete"])

    def test_json_owner_lock_busy_excludes_values(self):
        jsonstore._lock.acquire()
        try:
            out = self.read()
        finally:
            jsonstore._lock.release()
        row = self.row(out, "json_cache")
        self.assertEqual(row["unique_bytes"], 0)
        self.assertIn("busy", row["flags"])

    def test_probe_busy_does_not_enter_roots(self):
        mem_stage1._READ_LOCK.acquire()
        try:
            out = self.read()
        finally:
            mem_stage1._READ_LOCK.release()
        self.assertEqual([r["name"] for r in out["roots"]], ["probe"])
        self.assertFalse(out["complete"])

    def test_fleet_counts_stopped_objects_without_rpc(self):
        for state in ("gone", "failed", "idle"):
            chair = object.__new__(codex.CodexChair)
            chair.state, chair._changes, chair._dropped = state, {"item": {"changes": "PATCH_SENTINEL"}}, {}
            chair.rpc = Hostile()
            self.fleet.started.append(chair)
        out = self.read()
        self.assertEqual(out["fleet"], {"started_count": 3, "terminal_count": 2,
                                        "patch_items": 3, "counts_complete": True})
        self.assertNotIn("PATCH_SENTINEL", json.dumps(out))

    def test_a_chair_resized_mid_walk_is_flagged_and_the_pass_goes_on(self):
        first, second = object.__new__(codex.CodexChair), object.__new__(codex.CodexChair)
        for chair, item in ((first, "FIRST"), (second, "SECOND")):
            chair.state, chair._changes, chair._dropped = "idle", {"item": item}, {}
        self.fleet.started.extend((first, second))
        walk, walked = mem_stage1._Budget.walk, []
        def resizing(budget, value, *args, **kwargs):
            walked.append(value)
            if value == "FIRST":
                first._changes["announced"] = None
            walk(budget, value, *args, **kwargs)
        with mock.patch.object(mem_stage1._Budget, "walk", resizing):
            out = self.read()
        self.assertEqual(self.row(out, "fleet_changes")["flags"], ["changed"])
        self.assertIn("SECOND", walked)
        self.assertFalse([row["name"] for row in out["roots"] if "not_reached" in row["flags"]])

    def test_deadline_returns_partial_and_releases_guard(self):
        with mock.patch.object(mem_stage1, "SECONDS", 0):
            out = self.read()
        self.assertFalse(out["complete"])
        self.assertIn("deadline", out["roots"][0]["flags"])
        self.assertEqual(len(out["roots"]), out["expected_roots"])
        self.assertTrue(any("not_reached" in row["flags"] for row in out["roots"]))
        self.assertTrue(mem_stage1._READ_LOCK.acquire(blocking=False))
        mem_stage1._READ_LOCK.release()

    def test_discovery_obeys_object_budget(self):
        self.store._subs = [queue.Queue() for _ in range(10)]
        budget = mem_stage1._Budget()
        reader = mem_stage1._Reader(budget)
        row = reader.row("sse_queues")
        with mock.patch.object(mem_stage1, "OBJECTS", 2):
            found = reader.discover(row, self.store, "_subs", self.store.lock)
        self.assertEqual(len(found), 2)
        self.assertEqual(len(budget.pins), 2)
        self.assertIn("object_limit", row["flags"])

    def test_duplicate_edges_and_depth_have_bounds(self):
        budget = mem_stage1._Budget()
        reader = mem_stage1._Reader(budget)
        row = reader.row("duplicate")
        with mock.patch.object(mem_stage1, "EDGES", 5):
            with self.assertRaises(mem_stage1._Stop):
                budget.walk([None] * 100, row)
        self.assertEqual(budget.edges, 5)
        self.assertIn("edge_limit", row["flags"])
        budget = mem_stage1._Budget()
        row = reader.row("depth")
        with mock.patch.object(mem_stage1, "DEPTH", 1):
            budget.walk([[[]]], row)
        self.assertIn("depth_limit", row["flags"])

    def test_a_pinned_then_walked_object_counts_once_against_the_object_cap(self):
        budget = mem_stage1._Budget()
        row = mem_stage1._Reader(budget).row("cap")
        first = [1]
        with mock.patch.object(mem_stage1, "OBJECTS", 1):
            budget.pin(first, row)
            budget.walk(first, row, shell=True)
            budget.walk(first, row, shell=True)
            budget.pin(first, row)
            self.assertEqual((row["complete"], row["visited"]), (True, 1))
            for more in (budget.pin, budget.walk):
                with self.assertRaises(mem_stage1._Stop):
                    more([2], row)
        self.assertIn("object_limit", row["flags"])

    def test_walk_keeps_one_id_per_object(self):
        objects = [[i] for i in range(100_000)]
        budget = mem_stage1._Budget()
        row = mem_stage1._Reader(budget).row("bulk")
        with mock.patch.object(mem_stage1, "SECONDS", 600):
            tracemalloc.start()
            try:
                for item in objects:
                    budget.walk(item, row, shell=True)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
        self.assertTrue(row["complete"], row["flags"])
        self.assertLess(peak / len(objects), 115)     # bytes of walk bookkeeping per object; two ids and a set put it near 150

    def test_lock_subbudget_releases_owner_lock(self):
        budget = mem_stage1._Budget()
        reader = mem_stage1._Reader(budget)
        row, lock = reader.row("owner"), threading.Lock()
        with mock.patch.object(mem_stage1, "LOCK_SECONDS", 0):
            reader.locked(row, lock, lambda until: budget.walk([1], row, until))
        self.assertIn("lock_budget", row["flags"])
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()

    def test_changed_container_is_reported_without_exception_content(self):
        reader = mem_stage1._Reader(mem_stage1._Budget())
        row = reader.row("changed")
        def changed(until):
            raise RuntimeError("SECRET_EXCEPTION_SENTINEL")
        reader.locked(row, threading.Lock(), changed)
        self.assertIn("changed", row["flags"])
        self.assertNotIn("SECRET_EXCEPTION_SENTINEL", json.dumps(row))

    def test_no_historical_subtraction_or_process_probe(self):
        out = self.read()
        self.assertFalse(out["historical_residual_reconciled"])
        self.assertTrue(out["shared_with_store_unknown"])
        self.assertFalse(out["coherent_snapshot"])
        self.assertNotIn("private_bytes", out)
        self.assertNotIn("unattributed_bytes", out)


class EntryPoint(unittest.TestCase):
    def test_tool_is_no_argument_and_routes_only_to_bound_reader(self):
        room = object.__new__(mcp.Room)
        room.capped = None
        reader = mock.Mock(return_value={"schema": 1, "lower_bound": True})
        room.memory_roots_reader = reader
        with mock.patch.object(mcp.second_read, "fenced", return_value=False):
            self.assertEqual(room.call("engi", "memory_roots", {}), reader.return_value)
            with self.assertRaises(mcp.ToolError):
                room.call("engi", "memory_roots", {"roots": []})
        reader.assert_called_once_with()

    def test_unbound_runtime_refuses_instead_of_silent_empty_success(self):
        room = object.__new__(mcp.Room)
        room.memory_roots_reader = None
        with self.assertRaises(mcp.ToolError):
            room._memory_roots("engi", {})
