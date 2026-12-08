"""Preview onboarding (orch#480): the setup status is a pure read, nothing starts before the first provider is ready, the start is claimed
before it is made and so happens once, a failed start waits for the person's Repair, and the guard keeps a manual Resume from starting the
room ahead of its provider. Fakes stand in for the provider tools and the Create writer; the state file and create records live in a temp folder."""
import json
import os
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import create_flow, create_steps, pin_codex, switchboard_preview as po
from room.switchboard_rooms import Refusal

CREATE_ID = "a" * 32
SEED = {"state": "seeded", "create_id": CREATE_ID, "preference": "claude", "first": "claude", "auto_start": True}


class FakeError(Exception):
    def __init__(self, hint):
        super().__init__(hint)
        self.hint = hint


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        for patcher in (mock.patch.object(po, "state_path", lambda: root / "preview_setup.json"),
                        mock.patch.dict(po._LOGINS, clear=True),         # the sign-in times are module state: no test inherits another's
                        mock.patch.object(po, "_INSTALLING", set()),
                        mock.patch.object(create_steps, "STORE", create_flow.Store(root / "creates")),
                        mock.patch.object(po, "ensure_poller")):       # no thread: a test drives tick itself
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = root
        self.probes = {"claude": "signed_out", "codex": "signed_out"}
        self.pins = {"claude": True, "codex": True}
        self.logins, self.resumes, self.installs = [], [], []
        self.seed = dict(SEED)
        self.resume_view = {"outcome": "waiting", "steps": []}
        self.resume_raises = None
        self.deps = po.Deps(probe=lambda p: self.probes[p], start_login=self.logins.append, install_step=self.installs.append,
                            read_seed=lambda: self.seed, pin_ready=lambda p: self.pins[p], resume=self.resume, register=self.register,
                            errors=(FakeError,))
        self.registered, self.register_answer = [], "written"

    def register(self, provider):
        self.registered.append((provider, len(self.resumes)))      # how many starts had run when it was written
        return self.register_answer

    def resume(self, server, create_id):
        self.resumes.append(create_id)
        time.sleep(0.01)                                   # a real writer takes time: concurrent callers overlap
        if self.resume_raises:
            raise self.resume_raises
        return self.resume_view

    def state(self):
        return po._snapshot(CREATE_ID)

    def put_record(self, outcome_steps):
        create_steps.STORE.save({"create_id": CREATE_ID, "room_id": "tsar", "form": {}, "watch": None, "ts": 0,
                                 "steps": [{"step": name, "state": state, "reason": None, "echo": None, "prompt": None, "attempt": 0, "ts": None}
                                           for name, state in outcome_steps]})


class Status(Base):
    def test_no_seed_is_a_named_404(self):
        self.seed = None
        with self.assertRaises(Refusal) as caught:
            po.status_core(self.deps)
        self.assertEqual(caught.exception.status, 404)

    def test_a_seed_that_disagrees_is_a_named_500(self):
        self.seed = dict(SEED, preference="codex", first="claude")
        with self.assertRaises(Refusal) as caught:
            po.status_core(self.deps)
        self.assertEqual(caught.exception.status, 500)

    def test_status_is_a_pure_read(self):
        status = po.status_core(self.deps)
        self.assertEqual((status["state"], status["intent"], status["navigate"], status["activation"], status["repair"]), ("signed_out", False, False, "none", False))
        self.assertFalse(po.state_path().exists())
        self.assertEqual((self.logins, self.resumes, self.installs), ([], [], []))

    def test_both_lists_both_providers_and_the_first_decides(self):
        self.seed = dict(SEED, preference="both", first="claude")
        self.probes = {"claude": "signed_in", "codex": "missing_cli"}
        status = po.status_core(self.deps)
        self.assertEqual(status["requested"], ["claude", "codex"])
        self.assertEqual((status["providers"]["claude"]["state"], status["providers"]["codex"]["state"], status["state"]), ("ready", "missing_cli", "ready"))

    def test_a_pinned_provider_without_its_pin_is_never_ready(self):
        self.seed = dict(SEED, preference="codex", first="codex")
        self.probes["codex"] = "signed_in"
        self.pins["codex"] = False
        self.assertEqual(po.status_core(self.deps)["state"], "pin_mismatch")

    def test_a_provider_error_reads_failed_with_its_bounded_hint(self):
        def boom(provider):
            raise FakeError("not measured")
        self.deps.probe = boom
        status = po.status_core(self.deps)
        self.assertEqual((status["state"], status["reason"]), ("failed", "not measured"))

    def test_no_seeded_create_reads_preparing(self):
        self.seed = dict(SEED, create_id=None)
        self.assertEqual(po.status_core(self.deps)["state"], "preparing")

    def test_started_reads_starting_then_running_then_failed_from_the_create(self):
        po._edit(CREATE_ID, lambda data: data.update(activation="started", intent={"ts": 1}))
        self.put_record([("check", "done"), ("verify", "waiting")])
        self.assertEqual(po.status_core(self.deps)["state"], "starting")
        self.put_record([("check", "done"), ("verify", "done")])
        status = po.status_core(self.deps)
        self.assertEqual((status["state"], status["navigate"], status["room_id"]), ("running", True, "tsar"))
        self.put_record([("check", "done"), ("boot", "failed")])
        status = po.status_core(self.deps)
        self.assertEqual((status["state"], status["repair"], status["reason"]), ("failed", True, "the start stopped at step boot"))

    def test_a_state_left_by_another_create_is_not_this_ones(self):
        po._edit("b" * 32, lambda data: data.update(activation="started", intent={"ts": 1}))
        status = po.status_core(self.deps)
        self.assertEqual((status["state"], status["intent"]), ("signed_out", False))


class Connect(Base):
    def test_connect_starts_one_login_and_records_the_intent_but_starts_nothing(self):
        out = po.connect_core(None, "claude", self.deps)
        self.assertEqual((self.logins, self.resumes), (["claude"], []))
        self.assertEqual((out["intent"], self.state()["activation"], out["state"]), (True, "none", "connecting"))

    def test_a_ready_provider_connects_without_a_login(self):
        self.probes["claude"] = "signed_in"
        out = po.connect_core(None, "claude", self.deps)
        self.assertEqual((self.logins, out["intent"]), ([], True))

    def test_a_missing_cli_is_installed_then_signed_in_then_the_intent_is_recorded(self):
        self.probes["claude"] = "missing_cli"
        self.deps.install_step = lambda provider: (self.installs.append(provider), self.probes.update(claude="signed_out"))
        out = po.connect_core(None, "claude", self.deps)
        self.assertEqual((self.installs, self.logins, out["intent"], out["state"], self.resumes), (["claude"], ["claude"], True, "connecting", []))

    def test_a_pin_setup_did_not_write_refuses_before_any_login_and_is_never_reinstalled(self):
        self.seed = dict(SEED, preference="codex", first="codex")
        for probed in ("signed_in", "signed_out"):                # a signed-in build is pin_mismatch; a signed-out one is caught by the pin check itself
            self.probes["codex"], self.pins["codex"] = probed, False
            with self.assertRaises(Refusal) as caught:
                po.connect_core(None, "codex", self.deps)
            self.assertEqual((caught.exception.status, "run Setup again" in caught.exception.message, self.installs, self.logins), (409, True, [], []))
        self.assertFalse(po.state_path().exists())

    def test_a_pinned_codex_connects_beside_a_signed_in_claude(self):
        self.seed = dict(SEED, preference="both", first="claude")
        po.connect_core(None, "codex", self.deps)
        self.probes["claude"] = "signed_in"
        po.connect_core(None, "claude", self.deps)                   # signed in, so no login; and no pin check stops it
        self.assertEqual(self.logins, ["codex"])

    def test_an_automatic_connect_claims_first_and_opens_one_login_however_often_it_is_asked(self):
        first = po.connect_core(None, "claude", self.deps, auto=True)
        self.assertEqual((first["connected"], first["auto"], first["intent"], self.logins), ("claude", True, True, ["claude"]))
        again = po.connect_core(None, "claude", self.deps, auto=True)           # a refresh, a second page or a restarted host
        self.assertEqual((again["connected"], self.logins, again["intent"]), (None, ["claude"], True))

    def test_an_automatic_connect_that_fails_stays_claimed_and_a_plain_connect_retries(self):
        self.probes["claude"] = "missing_cli"
        def boom(provider):
            raise FakeError("not built yet")
        self.deps.install_step = boom
        with self.assertRaises(Refusal):
            po.connect_core(None, "claude", self.deps, auto=True)
        self.assertEqual((po.status_core(self.deps)["auto"], self.state()["intent"], self.logins), (True, None, []))
        self.assertEqual(po.connect_core(None, "claude", self.deps, auto=True)["connected"], None)     # no second automatic attempt
        self.probes["claude"] = "signed_out"
        self.assertEqual(po.connect_core(None, "claude", self.deps)["connected"], "claude")           # the person's retry is a plain Connect
        self.assertEqual(self.logins, ["claude"])

    def test_an_automatic_connect_for_a_signed_in_first_provider_records_the_intent_without_a_login(self):
        self.probes["claude"] = "signed_in"
        out = po.connect_core(None, "claude", self.deps, auto=True)
        self.assertEqual((self.logins, out["intent"], out["state"]), ([], True, "ready"))

    def test_an_automatic_connect_is_for_the_first_provider_only(self):
        self.seed = dict(SEED, preference="both", first="claude")
        with self.assertRaises(Refusal) as caught:
            po.connect_core(None, "codex", self.deps, auto=True)
        self.assertEqual((caught.exception.status, self.logins, po.status_core(self.deps)["auto"]), (400, [], False))

    def test_an_automatic_connect_does_nothing_after_the_person_pressed_connect_or_the_room_started(self):
        po.connect_core(None, "claude", self.deps)
        self.assertEqual(po.connect_core(None, "claude", self.deps, auto=True)["connected"], None)
        self.assertEqual((self.logins, po.status_core(self.deps)["auto"]), (["claude"], False))      # nothing was claimed
        po._edit(CREATE_ID, lambda data: data.update(activation="started", intent=None))
        self.assertEqual(po.connect_core(None, "claude", self.deps, auto=True)["connected"], None)
        self.assertEqual(self.logins, ["claude"])

    def test_the_connect_route_takes_auto_as_a_boolean_and_install_takes_nothing_extra(self):
        def body(text):
            return mock.Mock(body=text.encode())
        route = "/api/preview/setup/connect"
        self.assertEqual(po._provider_body(body('{"provider": "claude", "auto": true}'), route, frozenset({"auto"})), {"provider": "claude", "auto": True})
        self.assertEqual(po._provider_body(body('{"provider": "claude"}'), route, frozenset({"auto"})), {"provider": "claude"})
        for bad in ('{"provider": "claude", "auto": "yes"}', '{"provider": "claude", "extra": 1}', '{"auto": true}'):
            with self.assertRaises(Refusal) as caught:
                po._provider_body(body(bad), route, frozenset({"auto"}))
            self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(Refusal):
            po._provider_body(body('{"provider": "claude", "auto": true}'), "/api/preview/setup/install")

    def test_an_install_that_refuses_records_no_intent_and_opens_no_login(self):
        self.probes["claude"] = "missing_cli"
        def boom(provider):
            raise FakeError("not built yet")
        self.deps.install_step = boom
        with self.assertRaises(Refusal) as caught:
            po.connect_core(None, "claude", self.deps)
        self.assertEqual((caught.exception.status, self.logins), (409, []))
        self.assertFalse(po.state_path().exists())

    def test_an_install_that_leaves_the_cli_missing_refuses(self):
        self.probes["claude"] = "missing_cli"
        with self.assertRaises(Refusal) as caught:
            po.connect_core(None, "claude", self.deps)          # the fake step changes nothing
        self.assertIn("missing_cli", caught.exception.message)
        self.assertEqual(self.logins, [])
        self.assertFalse(po.state_path().exists())

    def test_status_reads_installing_while_the_step_runs_and_a_second_install_refuses(self):
        seen = {}
        def step(provider):
            seen["status"] = po.status_core(self.deps)["providers"][provider]["state"]
            with self.assertRaises(Refusal):
                po.install_core(provider, self.deps)
        self.deps.install_step = step
        po.install_core("claude", self.deps)
        self.assertEqual(seen["status"], "installing")
        self.assertNotIn("claude", po._INSTALLING)

    def test_a_login_that_will_not_start_records_no_intent(self):
        def boom(provider):
            raise FakeError("the CLI will not start")
        self.deps.start_login = boom
        with self.assertRaises(Refusal):
            po.connect_core(None, "claude", self.deps)
        self.assertFalse(po.state_path().exists())

    def test_a_provider_outside_the_preference_is_refused(self):
        with self.assertRaises(Refusal) as caught:
            po.connect_core(None, "codex", self.deps)
        self.assertEqual(caught.exception.status, 400)

    def test_an_unseeded_create_refuses(self):
        self.seed = dict(SEED, create_id=None)
        with self.assertRaises(Refusal) as caught:
            po.connect_core(None, "claude", self.deps)
        self.assertEqual(caught.exception.status, 409)

    def test_a_second_connect_keeps_the_first_intent_and_retries_the_login(self):
        po.connect_core(None, "claude", self.deps)
        first = self.state()["intent"]
        po.connect_core(None, "claude", self.deps)
        self.assertEqual((self.state()["intent"], self.logins), (first, ["claude", "claude"]))


class Install(Base):
    def test_install_runs_the_one_step_and_echoes_the_status(self):
        out = po.install_core("claude", self.deps)
        self.assertEqual((self.installs, out["installed"]), (["claude"], "claude"))

    def test_a_step_that_refuses_is_a_named_409_with_its_hint(self):
        def boom(provider):
            raise FakeError("not built yet")
        self.deps.install_step = boom
        with self.assertRaises(Refusal) as caught:
            po.install_core("claude", self.deps)
        self.assertEqual((caught.exception.status, "not built yet" in caught.exception.message), (409, True))

    def test_a_provider_outside_the_preference_is_refused(self):
        with self.assertRaises(Refusal):
            po.install_core("codex", self.deps)
        self.assertEqual(self.installs, [])


class Activation(Base):
    def intent(self):
        po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}))

    def test_nothing_starts_before_the_provider_is_ready(self):
        self.intent()
        self.assertIsNone(po.tick(None, self.deps))
        self.probes["claude"] = "missing_cli"
        self.assertIsNone(po.tick(None, self.deps))
        self.assertEqual((self.resumes, self.state()["activation"]), ([], "none"))

    def test_nothing_starts_without_an_intent_even_when_ready(self):
        self.probes["claude"] = "signed_in"
        self.assertEqual(po.tick(None, self.deps), "idle")
        self.assertEqual(self.resumes, [])

    def test_a_ready_provider_with_an_intent_starts_the_room_once(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        self.assertEqual(po.tick(None, self.deps), "started")
        self.assertEqual(po.tick(None, self.deps), "idle")
        self.assertEqual((self.resumes, self.state()["activation"]), ([CREATE_ID], "started"))

    def test_the_canon_entry_is_written_for_the_chairs_provider_and_any_other_signed_in_one_before_the_start(self):
        self.seed = dict(SEED, preference="both", first="claude")
        self.intent()
        self.probes = {"claude": "signed_in", "codex": "signed_out"}
        self.assertEqual(po.tick(None, self.deps), "started")
        self.assertEqual(self.registered, [("claude", 0)])
        po._edit(CREATE_ID, lambda data: data.update(activation="none"))
        self.probes["codex"] = "signed_in"
        self.registered.clear()
        self.assertEqual(po.tick(None, self.deps), "started")
        self.assertEqual(self.registered, [("claude", 1), ("codex", 1)])

    def test_a_canon_entry_that_is_refused_fails_the_claim_by_name_and_starts_nothing(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        self.register_answer = "refused: Claude already has a different `tsar` entry (its Command differ)"
        self.assertEqual(po.tick(None, self.deps), "failed")
        state = self.state()
        self.assertEqual((self.resumes, state["activation"]), ([], "failed"))
        self.assertIn("`tsar` canon entry for claude was not registered", state["reason"])
        self.assertNotIn("Command", state["reason"])                  # the writer's words go to the log, not the page

    def test_a_pinned_provider_starts_nothing_until_its_pin_reads(self):
        self.seed = dict(SEED, preference="codex", first="codex")
        self.intent()
        self.probes["codex"] = "signed_in"
        self.pins["codex"] = False
        self.assertIsNone(po.tick(None, self.deps))
        self.assertEqual(self.resumes, [])

    def test_concurrent_polls_and_duplicate_callbacks_make_one_start(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        gate, words = threading.Barrier(8), []
        def poll():
            gate.wait()
            words.append(po.tick(None, self.deps))
        threads = [threading.Thread(target=poll) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.resumes), 1)
        self.assertEqual(words.count("started"), 1)
        self.assertEqual(self.state()["activation"], "started")

    def test_a_stopped_room_is_not_started_again(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        po.tick(None, self.deps)
        self.put_record([("verify", "done")])           # the room came up, and the person later stopped it: the record does not change that
        for _ in range(3):
            self.assertEqual(po.tick(None, self.deps), "idle")
        self.assertEqual(len(self.resumes), 1)

    def test_a_refused_start_fails_by_name_and_is_not_retried_silently(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        self.resume_raises = Refusal(409, "a path C:/secret/place is taken")
        self.assertEqual(po.tick(None, self.deps), "failed")
        state = self.state()
        self.assertEqual((state["activation"], state["reason"]), ("failed", "the create writer refused the start (Refusal)"))
        self.assertNotIn("secret", state["reason"])
        self.assertEqual(po.tick(None, self.deps), "idle")
        self.assertEqual(len(self.resumes), 1)

    def test_repair_re_arms_a_failed_start_and_the_next_poll_makes_it_once_more(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        self.resume_raises = Refusal(409, "taken")
        po.tick(None, self.deps)
        self.resume_raises = None
        out = po.repair_core(None, self.deps)
        self.assertEqual((out["repaired"], self.state()["activation"], self.state()["intent"] is not None), (True, "none", True))
        self.assertEqual(po.tick(None, self.deps), "started")
        self.assertEqual(len(self.resumes), 2)

    def test_repair_also_re_arms_a_start_the_writer_accepted_but_the_flow_later_failed(self):
        po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}, activation="started"))
        self.put_record([("check", "done"), ("boot", "failed")])
        self.assertTrue(po.status_core(self.deps)["repair"])
        po.repair_core(None, self.deps)
        self.assertEqual(self.state()["activation"], "none")

    def test_repair_refuses_a_started_start_whose_flow_is_not_failed(self):
        po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}, activation="started"))
        self.put_record([("check", "done"), ("verify", "waiting")])
        with self.assertRaises(Refusal):
            po.repair_core(None, self.deps)
        self.assertEqual(self.state()["activation"], "started")

    def test_repair_refuses_when_nothing_failed(self):
        with self.assertRaises(Refusal) as caught:
            po.repair_core(None, self.deps)
        self.assertEqual(caught.exception.status, 409)

    def test_a_flow_that_comes_back_failed_fails_the_claim_with_its_step(self):
        self.intent()
        self.probes["claude"] = "signed_in"
        self.resume_view = {"outcome": "failed", "steps": [{"step": "task", "state": "failed"}]}
        po.tick(None, self.deps)
        self.assertEqual((self.state()["activation"], self.state()["reason"]), ("failed", "the start stopped at step task"))

    def test_a_claim_a_crash_left_half_made_runs_the_writer_again_and_settles(self):
        po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}, activation="claimed"))
        self.assertEqual(po.tick(None, self.deps), "started")
        self.assertEqual((len(self.resumes), self.state()["activation"]), (1, "started"))

    def test_a_run_already_in_flight_makes_a_second_caller_stand_down(self):
        po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}, activation="claimed"))
        self.assertTrue(po._INFLIGHT.acquire(blocking=False))
        try:
            self.assertEqual(po.tick(None, self.deps), "busy")
        finally:
            po._INFLIGHT.release()
        self.assertEqual(self.resumes, [])

    def test_a_failed_auth_leaves_it_waiting_with_zero_starts(self):
        po.connect_core(None, "claude", self.deps)          # the sign-in opened; the person never finishes it
        for _ in range(3):
            self.assertIsNone(po.tick(None, self.deps))
        self.assertEqual((self.resumes, self.state()["activation"]), ([], "none"))


class Guard(Base):
    def test_the_preview_room_is_refused_a_resume_until_its_start_is_claimed(self):
        self.assertIn("Connect", po.resume_refusal(CREATE_ID, self.deps))
        po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}, activation="claimed"))
        self.assertIsNone(po.resume_refusal(CREATE_ID, self.deps))

    def test_an_ordinary_create_is_never_refused(self):
        self.assertIsNone(po.resume_refusal("b" * 32, self.deps))

    def test_an_install_with_no_seed_or_an_unreadable_one_refuses_nothing(self):
        self.seed = None
        self.assertIsNone(po.resume_refusal(CREATE_ID, self.deps))
        def boom():
            raise ValueError("bad seed")
        self.deps.read_seed = boom
        self.assertIsNone(po.resume_refusal(CREATE_ID, self.deps))

    def test_a_normal_installs_bundled_room_keeps_its_own_resume(self):
        self.seed = {"state": "seeded", "create_id": CREATE_ID, "preference": None, "first": None, "auto_start": None}      # the normal path's file: no preview keys
        self.assertIsNone(po.resume_refusal(CREATE_ID, self.deps))
        with self.assertRaises(Refusal) as caught:
            po.status_core(self.deps)
        self.assertEqual(caught.exception.status, 404)

    def test_a_seed_with_no_create_yet_refuses_nothing(self):
        self.seed = dict(SEED, create_id=None)
        self.assertIsNone(po.resume_refusal(CREATE_ID, self.deps))


class PinReady(unittest.TestCase):
    """Codex's pin is the machine config's codex_pin checked against the build on disk; Claude has none. Never an exception, and each answer is kept."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.config = self.dir / "config.json"
        self.exe = self.dir / "codex.exe"
        self.exe.write_bytes(b"stand-in codex")
        patcher = mock.patch.dict(os.environ, {"ROOM_MACHINE_CONFIG": str(self.config)})
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(po._PINS, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []

    def write(self, **over):
        pin = {"exe": str(self.exe), "exe_sha256": "A" * 64, "schema_sha256": "B" * 64, **over}
        self.config.write_text(json.dumps({"codex_pin": pin}), encoding="utf-8")

    def verify(self):
        self.calls.append(1)

    def test_claude_has_no_pin(self):
        self.assertTrue(po.pin_ready("claude"))

    def test_no_config_or_no_pin_is_not_ready(self):
        self.assertFalse(po.pin_ready("codex", self.verify))
        self.config.write_text("{}", encoding="utf-8")
        self.assertFalse(po.pin_ready("codex", self.verify))
        self.assertEqual(self.calls, [])

    def test_a_config_that_will_not_read_or_a_missing_exe_is_not_ready(self):
        self.config.write_text("{not json", encoding="utf-8")
        self.assertFalse(po.pin_ready("codex", self.verify))
        self.write(exe=str(self.dir / "gone.exe"))
        self.assertFalse(po.pin_ready("codex", self.verify))
        self.assertEqual(self.calls, [])

    def test_a_whole_pin_is_verified_once_and_kept(self):
        self.write()
        self.assertTrue(po.pin_ready("codex", self.verify))
        self.assertTrue(po.pin_ready("codex", self.verify))
        self.assertEqual(len(self.calls), 1)

    def test_a_build_that_disagrees_is_not_ready_and_is_not_rechecked_until_something_changes(self):
        self.write()
        def refuse():
            self.calls.append(1)
            raise pin_codex.PinCodexError("different")
        self.assertFalse(po.pin_ready("codex", refuse))
        self.assertFalse(po.pin_ready("codex", refuse))
        self.assertEqual(len(self.calls), 1)
        self.exe.write_bytes(b"a fixed build, longer")                 # the exe changed: the pin is read again
        self.assertTrue(po.pin_ready("codex", self.verify))

    def test_a_new_pin_in_the_config_is_read_without_a_restart(self):
        self.write()
        po.pin_ready("codex", self.verify)
        self.write(schema_sha256="C" * 64)
        po.pin_ready("codex", self.verify)
        self.assertEqual(len(self.calls), 2)


class Rearm(Base):
    def test_rearm_returns_the_poller_only_for_an_unsettled_intent(self):
        with mock.patch.object(po, "default_deps", return_value=self.deps):
            po.rearm(None)
            po.ensure_poller.assert_not_called()
            po._edit(CREATE_ID, lambda data: data.update(intent={"ts": 1}))
            po.rearm(None)
            self.assertEqual(po.ensure_poller.call_count, 1)
            po._edit(CREATE_ID, lambda data: data.update(activation="started"))
            po.rearm(None)
            self.assertEqual(po.ensure_poller.call_count, 1)

    def test_rearm_never_raises(self):
        with mock.patch.object(po, "default_deps", side_effect=RuntimeError("x")):
            po.rearm(None)


if __name__ == "__main__":
    unittest.main()
