"""P55-9 S2: the park writer. park_core and wake_core (room/switchboard_rooms.py), the lifecycle guards (room_tasks.refuse_if_parked, the
move guard), the room's park gate (room/park_gate.py) and the strict readers it asks. Every real file here lives under a temp folder; the
room tasks, the drain, the state export and the stop proof are mocks, the marker and the letter spool are real."""
import contextlib
import pathlib
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import (park_gate, parked, remote, requests as requests_mod, room_tasks, runner_poll, seam_gate, service, steward_export as ex,
                  steward_link, switchboard, switchboard_letters as letters, switchboard_rooms as rooms)
from room import jsonstore
from room.guests import Guests
from room.store import Store
from room.tests.test_steward_export import ARC, Base as ExportBase

ITEMS = list(parked.GATE_ITEMS)
CLEAR = {"v": 1, "checked": ITEMS, "busy": [], "unknown": []}
EXPORT = {"mode": "dormant", "park": CLEAR,
          "seating": [{"chair": "oc", "state": "idle", "roles": ["OC"], "generation": 3}, {"chair": "eng1", "state": "vacant"}]}
DOWN = {"up": False, "boot_id": None}


class Fixture(unittest.TestCase):
    """A room `alpha` with a real home and a real spool folder; everything that talks to Windows or to the room is patched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.home, self.spool = self.root / "home", self.root / "spool"
        (self.spool / "alpha").mkdir(parents=True)
        self.home.mkdir()
        self.entry = {"id": "alpha", "port": 8791, "room_home": str(self.home), "project_dir": "C:/p/alpha", "arc": "alpha"}
        self.server = types.SimpleNamespace(credentials=None, fleet_rows=None)
        self.events, self.export, self.answers = [], dict(EXPORT), [{"up": True, "boot_id": "b1"}]
        self.proved, self.reaped = (True, "task Disabled; port refuses"), []
        self.lock_held_at = {}
        self.patch(rooms, "_entry", lambda room_id: self.entry)
        self.patch(rooms, "_on_its_port", self.on_its_port)
        self.patch(rooms, "_arm")
        self.patch(rooms, "_reap_seats", lambda entry: list(self.reaped))
        self.patch(rooms, "_proved_stopped", lambda entry: (self.events.append("proof"), self.proved)[1])
        self.patch(rooms.room_tasks, "exclusive", self.exclusive)
        self.patch(rooms.room_tasks, "start", lambda room_id: self.events.append("start"))
        self.patch(rooms.room_tasks, "stop", lambda room_id: self.events.append("stop"))
        self.patch(rooms.switchboard_drain, "drain", self.drain)
        self.patch(rooms.steward_link, "call", lambda room_id, what: (self.events.append("state"), (200, {"data": self.export}, "r"))[1])
        self.patch(letters, "spool_root", lambda: self.spool)
        self.patch(letters, "DEST_WAIT_S", 0.05)

    def patch(self, owner, name, value=mock.DEFAULT, **kwargs):
        patcher = mock.patch.object(owner, name, value, **kwargs)
        got = patcher.start()
        self.addCleanup(patcher.stop)
        return got

    def on_its_port(self, entry):
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    @contextlib.contextmanager
    def exclusive(self, room_id):
        self.events.append("exclusive")
        self.lock_held_at["exclusive"] = letters._OWNER.get(room_id) == threading.get_ident()     # the lifecycle lock comes FIRST
        yield

    def drain(self, room_id):
        self.events.append("drain")
        self.lock_held_at["drain"] = letters._OWNER.get(room_id) == threading.get_ident()
        return []

    def try_file(self, name="a.try", as_dir=False):
        path = self.spool / "alpha" / name
        path.mkdir() if as_dir else path.write_text("{}", encoding="utf-8")
        return path

    def mark(self, **over):
        doc = {"v": 1, "room": "alpha", "parked_at": 900.5, "by": "jake", "receipt": "r" * 32, "proof": "task Disabled", "mode": "dormant",
               "seated": [{"chair": "oc", "roles": ["OC"], "generation": 3}], **over}
        jsonstore.write_atomic(self.home / parked.NAME, doc)
        return doc

    def marker_on_disk(self):
        return (self.home / parked.NAME).exists()

    def refused(self, call, status, *needles):
        with self.assertRaises(rooms.Refusal) as caught:
            call()
        self.assertEqual(caught.exception.status, status, caught.exception.message)
        for needle in needles:
            self.assertIn(needle, caught.exception.message)
        return caught.exception.message


class Park(Fixture):
    def park(self):
        return rooms.park_core(self.server, "alpha")

    def test_a_clear_dormant_room_is_stopped_marked_and_its_retry_records_reset_in_that_order(self):
        self.try_file()
        envelope = self.spool / "alpha" / "keep.json"
        envelope.write_text("{}", encoding="utf-8")
        self.reaped = ["claude.exe 11 (claude): stopped"]
        status, body, boot = self.park()
        self.assertEqual((status, boot, body["stopped"], body["proof"]), (200, "b1", True, "task Disabled; port refuses"))
        self.assertEqual(self.events, ["exclusive", "state", "drain", "stop", "proof"])
        self.assertEqual(self.lock_held_at, {"exclusive": False, "drain": True})        # the letter lock was taken inside the lifecycle lock, before the stop
        self.assertEqual(body["reset"], {"removed": 1, "failed": []})
        self.assertEqual(body["seats_ended"], ["claude.exe 11 (claude): stopped"])
        self.assertNotIn("note", body)
        self.assertEqual(parked.read(self.entry), (body["parked"], None))
        self.assertEqual(body["parked"]["seated"], [{"chair": "oc", "roles": ["OC"], "generation": 3}])
        self.assertEqual((body["parked"]["by"], body["parked"]["mode"], body["parked"]["proof"]), ("jake", "dormant", "task Disabled; port refuses"))
        self.assertEqual(sorted(p.name for p in (self.spool / "alpha").iterdir()), ["keep.json"])        # `.try` gone, the envelope never touched

    def test_a_clean_stop_adds_no_seats_key(self):
        self.assertNotIn("seats_ended", self.park()[1])

    def test_the_steward_is_never_parked(self):
        self.entry = dict(self.entry, id="steward", port=service.PORT)
        self.refused(self.park, 409, "Steward's own port")
        self.assertEqual(self.events, [])

    def test_a_room_that_is_not_running_is_refused_and_nothing_changes(self):
        self.answers = [DOWN]
        self.refused(self.park, 409, "Not parked", "is not running", "Nothing was changed")
        self.assertEqual(self.events, ["exclusive"])
        self.assertFalse(self.marker_on_disk())

    def test_a_live_room_is_refused_before_anything_stops(self):
        self.export = dict(EXPORT, mode="live")
        self.refused(self.park, 409, "Park needs Dormant", "Nothing was changed")
        self.assertEqual(self.events, ["exclusive", "state"])
        self.assertFalse(self.marker_on_disk())

    def test_a_busy_or_unreadable_gate_item_refuses_by_name_before_the_stop(self):
        for key, word in (("busy", "(busy)"), ("unknown", "(cannot be checked)")):
            with self.subTest(key=key):
                self.events.clear()
                self.export = dict(EXPORT, park=dict(CLEAR, **{key: ["seats: oc is busy"]}))
                self.refused(self.park, 409, f"seats: oc is busy {word}", "Nothing was changed")
                self.assertEqual(self.events, ["exclusive", "state"])
                self.assertFalse(self.marker_on_disk())

    def test_an_older_daemon_with_no_park_block_refuses(self):
        self.export = {k: v for k, v in EXPORT.items() if k != "park"}
        self.refused(self.park, 409, "reports no park block")

    def test_a_state_read_that_fails_is_a_named_refusal_with_nothing_changed(self):
        with mock.patch.object(rooms.steward_link, "call", side_effect=steward_link.StewardLinkError("unreachable", "no answer")):
            self.refused(self.park, 409, "Not parked", "state could not be read", "unreachable", "nothing was changed")
        with mock.patch.object(rooms.steward_link, "call", return_value=(500, {"error": "x"}, "r")):
            self.refused(self.park, 409, "answered 500 without data")
        self.assertNotIn("stop", self.events)

    def test_a_busy_letter_lock_refuses_before_any_state_read_or_stop(self):
        held, release = threading.Event(), threading.Event()

        def hold():
            with letters.dest_lock("alpha"):
                held.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        self.refused(self.park, 409, "Not parked", "was not free within", "Nothing was changed")
        self.assertEqual(self.events, ["exclusive"])
        self.assertFalse(self.marker_on_disk())

    def test_a_lifecycle_operation_in_flight_is_refused_and_nothing_changes(self):
        @contextlib.contextmanager
        def busy(room_id):
            raise room_tasks.RoomTaskError(f"room {room_id} has a lifecycle operation in flight")
            yield
        self.patch(rooms.room_tasks, "exclusive", busy)
        self.refused(self.park, 409, "Not parked", "lifecycle operation in flight", "Nothing was changed")

    def test_a_seat_with_no_generation_refuses_before_the_stop(self):
        self.export = dict(EXPORT, seating=[{"chair": "oc", "state": "idle", "roles": ["OC"], "generation": None}])
        self.refused(self.park, 409, "marker could not be built", "Nothing was changed")
        self.assertNotIn("drain", self.events)
        self.assertNotIn("stop", self.events)
        self.assertFalse(self.marker_on_disk())

    def test_a_seat_list_that_is_missing_refuses_before_the_stop(self):
        self.export = {k: v for k, v in EXPORT.items() if k != "seating"}
        self.refused(self.park, 409, "no seat list")
        self.assertNotIn("stop", self.events)

    def test_a_drain_refusal_leaves_the_daemon_up_with_no_marker_and_no_reset(self):
        self.try_file()
        self.patch(rooms.switchboard_drain, "drain", side_effect=rooms.switchboard_drain.DrainRefused("oc: still running"))
        self.refused(self.park, 409, "oc: still running")
        self.assertNotIn("stop", self.events)
        self.assertFalse(self.marker_on_disk())
        self.assertEqual([p.name for p in (self.spool / "alpha").iterdir()], ["a.try"])

    def test_a_stop_that_is_not_proved_leaves_no_marker_and_no_reset(self):
        self.try_file()
        self.proved = (False, "something listens on port 8791")
        self.refused(self.park, 409, "not proved stopped", "something listens on port 8791")
        self.assertFalse(self.marker_on_disk())
        self.assertEqual([p.name for p in (self.spool / "alpha").iterdir()], ["a.try"])

    def test_a_stop_that_raises_after_it_began_says_so_and_parks_nothing(self):
        self.patch(rooms.room_tasks, "stop", side_effect=RuntimeError("the task will not stop"))
        self.refused(self.park, 409, "will not stop", "the stop had begun")
        self.assertFalse(self.marker_on_disk())

    def test_a_marker_that_will_not_write_leaves_the_room_stopped_and_says_not_parked_and_resets_nothing(self):
        self.try_file()
        self.patch(rooms.parked, "write", side_effect=OSError("disk full"))
        with mock.patch.object(letters, "reset_tries_locked", wraps=letters.reset_tries_locked) as reset:
            message = self.refused(self.park, 409, "is STOPPED", "NOT parked", "no park marker is on disk", "disk full", "letters are not held")
        self.assertNotIn("UNCONFIRMED", message)
        reset.assert_not_called()
        self.assertIn("stop", self.events)
        self.assertEqual([p.name for p in (self.spool / "alpha").iterdir()], ["a.try"])

    def test_a_marker_that_was_written_but_will_not_read_back_is_unconfirmed_never_not_parked(self):
        """revw3 1475137 F1: write replaces the file, then reads it back. A readback that fails leaves a real file, so the answer must not
        say NOT parked or that letters are not held; the retry records stay (this run did not reset them)."""
        self.try_file()
        self.patch(rooms.parked, "read", return_value=(None, "parked.json will not read (OSError)"))      # only write's readback calls it here
        with mock.patch.object(letters, "reset_tries_locked", wraps=letters.reset_tries_locked) as reset:
            message = self.refused(self.park, 409, "is STOPPED", "park marker is UNCONFIRMED", "read back as unusable", "Retry records were not reset",
                                   "if it reads as valid, Start (Wake) settles it", "otherwise delete it")
        self.assertNotIn("NOT parked", message)
        self.assertNotIn("letters are not held", message)
        self.assertTrue(self.marker_on_disk())              # the file is really there: the claim the old text got wrong
        reset.assert_not_called()
        self.assertEqual([p.name for p in (self.spool / "alpha").iterdir()], ["a.try"])

    def test_an_os_error_after_the_stop_began_says_so_and_that_a_marker_may_be_on_disk(self):
        self.patch(letters, "reset_tries_locked", side_effect=OSError("spool gone"))
        self.refused(self.park, 500, "spool gone", "the stop had begun", "a park marker may be on disk")
        self.assertTrue(self.marker_on_disk())

    def test_a_retry_record_that_will_not_go_leaves_the_room_parked_and_names_it(self):
        self.try_file("x.try", as_dir=True)             # a folder named like a retry record: unlink raises, so it lands in `failed`
        status, body, _ = self.park()
        self.assertEqual(status, 200)
        self.assertEqual(body["reset"]["removed"], 0)
        self.assertEqual([row["file"] for row in body["reset"]["failed"]], ["x.try"])
        self.assertIn("parked, but 1 retry record(s) were not removed (x.try)", body["note"])
        self.assertIsNotNone(parked.read(self.entry)[0])


class Wake(Fixture):
    def setUp(self):
        super().setUp()
        self.mark()
        self.answers = [DOWN, {"up": True, "boot_id": "b2"}]

    def wake(self):
        return rooms.wake_core(self.server, self.entry)

    def test_a_new_boot_resets_the_retry_records_then_clears_the_marker(self):
        self.try_file()
        status, body, before = self.wake()
        self.assertEqual((status, body["woke"], body["boot_id"], before), (200, True, "b2", None))
        self.assertEqual(body["note"], "alpha answers after Start; start seats from its page or ask Stew")     # no boot or seat claim
        self.assertEqual(body["reset"], {"removed": 1, "failed": []})
        self.assertEqual(self.events, ["exclusive", "start"])
        self.assertFalse(self.marker_on_disk())
        self.assertEqual(list((self.spool / "alpha").iterdir()), [])
        rooms._arm.assert_called_once_with("arm_start", "alpha", 8791, None, None)

    def test_a_room_that_does_not_answer_as_a_new_boot_stays_parked_with_its_letters_held(self):
        self.answers = [DOWN, DOWN]
        self.try_file()
        message = self.refused(self.wake, 409, "does not answer as a new boot", "up=False", "the marker is kept", "its letters stay held")
        self.assertNotIn("delivered meanwhile", message)
        self.assertTrue(self.marker_on_disk())
        self.assertEqual([p.name for p in (self.spool / "alpha").iterdir()], ["a.try"])

    def test_a_start_whose_probe_fails_says_its_letters_are_counted_not_held(self):
        self.answers = [DOWN, {"up": False, "boot_id": None, "error": "timed out", "unanswered": True}]
        message = self.refused(self.wake, 409, "up=False", "the marker is kept", "its probe failed (timed out)", "counted as failures")
        self.assertNotIn("stay held", message)
        self.assertTrue(self.marker_on_disk())

    def test_a_start_that_gets_no_answer_on_a_marked_row_says_its_letters_stay_held(self):
        self.answers = [DOWN, {"up": False, "boot_id": None, "error": "timed out", "unanswered": True, "parked": {"since": 900.5, "by": "jake"}}]
        message = self.refused(self.wake, 409, "up=False", "the marker is kept", "its letters stay held")
        self.assertNotIn("counted as failures", message)

    def test_a_start_that_raises_says_the_marker_was_not_cleared(self):
        for exc, status in ((room_tasks.RoomTaskError("the task will not start"), 409), (OSError("no helper"), 500)):
            with self.subTest(status=status):
                self.answers = [DOWN]
                with mock.patch.object(rooms.room_tasks, "start", side_effect=exc):
                    self.refused(self.wake, status, str(exc), "its park marker was not cleared (Wake again)")
                self.assertTrue(self.marker_on_disk())

    def test_a_room_that_answers_without_a_new_boot_id_does_not_claim_its_letters_stay_held(self):
        """revw3 1475137: an answering room is up whatever the marker says, so delivery ignores the marker and the letters go meanwhile."""
        for after in ({"up": True, "boot_id": None}, {"up": True, "boot_id": "b1"}):
            with self.subTest(after=after):
                self.answers = [{"up": False, "boot_id": "b1"}, after]
                self.try_file()
                message = self.refused(self.wake, 409, "does not answer as a new boot", "up=True", "the marker is kept",
                                       "readers ignore the marker", "delivered meanwhile")
                self.assertNotIn("stay held", message)
                self.assertTrue(self.marker_on_disk())
                self.assertEqual([p.name for p in (self.spool / "alpha").iterdir()], ["a.try"])

    def test_a_reset_that_leaves_files_keeps_the_marker_and_names_them(self):
        self.try_file("x.try", as_dir=True)
        self.refused(self.wake, 409, "is UP", "1 letter retry record(s) were not removed", "x.try", "stays marked parked")
        self.assertTrue(self.marker_on_disk())

    def test_a_marker_that_will_not_clear_is_a_500_that_says_readers_ignore_it(self):
        self.try_file()
        self.patch(rooms.parked, "clear", side_effect=OSError("access denied"))
        self.refused(self.wake, 500, "is UP", "letters are free", "will not clear", "access denied")
        self.assertEqual(list((self.spool / "alpha").iterdir()), [])        # the reset had completed before the clear was tried

    def test_a_stale_marker_on_a_room_that_is_up_skips_the_start_and_settles_the_rest(self):
        self.answers = [{"up": True, "boot_id": "b9"}]
        self.try_file()
        status, body, before = self.wake()
        self.assertEqual((status, body["boot_id"], before), (200, "b9", "b9"))
        self.assertIn("was already up (its marker was stale)", body["note"])
        self.assertIn("seats were not read or changed", body["note"])
        self.assertNotIn("no seats", body["note"])             # it never read the seats, so it must not claim any
        self.assertEqual(self.events, ["exclusive"])
        self.assertFalse(self.marker_on_disk())
        rooms._arm.assert_not_called()

    def test_a_busy_letter_lock_refuses_before_the_start(self):
        held, release = threading.Event(), threading.Event()

        def hold():
            with letters.dest_lock("alpha"):
                held.set()
                release.wait(5)
        thread = threading.Thread(target=hold)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(release.set)
        self.assertTrue(held.wait(5))
        self.refused(self.wake, 409, "was not free within")
        self.assertNotIn("start", self.events)
        self.assertTrue(self.marker_on_disk())


class StartRoute(Fixture):
    def test_start_of_a_room_with_a_valid_marker_is_wake_and_nothing_else(self):
        self.mark()
        self.answers = [DOWN]
        with mock.patch.object(rooms, "wake_core", return_value=(200, {"woke": True}, None)) as wake:
            self.assertEqual(rooms.run_lifecycle(self.server, "start", "alpha"), (200, {"woke": True}, None))
        wake.assert_called_once_with(self.server, self.entry)
        self.assertNotIn("start", self.events)

    def test_start_of_an_unmarked_room_answers_as_before(self):
        self.answers = [DOWN]
        with mock.patch.object(rooms, "wake_core") as wake:
            self.assertEqual(rooms.run_lifecycle(self.server, "start", "alpha"), (200, {"room": self.entry}, None))
        wake.assert_not_called()
        self.assertEqual(self.events, ["exclusive", "start"])
        rooms._arm.assert_called_once_with("arm_start", "alpha", 8791, None, None)

    def test_start_of_a_room_whose_marker_will_not_read_starts_normally_and_leaves_it(self):
        (self.home / parked.NAME).write_text('{"v": 2}', encoding="utf-8")
        self.answers = [DOWN]
        with mock.patch.object(rooms, "wake_core") as wake:
            self.assertEqual(rooms.run_lifecycle(self.server, "start", "alpha")[0], 200)
        wake.assert_not_called()
        self.assertTrue(self.marker_on_disk())

    def test_stop_answers_are_unchanged(self):
        status, body, before = rooms.run_lifecycle(self.server, "stop", "alpha")
        self.assertEqual((status, before), (200, "b1"))
        self.assertEqual(body, {"room": self.entry, "stopped": True, "proof": "task Disabled; port refuses"})
        self.assertEqual(self.events, ["exclusive", "drain", "stop", "proof"])
        self.assertFalse(self.marker_on_disk())


class Guards(Fixture):
    def setUp(self):
        super().setUp()
        self.patch(room_tasks.registry, "get", lambda room_id: self.entry)
        self.status = self.patch(room_tasks, "status", return_value={"up": False})
        self.patch(room_tasks, "read_receipt", return_value=None)
        self.run = self.patch(room_tasks, "_run", return_value={"running": False})
        self.write_receipt = self.patch(room_tasks, "_write_receipt")

    def test_a_valid_marker_on_a_down_room_refuses_by_name_and_names_wake(self):
        self.mark()
        with self.assertRaisesRegex(room_tasks.RoomTaskError, "room alpha is parked; Wake it first, then restart it"):
            room_tasks.refuse_if_parked("alpha", "restart it")

    def test_no_marker_passes_and_never_reads_the_status(self):
        room_tasks.refuse_if_parked("alpha", "restart it")
        self.status.assert_not_called()

    def test_a_marker_on_a_room_that_answers_its_port_is_stale_and_never_refuses(self):
        self.mark()
        self.status.return_value = {"up": True}
        room_tasks.refuse_if_parked("alpha", "restart it")

    def test_a_marker_that_is_there_but_will_not_read_refuses_on_a_down_room(self):
        (self.home / parked.NAME).write_text('{"v": 2}', encoding="utf-8")
        with self.assertRaisesRegex(room_tasks.RoomTaskError, "park marker will not read"):
            room_tasks.refuse_if_parked("alpha", "restart it")

    def test_a_status_read_that_fails_is_not_a_pass(self):
        self.mark()
        self.status.side_effect = room_tasks.RoomTaskError("status unreadable")
        with self.assertRaisesRegex(room_tasks.RoomTaskError, "status unreadable"):
            room_tasks.refuse_if_parked("alpha", "restart it")

    def test_both_restarts_refuse_inside_their_lock_before_any_side_effect(self):
        self.mark()
        for verb in (room_tasks.launch_restart, room_tasks.cli_restart):
            with self.subTest(verb=verb.__name__):
                with self.assertRaisesRegex(room_tasks.RoomTaskError, "is parked; Wake it first"):
                    verb("alpha")
                self.run.assert_not_called()
                self.write_receipt.assert_not_called()

    def test_a_restart_of_an_unmarked_room_goes_on_to_its_helper_check(self):
        self.run.return_value = {"running": True}
        with self.assertRaisesRegex(room_tasks.RoomTaskError, "restart helper for room alpha is already running"):
            room_tasks.launch_restart("alpha")

    def test_a_move_of_a_parked_room_is_refused_before_the_stop(self):
        self.mark()
        self.answers = [DOWN]
        self.patch(rooms.registry, "check_move", return_value=("old", "new"))
        self.patch(rooms.room_tasks, "stop")
        self.refused(lambda: rooms.move_home_core(self.server, "alpha"), 409, "is parked; Wake it first", "Nothing was moved")
        rooms.room_tasks.stop.assert_not_called()


class RoomRow(Fixture):
    def row(self, identity):
        with mock.patch.object(switchboard.local_http, "identity", return_value=identity):
            return switchboard.room_row(self.entry)

    def test_a_down_room_with_a_valid_marker_carries_parked_since_and_by(self):
        self.mark()
        row = self.row(None)
        self.assertEqual((row["parked"], row["up"], row["error"]), ({"since": 900.5, "by": "jake"}, False, None))

    def test_no_marker_an_unreadable_marker_and_a_room_that_answers_carry_no_parked_key(self):
        self.assertNotIn("parked", self.row(None))
        (self.home / parked.NAME).write_text('{"v": 2}', encoding="utf-8")
        unusable = self.row(None)
        self.assertNotIn("parked", unusable)
        self.assertIn(parked.NAME, unusable["park_marker_error"])
        self.mark()
        self.assertNotIn("parked", self.row({"room_id": "alpha", "boot_id": "b1", "code_ref": "abc"}))

    def test_a_port_with_no_answer_in_time_carries_the_marker_and_keeps_its_error(self):
        self.mark()
        with mock.patch.object(switchboard.local_http, "identity", side_effect=TimeoutError("timed out")):
            row = switchboard.room_row(self.entry)
        self.assertEqual((row["parked"], row["up"], row["unanswered"]), ({"since": 900.5, "by": "jake"}, False, True))
        self.assertIn("gave no answer", row["error"])
        for identity in ({"side_effect": OSError("reset")}, {"return_value": {"room_id": "beta"}}):     # any other error reads no marker
            with mock.patch.object(switchboard.local_http, "identity", **identity):
                self.assertNotIn("parked", switchboard.room_row(self.entry))


class FakeOcc:
    def __init__(self, seated=None, launching=(), broken=False):
        self.seated, self.starting, self.broken = seated or {}, set(launching), broken

    def launching(self, chair):
        return chair in self.starting

    def ref(self, chair):
        return object() if chair in self.seated else None

    def state(self, chair):
        if self.broken:
            raise RuntimeError("roster read failed")
        return self.seated[chair]


class FakeApprovals:
    def __init__(self, held=None, rows=()):
        self.held = held or {}
        self.seams = types.SimpleNamespace(open_rows=lambda: list(rows))

    def outstanding(self, chair):
        return self.held.get(chair, 0)


def world(seated=None, held=None, launching=(), rows=(), requests=(), decisions=(), queued=0, owed=(), guest_names=(), **over):
    """A clear room by default; `over` swaps a whole part (srv or room attribute) for a test's own."""
    srv = types.SimpleNamespace(approvals=FakeApprovals(held, rows), requests=types.SimpleNamespace(snapshot=lambda strict=False: list(requests)),
                                guests=types.SimpleNamespace(names=lambda strict=False: list(guest_names), park_hold=lambda name: "is mid-turn"))
    room = types.SimpleNamespace(occupancy=FakeOcc(seated, launching), fable=types.SimpleNamespace(open_decisions=lambda: list(decisions),
                                                                                                    work=types.SimpleNamespace(qsize=lambda: queued)),
                                 runner_poll=types.SimpleNamespace(owed=lambda: list(owed)))
    for key, value in over.items():
        setattr(room if key in ("occupancy", "fable", "runner_poll") else srv, key, value)
    return srv, room


def raiser(exc):
    def fail(*args, **kwargs):
        raise exc
    return fail


class Gate(unittest.TestCase):
    CHAIRS = ["oc", "eng1"]

    def block(self, srv, room):
        return park_gate.block(srv, room, "alpha", self.CHAIRS)

    def test_a_clear_room_names_every_item_it_checked_and_nothing_else(self):
        self.assertEqual(self.block(*world(seated={"oc": "idle"})), CLEAR)
        self.assertEqual(park_gate.ITEMS, parked.GATE_ITEMS)

    def test_an_idle_chair_that_holds_an_approval_is_busy(self):
        got = self.block(*world(seated={"oc": "idle"}, held={"oc": 2}))
        self.assertEqual((got["busy"], got["unknown"]), (["seats: oc has 2 approval(s) held or not yet run"], []))

    def test_a_working_chair_is_busy_and_a_vacant_chair_being_started_is_busy(self):
        got = self.block(*world(seated={"oc": "busy"}, launching=("eng1",)))
        self.assertEqual(got["busy"], ["seats: eng1 is being started", "seats: oc is busy"])

    def test_a_vacant_chair_is_not_asked_for_a_state_or_an_approval(self):
        self.assertEqual(self.block(*world(held={"eng1": 4}))["busy"], [])

    def test_a_seated_chair_whose_state_cannot_be_read_is_unknown_never_idle(self):
        for occ in (FakeOcc({"oc": None}), FakeOcc({"oc": "idle"}, broken=True)):
            with self.subTest(occ=occ.seated):
                got = self.block(*world(occupancy=occ))
                self.assertEqual(got["busy"], [])
                self.assertEqual(len(got["unknown"]), 1)
                self.assertTrue(got["unknown"][0].startswith("seats: "))

    def test_seam_runs_that_are_open_or_without_a_receipt_each_hold(self):
        rows = [{"nonce": "a" * 16, "wt": "C:/w/one", "state": "open"}, {"nonce": "b" * 16, "wt": "C:/w/two", "state": "no_receipt"}]
        self.assertEqual(self.block(*world(rows=rows))["busy"], ["seams: seam run aaaaaaaa on C:/w/one is open",
                                                                 "seams: seam run bbbbbbbb on C:/w/two is no_receipt"])

    def test_a_handoff_request_in_any_state_but_a_terminal_one_holds(self):
        reqs = [{"id": "rq1", "state": "accepted"}, {"id": "rq2", "state": "wrapped"}, {"id": "rq3", "state": "failed"}]
        self.assertEqual(self.block(*world(requests=reqs))["busy"], ["handoffs: handoff request rq1 is accepted"])

    def test_a_fable_decision_without_an_outcome_and_a_queued_item_each_hold(self):
        got = self.block(*world(decisions=[{"id": "fd1"}], queued=2))
        self.assertEqual(got["busy"], ["fable: Fable decision fd1 has no outcome", "fable: 2 Fable item(s) queued"])

    def test_a_runner_request_without_a_result_holds_and_a_guest_and_the_phone_door_each_hold(self):
        got = self.block(*world(owed=["n" * 20], guest_names=["briefcx"], remote=types.SimpleNamespace(port=7000)))
        self.assertEqual(got["busy"], ["runner: runner request nnnnnnnn has no result yet", "guests: guest briefcx is mid-turn",
                                       "phone: the phone door is on (port 7000)"])

    def test_a_gone_seat_does_not_hold_the_park_but_its_held_approval_still_does(self):
        self.assertEqual(self.block(*world(seated={"oc": "gone"})), CLEAR)
        got = self.block(*world(seated={"oc": "gone"}, held={"oc": 1}))
        self.assertEqual(got["busy"], ["seats: oc has 1 approval(s) held or not yet run"])

    def test_a_gone_seat_and_two_registered_idle_guests_read_clear(self):       # dtf's shape, room:1527084
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        registry = Guests(Store(), None, directory=pathlib.Path(tmp.name), sessions=pathlib.Path(tmp.name) / "sessions")
        jsonstore.write_atomic(registry.path, {
            "cxdtf": {"revoked_at": None, "epoch": 1, "wake": {"kind": "codex_queue", "thread": "0" * 8 + "-0000-0000-0000-" + "0" * 12}},
            "cxismorecapable": {"revoked_at": None, "epoch": 1}})
        srv, room = world(seated={"oc": "gone"})
        srv.guests = registry
        self.assertEqual(self.block(srv, room), CLEAR)

    def test_a_revoked_guest_does_not_hold_the_park_and_one_that_just_called_does(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        registry = Guests(None, None, directory=pathlib.Path(tmp.name), clock=lambda: 1000.0)
        jsonstore.write_atomic(registry.path, {"gone": {"revoked_at": 5}, "here": {"revoked_at": None}})
        registry.last_seen.update(gone=990.0, here=990.0)
        srv, room = world()
        srv.guests = registry
        self.assertEqual(self.block(srv, room)["busy"], ["guests: guest here called this room 10 s ago"])

    def test_the_phone_check_reads_the_live_door_and_not_the_saved_port(self):
        with mock.patch.object(remote, "load_port", return_value=7000):        # saved for the next start, nothing listening now
            self.assertEqual(self.block(*world())["busy"], [])

    def test_every_source_that_raises_is_unknown_by_name_and_the_rest_still_answer(self):
        breaks = {"seats": {"occupancy": None}, "seams": {"approvals": None}, "handoffs": {"requests": types.SimpleNamespace(snapshot=raiser(ValueError("torn")))},
                  "fable": {"fable": None}, "runner": {"runner_poll": types.SimpleNamespace(owed=raiser(OSError("db locked")))},
                  "guests": {"guests": types.SimpleNamespace(names=raiser(ValueError("bad registry")))}}
        for item, over in breaks.items():
            with self.subTest(item=item):
                got = self.block(*world(seated={"oc": "busy"}, **over))
                self.assertEqual([u.split(":")[0] for u in got["unknown"]].count(item), 1, got)
                self.assertEqual(got["checked"], ITEMS)
        door_with_no_port = world(remote=types.SimpleNamespace())             # a live door that cannot be read
        self.assertEqual([u.split(":")[0] for u in self.block(*door_with_no_port)["unknown"]], ["phone"])

    def test_a_block_with_an_unknown_item_refuses_the_park(self):
        got = self.block(*world(runner_poll=types.SimpleNamespace(owed=raiser(OSError("db locked")))))
        self.assertIn("Not parked", parked.gate_refusal({"mode": "dormant", "park": got}))
        self.assertIn("runner: OSError: db locked (cannot be checked)", parked.gate_refusal({"mode": "dormant", "park": got}))

    def test_configured_chairs_are_every_chair_of_the_arc_or_of_no_arc_vacant_or_not(self):
        cfg = types.SimpleNamespace(chairs={"oc": 1, "eng": 1, "other": 1}, arc_of=lambda name: {"oc": "alpha", "eng": None, "other": "beta"}[name])
        with mock.patch.object(park_gate.roomconfig, "current", return_value=cfg):
            self.assertEqual(park_gate.configured_chairs("alpha"), ["oc", "eng"])


class Readers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)

    def requests(self, doc=None, text=None, name="requests.json"):
        path = self.root / name
        if doc is not None:
            jsonstore.write_atomic(path, doc)
        if text is not None:
            path.write_text(text, encoding="utf-8")
        return requests_mod.Requests(None, None, None, path=path, docs=self.root / "docs")

    def test_strict_snapshot_reads_the_whole_store_and_a_store_never_written_is_no_requests(self):
        self.assertEqual(self.requests().snapshot(strict=True), [])
        got = self.requests({"requests": {"a": {"id": "a", "state": "accepted"}, "b": {"id": "b", "state": "wrapped"}}}).snapshot(strict=True)
        self.assertEqual(sorted(r["id"] for r in got), ["a", "b"])

    def test_strict_snapshot_refuses_a_store_that_is_corrupt_or_malformed_where_the_default_reads_it_as_empty(self):
        for n, text in enumerate(('{"requests": ', '{"requests": []}', '{"requests": {"a": 3}}', '[]')):
            with self.subTest(text=text):
                reqs = self.requests(text=text, name=f"bad{n}.json")
                with self.assertRaises((ValueError, OSError)):
                    reqs.snapshot(strict=True)
                if n == 0:
                    self.assertEqual(reqs.snapshot(), [])        # the default read keeps its old forgiving shape

    def test_the_default_snapshot_is_unchanged(self):
        self.assertEqual(self.requests({"requests": {"a": {"id": "a"}}}).snapshot(), [{"id": "a"}])
        self.assertEqual(self.requests(name="never.json").snapshot(), [])

    def ledger(self, rows=None, text=None, name="seam_runs.json"):
        path = self.root / name
        if rows is not None:
            jsonstore.write_atomic(path, {"seq": len(rows), "rows": rows})
        if text is not None:
            path.write_text(text, encoding="utf-8")
        return seam_gate.Ledger(path)

    def run_row(self, nonce, state, wt="C:/w/one"):
        return {"nonce": nonce, "wt": wt, "state": state, "chair": "eng", "seq": 1}

    def test_the_seam_ledger_holds_open_and_no_receipt_independently_and_frees_reported(self):
        rows = {n: self.run_row(n, s) for n, s in (("n1", "open"), ("n2", "no_receipt"), ("n3", "reported"))}
        self.assertEqual(sorted(r["nonce"] for r in self.ledger(rows).open_rows()), ["n1", "n2"])

    def test_a_ledger_never_written_is_no_run_ever_issued(self):
        self.assertEqual(self.ledger().open_rows(), [])

    def test_a_ledger_that_is_corrupt_or_has_a_malformed_row_raises_and_is_never_clear(self):
        bad = (self.ledger(text='{"rows": ', name="l0.json"), self.ledger(text='{"rows": []}', name="l1.json"),
               self.ledger({"n1": {"nonce": "n1", "wt": "C:/w", "state": "weird"}}, name="l2.json"),
               self.ledger({"n1": {"nonce": 5, "wt": "C:/w", "state": "open"}}, name="l3.json"), self.ledger({"n1": "open"}, name="l4.json"))
        for ledger in bad:
            with self.subTest(path=ledger.path):
                with self.assertRaises((ValueError, OSError)):
                    ledger.open_rows()

    def poll(self, submits, results=(), no_results=()):
        def event(nonce, rowid):
            return {"ts": "2026-12-11T13:00:00Z", "meta": {"nonce": nonce}, "source": {"rowid": rowid}}
        by = {"runner_submit": submits, "runner_result": results, "runner_no_result": no_results}
        rows, rowid = {}, 0
        for kind, nonces in by.items():
            rows[kind] = []
            for nonce in nonces:
                rowid += 1
                rows[kind].append(event(nonce, rowid))
        def read(kind, arc=None, floor_rowid=0):
            return [ev for ev in rows[kind] if ev["source"]["rowid"] > floor_rowid]
        return runner_poll.RunnerPoll(types.SimpleNamespace(by_kind=read), None, "alpha")

    def test_a_runner_request_is_owed_until_a_result_or_a_no_result_is_logged(self):
        self.assertEqual(self.poll(["n1", "n2", "n3", "n4"], results=["n1"], no_results=["n2"]).owed(), ["n3", "n4"])
        self.assertEqual(self.poll(["n1"], results=["n1"]).owed(), [])
        self.assertEqual(self.poll([]).owed(), [])

    def test_a_runner_log_that_cannot_be_read_raises(self):
        with self.assertRaises(OSError):
            runner_poll.RunnerPoll(types.SimpleNamespace(by_kind=raiser(OSError("db locked"))), None, "alpha").owed()


class ExportSection(ExportBase):
    def test_the_state_export_carries_the_park_block_the_room_built(self):
        self.assertEqual(ex.state(self.store, ARC, park=lambda: CLEAR)["park"], CLEAR)

    def test_a_daemon_with_no_park_callable_says_so_and_the_gate_refuses_it(self):
        section = ex.state(self.store, ARC)["park"]
        self.assertEqual(section, {"unknown": "this daemon reports no park block"})
        self.assertIn("reports no park block", parked.gate_refusal({"mode": "dormant", "park": section}))

    def test_a_block_that_cannot_be_built_is_named_in_problems_and_refuses(self):
        out = ex.state(self.store, ARC, park=raiser(ValueError("x")))
        self.assertEqual(out["park"], {"unknown": "park could not be built (ValueError)"})
        self.assertIn("park: ValueError", out["problems"])
        self.assertIn("reports no park block", parked.gate_refusal({"mode": "dormant", "park": out["park"]}))


if __name__ == "__main__":
    unittest.main()
