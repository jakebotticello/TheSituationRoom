"""P42-3: the Codex archive sweep archives only this room's own finished threads.

    python -m unittest room.tests.test_archive_sweep

Every room on the box shares ~/.codex and the "tsar-room" originator, so the originator alone proves nothing: a thread is swept
only when its cwd is inside a root this room owns, no occupant of this room holds it, the app-server reads it as not loaded and it
has been quiet. Everything else is left and counted.
"""
import os
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from room import codex
from room.occupancy import Occupancy

NOW = 1_800_000_000
OLD = NOW - 86400
ROOT = os.path.abspath(os.path.join(os.sep, "tsar-test", "repo"))
CHAIRS = os.path.abspath(os.path.join(os.sep, "tsar-test", "chairs"))
OTHER = os.path.abspath(os.path.join(os.sep, "tsar-test", "other-room"))


def row(tid, cwd=ROOT, originator="tsar-room", status=None, updated=OLD, **extra):
    return dict({"id": tid, "cwd": cwd, "originator": originator,
                 "status": {"type": "notLoaded"} if status is None else status, "updatedAt": updated}, **extra)


class SweepPlan(unittest.TestCase):
    def plan(self, rows, live=()):
        return codex.sweep_plan(rows, [ROOT, CHAIRS], set(live), NOW)

    def test_only_an_owned_quiet_not_loaded_unheld_thread_is_archived(self):
        ids, left = self.plan([row("a"), row("b", cwd=os.path.join(ROOT, "_scratch", "wt", "x")), row("c", cwd=os.path.join(CHAIRS, "revw", "work"))])
        self.assertEqual((ids, left), (["a", "b", "c"], {}))

    def test_every_doubt_leaves_the_thread_and_says_why(self):
        rows = [row("desktop", originator="Codex Desktop"), row("nocwd", cwd=""), row("other", cwd=OTHER),
                row("sibling", cwd=ROOT + "-evil"), row("held"), row("loaded", status={"type": "idle"}),
                row("nostatus", status="x"), row("recent", updated=NOW - 60), row("notime", updated=0),
                {"cwd": ROOT, "originator": "tsar-room", "status": {"type": "notLoaded"}, "updatedAt": OLD}]
        ids, left = self.plan(rows, live={"held"})
        self.assertEqual(ids, [])
        self.assertEqual(left, {"another originator": 1, "no cwd": 1, "another room's or unowned cwd": 2, "held by this room": 1,
                                "status 'idle'": 1, "status 'x'": 1, "touched recently": 1, "no timestamp": 1, "no id": 1})

    def test_a_child_is_left_under_a_held_unreadable_or_looping_parent(self):
        live_parent = row("p", status={"type": "notLoaded"})
        rows = [live_parent, row("kid", parentThreadId="p"), row("grandkid", parentThreadId="kid"),
                row("orphan", parentThreadId="gone"), row("ring1", parentThreadId="ring2"), row("ring2", parentThreadId="ring1")]
        ids, left = self.plan(rows, live={"p"})
        self.assertEqual(ids, [])
        self.assertEqual(left, {"held by this room": 1, "a parent is held or unreadable": 5})

    def test_a_child_of_a_quiet_unheld_parent_is_archived_with_it(self):
        ids, left = self.plan([row("p"), row("kid", parentThreadId="p"), row("grandkid", parentThreadId="kid")])
        self.assertEqual((ids, left), (["p", "kid", "grandkid"], {}))

    def test_a_millisecond_stamp_reads_as_seconds(self):
        self.assertEqual(self.plan([row("ms", updated=OLD * 1000)])[0], ["ms"])
        self.assertEqual(self.plan([row("ms", updated=(NOW - 60) * 1000)])[0], [])


class FleetSweep(unittest.TestCase):
    def setUp(self):
        self.calls, self.held = [], set()
        self.rows = {"default": [row("a"), row("held", cwd=ROOT), row("foreign", cwd=OTHER)], "sub": [row("child", parentThreadId="a")]}
        self.rpc = types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: None), request=self.request)
        self.fleet = codex.Fleet(("engi",), lambda chair: ROOT, lambda *_: None, validate=False)
        self.fleet.live_threads, self.fleet.own_roots = (lambda: self.held), (lambda: (CHAIRS,))
        self.results = []
        self.fleet.archive_event = lambda chair, tid, result: self.results.append((chair, tid, result))
        self.fail = None

    def request(self, method, params, timeout=None):
        self.calls.append((method, params))
        if method == "thread/list":
            if self.fail == "page2" and params.get("cursor"):
                raise RuntimeError("page 2 failed")
            if "sourceKinds" in params:
                return {"data": self.rows["sub"]}
            return {"data": self.rows["default"][:2], "nextCursor": "p2"} if not params.get("cursor") else {"data": self.rows["default"][2:]}
        return {}

    def archived(self):
        return [p["threadId"] for m, p in self.calls if m == "thread/archive"]

    def test_a_dry_run_lists_and_archives_nothing(self):
        self.held = {"held"}
        out = self.fleet.archive_sweep(self.rpc, now=NOW, dry=True)
        self.assertEqual((out["archive"], self.archived()), (["a", "child"], []))
        self.assertEqual(out["left"], {"held by this room": 1, "another room's or unowned cwd": 1})

    def test_it_archives_the_plan_and_a_failure_is_logged_not_raised(self):
        self.held = {"held"}
        real = self.request

        def request(method, params, timeout=None):
            if method == "thread/archive" and params["threadId"] == "a":
                raise RuntimeError("boom")
            return real(method, params, timeout)
        self.rpc.request = request
        out = self.fleet.archive_sweep(self.rpc, now=NOW)
        self.assertEqual((out["archived"], len(out["failed"])), (1, 1))
        self.assertIn("a: RuntimeError: boom", out["failed"][0])

    def test_a_thread_the_room_took_up_since_the_plan_is_not_archived(self):
        self.held = {"held"}
        real = self.request

        def request(method, params, timeout=None):
            if method == "thread/archive":
                self.held = {"held", "child"}          # a second occupant adopts it mid-sweep
            return real(method, params, timeout)
        self.rpc.request = request
        out = self.fleet.archive_sweep(self.rpc, now=NOW)
        # "held" was left at plan time and "child" at the re-check: two rows left as held
        self.assertEqual((self.archived(), out["left"].get("held by this room")), (["a"], 2))

    def test_a_parent_the_room_took_up_since_the_plan_keeps_its_child(self):
        real = self.request

        def request(method, params, timeout=None):
            if method == "thread/archive":
                self.held = {"a"}                      # the parent is resumed after planning, before its child's turn
            return real(method, params, timeout)
        self.rpc.request = request
        self.rows["default"] = [row("a"), row("held", cwd=ROOT)]
        self.rows["sub"] = [row("child", parentThreadId="a"), row("other")]
        out = self.fleet.archive_sweep(self.rpc, now=NOW)
        self.assertNotIn("child", self.archived())
        self.assertGreaterEqual(out["left"].get("held by this room", 0), 1)

    def test_a_failed_page_archives_nothing(self):
        self.fail = "page2"
        with self.assertRaises(RuntimeError):
            self.fleet.archive_sweep(self.rpc, now=NOW)
        self.assertEqual(self.archived(), [])

    def test_the_cap_bounds_one_sweep(self):
        self.rows["default"] = [row(f"t{i}") for i in range(codex.SWEEP_MAX + 5)]
        out = self.fleet.archive_sweep(self.rpc, now=NOW)
        # the subagent row "child" names parent "a", which is no longer listed: left as unreadable, not planned
        self.assertEqual((len(out["archive"]), out["archived"], out["left"]), (codex.SWEEP_MAX + 5, codex.SWEEP_MAX, {"a parent is held or unreadable": 1}))

    def test_a_live_app_servers_own_thread_is_held(self):
        alive = types.SimpleNamespace(thread_id="held", rpc=types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: None)))
        dead = types.SimpleNamespace(thread_id="a", rpc=types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: 1)))
        self.fleet.started = [alive, dead]
        self.assertEqual(self.fleet._held_threads(), {"held"})


class ActiveAndFallback(unittest.TestCase):
    """The archive guard reads only what is running; a stopped seat's thread is archived on any live app-server."""

    def setUp(self):
        self.calls = []
        self.rpc = types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: None),
                                         request=lambda method, params, timeout=None: self.calls.append((method, params)) or {"data": []})
        self.fleet = codex.Fleet(("engi", "revw"), lambda chair: ROOT, lambda *_: None, validate=False)
        self.fleet.archive_event = lambda *a: None

    def test_active_threads_never_include_the_rooms_persisted_ids_but_held_threads_do(self):
        self.fleet.live_threads = lambda: {"persisted"}
        self.fleet.started = [types.SimpleNamespace(thread_id="running", rpc=self.rpc)]
        self.fleet._starting["resuming"] += 1
        self.assertEqual(self.fleet.active_threads(), {"running", "resuming"})
        self.assertEqual(self.fleet._held_threads(), {"persisted", "running", "resuming"})

    def test_a_seat_with_no_app_server_archives_on_any_live_one(self):
        self.fleet.started = [types.SimpleNamespace(thread_id="other", rpc=self.rpc)]
        self.fleet.archive_terminal("revw", "stopped-thread")
        self.assertIn(("thread/archive", {"threadId": "stopped-thread"}), self.calls)

    def test_a_proven_stop_drops_the_chair_and_an_unproven_one_keeps_it(self):
        def chair(tid, code):
            """A started chair whose app-server polls `code` (None: still running)."""
            rpc = types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: code, pid=1))
            return types.SimpleNamespace(thread_id=tid, rpc=rpc, stop=lambda: None)
        live, stopped, stuck = chair("live", None), chair("stopped", 0), chair("stuck", None)
        self.fleet.started = [live, stopped, stuck]
        adapter = codex.CodexAdapter("engi", self.fleet)
        adapter.stop(stopped)
        self.assertEqual(self.fleet.started, [live, stuck])
        with self.assertRaises(codex.AdapterError):
            adapter.stop(stuck)                                 # it did not exit
        self.assertEqual(self.fleet.started, [live, stuck])
        self.assertEqual(self.fleet.active_threads(), {"live", "stuck"})

    def test_with_no_live_app_server_the_archive_waits_for_the_next_start(self):
        self.fleet.archive_terminal("revw", "stopped-thread")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.fleet._archive_later, {"revw": {"stopped-thread"}})


class ArchivedResume(unittest.TestCase):
    """A stopped seat's thread is archived at once, and the app-server refuses to resume an archived one (measured, 0.164.0)."""
    TID = "01a1d58c-d560-7f22-aaa9-a5fe8bd077c2"

    def chair(self, script):
        c, c.calls = object.__new__(codex.CodexChair), []

        def request(method, params, timeout=None):
            c.calls.append(method)
            reply = script.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        c.rpc = types.SimpleNamespace(request=request)
        return c

    def archived(self):
        return codex.CodexError(f"thread/resume: session {self.TID} is archived. Run `codex unarchive {self.TID}` to unarchive it first.")

    def test_the_archived_refusal_unarchives_then_resumes_once(self):
        c = self.chair([self.archived(), {}, {"thread": {"id": self.TID}}])
        self.assertEqual(c._resume({"threadId": self.TID}), {"thread": {"id": self.TID}})
        self.assertEqual(c.calls, ["thread/resume", "thread/unarchive", "thread/resume"])

    def test_any_other_resume_failure_stays_a_failure_without_an_unarchive(self):
        for err in (codex.CodexError("thread/resume: no rollout found"), codex.NoReply("thread/resume", 5),
                    codex.CodexError(f"thread/resume: session OTHER is archived")):
            with self.subTest(err=str(err)):
                c = self.chair([err])
                with self.assertRaises(codex.CodexError):
                    c._resume({"threadId": self.TID})
                self.assertEqual(c.calls, ["thread/resume"])

    def test_a_second_archived_refusal_is_not_retried_again(self):
        c = self.chair([self.archived(), {}, self.archived()])
        with self.assertRaises(codex.CodexError):
            c._resume({"threadId": self.TID})
        self.assertEqual(c.calls, ["thread/resume", "thread/unarchive", "thread/resume"])


class ResumeInFlight(unittest.TestCase):
    """A thread being resumed has no occupant ref until its start returns: the Fleet holds it through the start (P42-3, revw 909001)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()          # spawn makes its workspace directory: never a real path
        self.addCleanup(self._tmp.cleanup)
        self.work = self._tmp.name
        patch = mock.patch.object(codex, "chair_temp", lambda req: {"skipped": "test"})     # these fakes hold no chair; the hold, not the temp root, is under test
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_resumed_thread_is_held_from_before_start_until_the_app_server_is_recorded(self):
        fleet = codex.Fleet(("engi",), lambda chair: self.work, lambda *_: None, validate=False, model_of=lambda chair: "m")
        seen = {}

        class Chair:
            thread_id, rpc, model_effective, rollout = "old", None, "m", None

            def start(self, resume):
                seen["during"] = fleet._held_threads()
                return "old"

            def stop(self):
                seen["stopped"] = True

        fleet.factory = lambda *a, **kw: Chair()
        exited = types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: 1))
        fleet.started = [types.SimpleNamespace(thread_id="dead", rpc=exited)]    # never stopped: the spawn drops it
        req = types.SimpleNamespace(mode="resume", resume="old", generation=3, origin="http://x", token="t")
        codex.CodexAdapter("engi", fleet).spawn(req)
        self.assertIn("old", seen["during"])
        self.assertEqual([c.thread_id for c in fleet.started], ["old"])
        self.assertEqual(fleet._held_threads(), set())      # this fake has no app-server, so only the hold could have named it; it is released

    def test_a_failed_resume_releases_the_hold(self):
        fleet = codex.Fleet(("engi",), lambda chair: self.work, lambda *_: None, validate=False, model_of=lambda chair: "m")

        class Chair:
            thread_id, rpc, model_effective, rollout = "old", None, "m", None

            def start(self, resume):
                raise RuntimeError("no resume")

            def stop(self):
                pass

        fleet.factory = lambda *a, **kw: Chair()
        req = types.SimpleNamespace(mode="resume", resume="old", generation=3, origin="http://x", token="t")
        with self.assertRaises(RuntimeError):
            codex.CodexAdapter("engi", fleet).spawn(req)
        self.assertEqual(fleet._held_threads(), set())


class PersistedIds(unittest.TestCase):
    def test_a_chairs_persisted_seating_id_is_held_before_restore_has_built_its_ref(self):
        seating = types.SimpleNamespace(last=lambda chair: {"c1": {"session_id": "T1"}, "c2": None}.get(chair))
        occ = Occupancy(seating, {"c1": object(), "c2": object()}, None, None)
        self.assertEqual(occ.live_thread_ids(), {"T1"})
        occ.appserver_threads = lambda: {"A2", "A1"}
        self.assertEqual(occ.live_thread_rows(), [{"chair": "c1", "generation": 1, "slot": "seating", "thread_id": "T1"},
                                                  {"slot": "appserver", "thread_id": "A1"}, {"slot": "appserver", "thread_id": "A2"}])


class SweepScheduling(unittest.TestCase):
    def setUp(self):
        self.done = threading.Event()
        self.rpc = types.SimpleNamespace(proc=types.SimpleNamespace(poll=lambda: None), request=self.request)
        self.handle = types.SimpleNamespace(thread_id="new", rpc=self.rpc)
        self.fleet = codex.Fleet(("engi",), lambda chair: ROOT, lambda *_: None, validate=False)
        self.results, self.lists = [], []
        self.fleet.archive_event = lambda chair, tid, result: (self.results.append((chair, tid, result)), self.done.set())

    def request(self, method, params, timeout=None):
        if method == "thread/list":
            self.lists.append(params)
        return {"data": []}

    def test_a_room_that_gave_no_held_set_never_sweeps(self):
        self.fleet.archive_waiting("engi", self.handle)
        self.assertEqual((self.lists, self.results), ([], []))

    def test_no_sweep_runs_before_the_room_has_restored(self):
        self.fleet.live_threads = lambda: set()
        self.fleet.archive_waiting("engi", self.handle)          # restored is still False
        self.assertEqual((self.lists, self.results), ([], []))

    def test_one_background_sweep_per_interval_logged_with_its_counts(self):
        self.fleet.live_threads, self.fleet.restored = (lambda: set()), True
        self.fleet.archive_waiting("engi", self.handle)
        self.assertTrue(self.done.wait(10))
        self.assertEqual(self.results[0][:2], ("room", "sweep"))
        self.assertIn("archived 0 of 0", self.results[0][2])
        n = len(self.lists)
        for _ in range(200):                     # the result is logged before the flag clears
            if not self.fleet._sweeping:
                break
            time.sleep(0.05)
        self.fleet.archive_waiting("engi", self.handle)
        self.assertEqual(len(self.lists), n)

    def test_a_failed_list_is_logged_and_archives_nothing(self):
        self.fleet.live_threads, self.fleet.restored = (lambda: set()), True
        self.rpc.request = lambda method, params, timeout=None: (_ for _ in ()).throw(RuntimeError("no list"))
        self.fleet.archive_waiting("engi", self.handle)
        self.assertTrue(self.done.wait(10))
        self.assertIn("nothing archived", self.results[0][2])


if __name__ == "__main__":
    unittest.main()
