"""frame/toasts.py: which Desk asks and phase passes become toasts and which never do (the pure plan), and that a key
counts as toasted only once the notifier took the toast (the poller's tick, with a fake notifier and fake daemons, one per
room). No network, no Windows notifications. Rows are the shape GET /api/state `desk` and GET /api/phases `passed` return
(read live 2026-09-23).

    frame\\.venv\\Scripts\\python -m unittest discover -s frame/tests -t .
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from frame import toasts as t


def ask(n, frm="oc", items=1):
    return {"id": f"room:{n}", "from": frm, "file": f"from_{frm}_to_jake_{n}.md", "open": items,
            "items": [{"tag": f"A{i + 1}", "text": f"do thing {i + 1}", "state": "open"} for i in range(items)]}


def phase(n):
    return {"phase": str(n), "by": "oc", "at_et": "2026-09-23 13:01:54 ET"}


def covered(toasts):
    return set().union(*(x["covers"] for x in toasts)) if toasts else set()


class Plan(unittest.TestCase):
    def test_first_ever_run_records_what_is_open_and_toasts_nothing(self):
        toasts, seed = t.plan(set(), [ask(1), ask(2)], [phase(1), phase(2)], first_poll=True, seeded=False)
        self.assertEqual(toasts, [])
        self.assertEqual(seed, {"desk:room:1", "desk:room:2", "phase:1", "phase:2"})

    def test_a_new_ask_is_one_toast_with_who_how_many_and_the_first_open_item(self):
        toasts, seed = t.plan({"desk:room:1"}, [ask(1), ask(2, "cc1", items=2)], [], first_poll=False, seeded=True)
        self.assertEqual(len(toasts), 1)
        self.assertEqual(toasts[0]["tag"], "desk:room:2")
        self.assertEqual(toasts[0]["title"], "cc1 asks · 2 items")
        self.assertEqual(toasts[0]["body"], "do thing 1")
        self.assertEqual((toasts[0]["covers"], seed), ({"desk:room:2"}, set()))

    def test_a_seen_ask_never_toasts_again(self):
        self.assertEqual(t.plan({"desk:room:1"}, [ask(1)], [], first_poll=False, seeded=True), ([], set()))

    def test_asks_that_arrived_while_closed_are_one_summary_covering_each(self):
        toasts, _ = t.plan({"desk:room:1"}, [ask(1), ask(2, "oc"), ask(3, "cc2")], [], first_poll=True, seeded=True)
        self.assertEqual([x["tag"] for x in toasts], ["desk:summary"])
        self.assertEqual(toasts[0]["title"], "2 new Desk asks")
        self.assertIn("cc2, oc", toasts[0]["body"])
        self.assertEqual(covered(toasts), {"desk:room:2", "desk:room:3"})

    def test_one_ask_that_arrived_while_closed_is_its_own_toast(self):
        toasts, _ = t.plan(set(), [ask(4)], [], first_poll=True, seeded=True)
        self.assertEqual([x["tag"] for x in toasts], ["desk:room:4"])

    def test_a_phase_passing_toasts_once(self):
        seen = {"phase:1", "phase:2", "phase:3"}
        toasts, _ = t.plan(seen, [], [phase(1), phase(2), phase(3), phase(4)], first_poll=False, seeded=True)
        self.assertEqual([(x["tag"], x["title"]) for x in toasts], [("phase:4", "Phase 4 passed")])
        self.assertEqual(t.plan(seen | covered(toasts), [], [phase(4)], False, True), ([], set()))

    def test_an_answered_ask_leaving_the_desk_is_not_an_event(self):
        self.assertEqual(t.plan({"desk:room:1", "desk:room:2"}, [ask(2)], [], first_poll=False, seeded=True), ([], set()))

    def test_toast_text_is_escaped_into_the_xml(self):
        self.assertIn("a &lt;b&gt; &amp; c", t.toast_xml("oc asks · 1 item", "a <b> & c"))


class PlanLate(unittest.TestCase):
    """A room first seen after the baseline: its open asks are waiting on the owner, so they are never seeded silently."""

    def test_up_to_the_cap_each_ask_toasts_and_passed_phases_are_recorded_without_a_toast(self):
        toasts, silent = t.plan_late("kestrel", {"desk:room:1"}, [ask(1), ask(2), ask(3), ask(4)], [phase(1), phase(2)])
        self.assertEqual([x["tag"] for x in toasts], ["desk:room:2", "desk:room:3", "desk:room:4"])
        self.assertEqual(silent, {"phase:1", "phase:2"})

    def test_more_than_the_cap_is_one_summary_naming_the_room_and_covering_each(self):
        toasts, _ = t.plan_late("kestrel", set(), [ask(n) for n in range(1, 5)], [])
        self.assertEqual([(x["tag"], x["title"]) for x in toasts], [("desk:summary", "kestrel: 4 waiting")])
        self.assertEqual(covered(toasts), {f"desk:room:{n}" for n in range(1, 5)})


class FakeToaster:
    """Takes a toast unless its tag is in `fail`, which raises the OSError a WinRT notifier raises."""

    def __init__(self):
        self.fail, self.shown, self.titles = set(), [], {}

    def show(self, toast):
        if toast["tag"] in self.fail:
            raise OSError("injected delivery failure")
        self.shown.append(toast["tag"])
        self.titles[toast["tag"]] = toast["title"]


class Tick(unittest.TestCase):
    """cxv _014 F1: a toast that fails to deliver must not be recorded as toasted, on disk or in memory; and every room has its
    own keys, its own marker, and one baseline for the whole frame."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.dir.name)
        self.addCleanup(self.dir.cleanup)
        self.rooms = {"tsar": "http://127.0.0.1:8787/"}        # what rooms_up answers; None = the room list did not answer
        self.daemons = {"tsar": {"desk": [], "passed": []}}
        self.unanswered = set()                                  # rooms whose own /api/* GETs raise

    def poller(self, seen=None, named="tsar"):
        if seen is not None:
            (self.state / "toasted.json").write_text(json.dumps(sorted(seen)), encoding="utf-8")
        with mock.patch.object(t, "Toaster", lambda _on_click: FakeToaster()):
            return t.Poller(lambda: self.rooms, self.state, lambda: None, stop=None, named=named)

    def tick(self, p):
        def fake(url):
            for room_id, origin in (self.rooms or {}).items():
                if url.startswith(origin):
                    if room_id in self.unanswered:
                        raise OSError("refused")
                    data = self.daemons[room_id]
                    return {"desk": data["desk"]} if url.endswith("/api/state") else {"passed": data["passed"]}
            raise OSError("unknown room")
        with mock.patch.object(t, "fetch", fake):
            return p.tick()

    def persisted(self):
        return set(json.loads((self.state / "toasted.json").read_text(encoding="utf-8")))

    def add_room(self, room_id, port, desk=(), passed=()):
        self.rooms[room_id] = f"http://127.0.0.1:{port}/"
        self.daemons[room_id] = {"desk": list(desk), "passed": list(passed)}

    def test_a_failed_delivery_is_not_recorded_and_is_retried_next_tick(self):
        p = self.poller(seen={"tsar/seeded"})
        self.daemons["tsar"]["desk"] = [ask(99)]
        p.toaster.fail.add("tsar/desk:room:99")
        self.assertTrue(self.tick(p))
        self.assertNotIn("tsar/desk:room:99", p.seen)
        self.assertNotIn("tsar/desk:room:99", self.persisted())
        self.assertEqual(p.shown, 0)
        p.toaster.fail.clear()                              # the notifier recovers
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["tsar/desk:room:99"])
        self.assertIn("tsar/desk:room:99", self.persisted())

    def test_a_failed_summary_leaves_every_ask_it_stood_for_unseen(self):
        p = self.poller(seen={"tsar/seeded", "tsar/desk:room:1"})
        self.daemons["tsar"]["desk"] = [ask(1), ask(2), ask(3)]
        p.toaster.fail.add("tsar/desk:summary")
        self.tick(p)
        self.assertEqual(self.persisted() & {"tsar/desk:room:2", "tsar/desk:room:3"}, set())
        p.toaster.fail.clear()
        self.tick(p)                                          # not the baseline any more: each arrives on its own
        self.assertEqual(sorted(p.toaster.shown), ["tsar/desk:room:2", "tsar/desk:room:3"])
        self.assertTrue({"tsar/desk:room:2", "tsar/desk:room:3"} <= self.persisted())

    def test_first_ever_run_still_seeds_the_baseline_rooms_silently(self):
        p = self.poller()
        self.daemons["tsar"]["desk"], self.daemons["tsar"]["passed"] = [ask(1)], [phase(1)]
        self.tick(p)
        self.assertEqual(p.toaster.shown, [])
        self.assertEqual(self.persisted(), {"tsar/desk:room:1", "tsar/phase:1", "tsar/seeded"})

    def test_a_room_list_that_does_not_answer_changes_nothing_and_keeps_the_baseline_open(self):
        p = self.poller(seen={"tsar/seeded"})
        self.rooms = None
        self.assertFalse(self.tick(p))
        self.assertEqual((self.persisted(), p.baseline), ({"tsar/seeded"}, None))
        self.rooms = {"tsar": "http://127.0.0.1:8787/"}
        self.assertTrue(self.tick(p))
        self.assertEqual(p.baseline, frozenset({"tsar"}))

    def test_a_room_that_does_not_answer_its_own_gets_is_skipped_untouched(self):
        p = self.poller(seen={"tsar/seeded"})
        self.daemons["tsar"]["desk"] = [ask(1)]
        self.unanswered.add("tsar")
        self.assertTrue(self.tick(p))
        self.assertEqual((p.toaster.shown, self.persisted()), ([], {"tsar/seeded"}))

    def test_the_same_ask_id_in_two_rooms_toasts_twice_under_each_rooms_keys_and_title(self):
        self.add_room("kestrel", 8790, desk=[ask(5)])
        self.daemons["tsar"]["desk"] = [ask(5)]
        p = self.poller(seen={"tsar/seeded", "kestrel/seeded"})
        self.tick(p)
        self.assertEqual(sorted(p.toaster.shown), ["kestrel/desk:room:5", "tsar/desk:room:5"])
        self.assertEqual(p.toaster.titles["kestrel/desk:room:5"], "kestrel: oc asks · 1 item")
        self.assertEqual(p.toaster.titles["tsar/desk:room:5"], "tsar: oc asks · 1 item")
        self.tick(p)
        self.assertEqual(len(p.toaster.shown), 2)

    def test_a_down_room_is_skipped_and_what_it_already_toasted_does_not_toast_again_when_it_returns(self):
        self.add_room("kestrel", 8790, desk=[ask(7)])
        p = self.poller(seen={"tsar/seeded", "kestrel/seeded"})
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["kestrel/desk:room:7"])
        gone = self.rooms.pop("kestrel")
        self.tick(p)
        self.rooms["kestrel"] = gone
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["kestrel/desk:room:7"])

    def test_a_room_first_seen_after_the_baseline_toasts_its_asks_and_records_its_phases_silently(self):
        self.daemons["tsar"]["desk"] = [ask(1)]
        p = self.poller()
        self.tick(p)                                          # the baseline: tsar's open ask is seeded silently
        self.assertEqual(p.toaster.shown, [])
        self.add_room("kestrel", 8790, desk=[ask(1), ask(2)], passed=[phase(1)])
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["kestrel/desk:room:1", "kestrel/desk:room:2"])
        self.assertEqual({"kestrel/phase:1", "kestrel/seeded"} & self.persisted(), {"kestrel/phase:1", "kestrel/seeded"})

    def test_a_late_room_with_more_than_the_cap_is_one_summary(self):
        p = self.poller()
        self.tick(p)
        self.add_room("kestrel", 8790, desk=[ask(n) for n in range(1, 5)])
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["kestrel/desk:summary"])
        self.assertEqual(p.toaster.titles["kestrel/desk:summary"], "kestrel: 4 waiting")

    def test_a_baseline_room_whose_fetch_failed_is_never_seeded_silently_later(self):
        self.daemons["tsar"]["desk"] = [ask(1)]
        self.unanswered.add("tsar")
        p = self.poller()
        self.tick(p)
        self.assertEqual(self.persisted(), set())            # nothing was seeded for it
        self.unanswered.clear()
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["tsar/desk:room:1"])

    def test_the_baseline_is_not_re_established_for_a_room_that_comes_up_after_an_empty_first_list(self):
        self.rooms, self.daemons = {}, {}
        p = self.poller()
        self.assertTrue(self.tick(p))                          # the first list that answered: no room up
        self.add_room("tsar", 8787, desk=[ask(3)])
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["tsar/desk:room:3"])

    def test_a_late_rooms_failed_toast_leaves_it_unmarked_and_retryable(self):
        p = self.poller()
        self.tick(p)
        self.add_room("kestrel", 8790, desk=[ask(1)])
        p.toaster.fail.add("kestrel/desk:room:1")
        self.tick(p)
        self.assertEqual(self.persisted() & {"kestrel/seeded", "kestrel/desk:room:1"}, set())
        p.toaster.fail.clear()
        self.tick(p)
        self.assertEqual(p.toaster.shown, ["kestrel/desk:room:1"])
        self.assertTrue({"kestrel/seeded", "kestrel/desk:room:1"} <= self.persisted())

    def test_keys_from_before_rooms_became_the_named_rooms_and_mark_it(self):
        p = self.poller(seen={"desk:room:1", "phase:2", "kestrel/desk:room:9"}, named="tsar")
        self.assertEqual(p.seen, {"tsar/desk:room:1", "tsar/phase:2", "tsar/seeded", "kestrel/desk:room:9"})
        q = self.poller(seen={"desk:room:1"}, named="kestrel")
        self.assertEqual(q.seen, {"kestrel/desk:room:1", "kestrel/seeded"})
        r = self.poller(seen={"tsar/desk:room:1"})                    # already room keyed: unchanged, no marker invented
        self.assertEqual(r.seen, {"tsar/desk:room:1"})


class Subject(unittest.TestCase):
    """A toast's tag names what it is about; a click opens that, in the toast's room (P14, P25-3)."""

    def test_a_tag_names_its_subject(self):
        self.assertEqual(t.subject("phase:7"), ("phase", 7))
        self.assertEqual(t.subject("desk:summary"), ("desk", None))
        self.assertEqual(t.subject("desk:room:123"), ("desk", "room:123"))        # ids hold a colon: strip only `desk:`

    def test_every_tag_the_plan_makes_has_a_subject(self):
        toasts, _ = t.plan(set(), [ask(4)], [phase(2)], first_poll=False, seeded=True)
        self.assertEqual([t.subject(x["tag"]) for x in toasts], [("phase", 2), ("desk", "room:4")])
        summary, _ = t.plan(set(), [ask(1), ask(2)], [], first_poll=True, seeded=True)
        self.assertEqual([t.subject(x["tag"]) for x in summary], [("desk", None)])

    def test_anything_else_has_none(self):
        for tag in ("", "chair:cc1", "phase:", "phase:x", "phase:1:2", "desk:", "board:row"):
            with self.subTest(tag=tag):
                self.assertIsNone(t.subject(tag))

    def test_a_room_keyed_tag_routes_to_its_room(self):
        self.assertEqual(t.route("kestrel/desk:room:5"), ("kestrel", "desk", "room:5"))
        self.assertEqual(t.route("tsar/phase:3"), ("tsar", "phase", 3))
        self.assertEqual(t.route("kestrel/desk:summary"), ("kestrel", "desk", None))
        self.assertEqual(t.route("phase:7"), (None, "phase", 7))                  # a bare tag: the page already shown
        for tag in ("", "tsar/", "tsar/chair:cc1", "tsar/phase:x", "chair:cc1"):
            with self.subTest(tag=tag):
                self.assertIsNone(t.route(tag))

    def test_registry_ids_hold_no_slash_so_a_tag_splits_on_the_first_one(self):
        from room import registry
        self.assertEqual(t.split_tag("a_b1/desk:room:2"), ("a_b1", "desk:room:2"))
        self.assertEqual(t.split_tag("desk:room:2"), (None, "desk:room:2"))
        self.assertIsNone(registry.ID.fullmatch("a/b"))                           # registry.ID is [a-z][a-z0-9_]{0,63}

    def test_every_tag_the_poller_makes_has_a_room_and_a_subject(self):
        toasts = FakeToaster()
        with mock.patch.object(t, "Toaster", lambda _on_click: toasts), tempfile.TemporaryDirectory() as d:
            pathlib.Path(d, "toasted.json").write_text("[]", encoding="utf-8")      # not a first-ever run: the room is unmarked
            p = t.Poller(lambda: {"kestrel": "http://127.0.0.1:8790/"}, d, lambda: None, stop=None)
            with mock.patch.object(t, "fetch", lambda url: {"desk": [ask(4)]} if url.endswith("/api/state") else {"passed": []}):
                p.tick()
            self.assertEqual(toasts.shown, ["kestrel/desk:room:4"])     # no marker, so its open ask toasts
        self.assertEqual([t.route(tag) for tag in toasts.shown], [("kestrel", "desk", "room:4")])

    def test_a_click_hands_over_its_own_toast_tag(self):
        got = []
        t.activation("desk:room:9", got.append)(object(), object())
        self.assertEqual(got, ["desk:room:9"])


class Opens(unittest.TestCase):
    """The click's road to the page: queued off the WinRT thread, delivered once the page is up, in order, never lost."""

    def setUp(self):
        self.sent, self.ok = [], True
        self.opens = t.Opens(lambda subject: self.sent.append(subject) or self.ok)

    def test_a_click_before_the_page_is_ready_waits_and_is_delivered_after_load(self):
        self.assertEqual(self.opens.click("tsar/phase:3"), ("tsar", "phase", 3))
        self.opens.flush()
        self.assertEqual(self.sent, [])
        self.opens.ready()
        self.assertEqual(self.sent, [("tsar", "phase", 3)])

    def test_clicks_after_load_are_delivered_in_order_once(self):
        self.opens.ready()
        self.opens.click("tsar/desk:room:1"); self.opens.click("kestrel/desk:summary")
        self.opens.flush(); self.opens.flush()
        self.assertEqual(self.sent, [("tsar", "desk", "room:1"), ("kestrel", "desk", None)])

    def test_a_click_the_page_did_not_take_stays_pending_for_the_next_flush(self):
        self.opens.ready()
        self.ok = False                                              # the page answered False: roomOpen not there yet
        self.opens.click("tsar/phase:3")
        self.opens.flush()
        self.ok = True
        self.opens.flush()
        self.assertEqual(self.sent, [("tsar", "phase", 3)] * 2)

    def test_a_send_that_raises_keeps_the_click_and_does_not_raise(self):
        calls = []
        def boom(subject):
            calls.append(subject)
            raise RuntimeError("mid-navigation")
        opens = t.Opens(boom)
        opens.ready()
        opens.click("tsar/phase:3")
        with self.assertLogs(t.log, "WARNING"):
            opens.flush()
            opens.flush()
        self.assertEqual(calls, [("tsar", "phase", 3)] * 2)          # kept: each flush tries it again

    def test_a_tag_with_no_subject_is_ignored(self):
        self.opens.ready()
        self.assertIsNone(self.opens.click("chair:cc1"))
        self.opens.flush()
        self.assertEqual(self.sent, [])

    def test_a_hold_for_a_navigation_stops_every_flush_until_the_target_loads_then_delivers_once(self):
        """The send that navigates the window holds; a flush before the target's loaded event reaches no page."""
        navigations = []
        def send(subject):
            self.sent.append(subject)
            if not navigations:
                navigations.append(subject)
                self.opens.hold()                                     # as Frame.open_in_page does before load_url
                return False
            return True
        opens = self.opens = t.Opens(send)
        opens.ready()
        opens.click("kestrel/desk:room:5")
        opens.flush()
        opens.flush(); opens.flush()                                  # the tray raising again mid-load
        self.assertEqual(self.sent, [("kestrel", "desk", "room:5")])    # still the one navigating call: nothing else sent
        opens.ready()                                                 # the target page's loaded event
        self.assertEqual(self.sent, [("kestrel", "desk", "room:5")] * 2)
        opens.flush()
        self.assertEqual(len(self.sent), 2)                           # delivered once

    def test_a_release_after_a_navigation_that_did_not_start_lets_the_queue_flow_again(self):
        self.opens.ready()
        self.opens.hold()
        self.opens.click("tsar/phase:1")
        self.opens.flush()
        self.assertEqual(self.sent, [])
        self.opens.release()
        self.opens.flush()
        self.assertEqual(self.sent, [("tsar", "phase", 1)])


class Notes(unittest.TestCase):
    """An OC's `say to=desktop` (room/desktop.py) reaches the poller as GET /api/notices rows."""

    def note(self, n, body="hello"):
        return {"id": f"room:{n}", "seq": n, "from": "orch", "body": body}

    def test_a_new_note_is_one_toast_titled_by_sender_with_a_capped_preview(self):
        (toast,) = t.plan_notes(set(), [self.note(5, "x" * 500)])
        self.assertEqual((toast["tag"], toast["group"], toast["title"]), ("note:room:5", "note", "orch says"))
        self.assertEqual(len(toast["body"]), t.NOTE_MAX)
        self.assertEqual(toast["covers"], {"note:room:5"})

    def test_a_seen_note_never_toasts_again(self):
        self.assertEqual(t.plan_notes({"note:room:5"}, [self.note(5)]), [])

    def test_a_note_has_no_click_subject(self):
        self.assertIsNone(t.route("tsar/note:room:5"))

    def poller(self, state, toaster):
        with mock.patch.object(t, "Toaster", lambda _on_click: toaster):
            return t.Poller(lambda: {"tsar": "http://127.0.0.1:8787/"}, state, lambda: None, stop=None)

    def tick(self, p, notices):
        def fake(url):
            if url.endswith("/api/notices"):
                if notices is None:
                    raise OSError("old daemon")
                return {"notices": notices}
            return {"desk": []} if url.endswith("/api/state") else {"passed": []}
        with mock.patch.object(t, "fetch", fake):
            return p.tick()

    def test_a_note_toasts_once_under_its_room_key_even_on_a_first_ever_run(self):
        toaster = FakeToaster()
        with tempfile.TemporaryDirectory() as d:
            p = self.poller(d, toaster)
            self.tick(p, [self.note(5)])
            self.tick(p, [self.note(5)])
            self.assertEqual(toaster.shown, ["tsar/note:room:5"])
            self.assertIn("tsar/note:room:5", json.loads(pathlib.Path(d, "toasted.json").read_text(encoding="utf-8")))

    def test_a_failed_note_toast_is_retried_next_tick(self):
        toaster = FakeToaster()
        toaster.fail = {"tsar/note:room:5"}
        with tempfile.TemporaryDirectory() as d:
            p = self.poller(d, toaster)
            self.tick(p, [self.note(5)])
            self.assertEqual(toaster.shown, [])
            toaster.fail = set()
            self.tick(p, [self.note(5)])
            self.assertEqual(toaster.shown, ["tsar/note:room:5"])

    def test_a_daemon_without_the_route_changes_nothing(self):
        toaster = FakeToaster()
        with tempfile.TemporaryDirectory() as d:
            self.tick(self.poller(d, toaster), None)
            self.assertEqual(toaster.shown, [])


if __name__ == "__main__":
    unittest.main()
