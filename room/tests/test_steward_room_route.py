"""orch#143 S3: POST /api/steward/room on the switchboard: the builtin Steward's authority, the exact bodies, the echo, and the
restart completion verdict bound to one op. The lifecycle core and the receipt read are mocked; they have their own tests.

    python -m unittest room.tests.test_steward_room_route
"""
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import registry, switchboard, switchboard_creds as creds, switchboard_steward as route
from room.tests.switchboard_flags import FLAGS_OFF

TOKENS = {"alpha": "a" * 40, "beta": "b" * 40, "steward": "s" * 40}
RID = "0123456789abcdef0123456789abcdef"
OP = "fedcba9876543210fedcba9876543210"
CID = "aabbccddeeff00112233445566778899"
ROWS = {name: {"id": name, "arc": name.upper(), "port": 9000 + i} for i, name in enumerate(("alpha", "beta"))}


class Route(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.homes = {name: root / "rooms" / name for name in TOKENS}
        for home in self.homes.values():
            (home / "state").mkdir(parents=True)
        (root / "secret" / "room").mkdir(parents=True)
        for name, token in TOKENS.items():
            (root / "secret" / "room" / f"{name}.token").write_text(token, encoding="ascii")
        (self.homes["steward"] / "state" / "switchboard_outbound.token").write_text(TOKENS["steward"], encoding="ascii")
        self.rows = dict(ROWS)
        store = creds.Store(root / "secret", registered=lambda: set(self.rows), homes=lambda r: str(self.homes[r]))
        self.lifecycle = mock.Mock(return_value=(202, {"restarting": True, "op_id": OP, "room": ROWS["alpha"]}, "boot-before"))
        self.read = {"receipt": None, "live": None}
        self.create_core = mock.Mock(return_value={"room": {"id": "newroom", "port": 8801}, "task_error": None, "scaffold": None})
        self.gh_account = mock.Mock(return_value={"login": "octo-cat", "credential": "stored"})
        self.accounts = mock.Mock(return_value={"accounts": [{"label": "acct1", "owner": "acme"}]})
        self.creates = mock.Mock(return_value={"creates": [{"create_id": CID, "room_id": "newroom", "project_dir": "C:/work/new", "outcome": "green", "ts": 1.5}], "skipped": 0})
        self.status_core = mock.Mock(return_value={"create_id": CID, "room_id": "newroom", "outcome": "waiting", "watch": None,
                                                   "steps": [{"step": "check", "state": "done"}, {"step": "verify", "state": "waiting"}]})
        self.discard_core = mock.Mock(return_value={"create_id": CID, "room_id": "newroom", "outcome": "discarded", "state": "done", "residuals": [],
                                                    "kept": ["project folder C:/work/new (holds .git; the owner removes it)"], "blocked": None, "undone": {"room": "unregistered"}})
        self.resume_core = mock.Mock(return_value={"create_id": CID, "room_id": "newroom", "outcome": "waiting", "watch": None,
                                                   "steps": [{"step": "check", "state": "done"}, {"step": "seats", "state": "done"}, {"step": "verify", "state": "waiting"}]})
        self.hide = mock.Mock(return_value=dict(ROWS["alpha"], hidden=True))
        self.configure = mock.Mock(return_value=dict(ROWS["alpha"], display_name="Alpha", canon_foundation=None))
        self.unregister = mock.Mock(return_value={"room": dict(ROWS["alpha"]), "credential": "revoked", "steward_link": {"room": "alpha", "state": "revoked", "left": []},
                                                  "note": "registration removed; files and scheduled task kept"})
        for patch in (mock.patch.object(registry, "load", lambda *a, **k: self.rows),
                      mock.patch.object(route, "run_lifecycle", self.lifecycle),
                      mock.patch.object(route, "unregister_retiring", self.unregister),
                      mock.patch.object(route, "create_core", self.create_core),
                      mock.patch.object(route, "gh_account_core", self.gh_account),
                      mock.patch.object(route, "accounts_core", self.accounts),
                      mock.patch.object(route, "creates_core", self.creates),
                      mock.patch.object(route, "create_status_core", self.status_core),
                      mock.patch.object(route, "create_discard_core", self.discard_core),
                      mock.patch.object(route, "create_resume_core", self.resume_core),
                      mock.patch.object(route, "hide_core", self.hide),
                      mock.patch.object(route, "configure_core", self.configure),
                      mock.patch.object(route, "live_receipt", lambda entry: self.read)):
            patch.start()
            self.addCleanup(patch.stop)
        self.srv = switchboard.Switchboard(port=0, credentials=store, flags=FLAGS_OFF)
        self.srv.host = types.SimpleNamespace(own_boot=lambda: "steward-boot")
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/steward/room"

    def post(self, body, room="steward"):
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {TOKENS[room]}"})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def restart(self, **over):
        return self.post({"op": "restart", "room": "alpha", "receipt_id": RID, "reason": "stuck", **over})

    def test_the_builtin_steward_restarts_a_room_and_the_answer_echoes_the_request_and_the_boot_seen_before(self):
        code, out = self.restart()
        self.assertEqual(code, 202)
        self.assertEqual({k: out[k] for k in ("op", "room", "receipt_id", "reason", "boot_id_before", "op_id")},
                         {"op": "restart", "room": "alpha", "receipt_id": RID, "reason": "stuck", "boot_id_before": "boot-before", "op_id": OP})
        self.lifecycle.assert_called_once_with(self.srv, "restart", "alpha")

    def test_the_builtin_steward_stops_a_room_through_the_shared_core_and_echoes_the_request_the_boot_seen_before_and_the_proof(self):
        """P46-23 (orch#375): op stop runs run_lifecycle's own stop, so the answer carries stopped true and the six-check proof, and no op id."""
        proved = {"room": ROWS["alpha"], "stopped": True, "proof": "six checks passed"}
        self.lifecycle.return_value = (200, proved, "boot-before")
        code, out = self.post({"op": "stop", "room": "alpha", "receipt_id": RID, "reason": "unattended walk"})
        self.assertEqual(code, 200)
        self.assertEqual({k: out[k] for k in ("op", "room", "receipt_id", "reason", "boot_id_before", "op_id")},
                         {"op": "stop", "room": "alpha", "receipt_id": RID, "reason": "unattended walk", "boot_id_before": "boot-before", "op_id": None})
        self.assertEqual(out["result"], proved)
        self.lifecycle.assert_called_once_with(self.srv, "stop", "alpha")

    def test_a_stop_refuses_the_steward_a_non_builtin_caller_and_passes_a_core_refusal_by_name(self):
        base = {"op": "stop", "room": "alpha", "receipt_id": RID, "reason": "x"}
        self.assertEqual(self.post({**base, "room": "steward"})[0], 409)
        self.assertEqual(self.post(base, room="alpha")[0], 403)
        self.lifecycle.assert_not_called()
        said = "room alpha was told to stop but is not proved stopped (a listener answers); check the room, Start re-enables it"
        self.lifecycle.side_effect = route.Refusal(409, said)
        self.assertEqual(self.post(base), (409, {"error": said}))

    def test_hide_and_configure_run_the_shared_cores_and_echo_the_request_with_no_boot_or_op_id(self):
        code, out = self.post({"op": "hide", "room": "alpha", "receipt_id": RID, "reason": "tidy", "hidden": True})
        self.assertEqual((code, out["op"], out["receipt_id"], out["boot_id_before"], out["op_id"]), (200, "hide", RID, None, None))
        self.assertIs(out["result"]["room"]["hidden"], True)
        self.hide.assert_called_once_with("alpha", True)
        code, out = self.post({"op": "configure", "room": "alpha", "receipt_id": RID, "reason": "rename",
                               "display_name": "Alpha", "canon_foundation": None})
        self.assertEqual((code, out["op"], out["boot_id_before"], out["op_id"], out["result"]["canon_effect"]), (200, "configure", None, None, "next ignition"))
        self.configure.assert_called_once_with("alpha", "Alpha", None)
        self.lifecycle.assert_not_called()

    def test_unregister_runs_the_shared_core_with_the_switchboards_server_and_echoes_the_removed_row_and_what_the_revokes_left(self):
        code, out = self.post({"op": "unregister", "room": "alpha", "receipt_id": RID, "reason": "retired"})
        self.assertEqual((code, out["op"], out["room"], out["receipt_id"], out["boot_id_before"], out["op_id"]), (200, "unregister", "alpha", RID, None, None))
        self.assertEqual((out["result"]["room"]["id"], out["result"]["credential"], out["result"]["steward_link"]["left"]), ("alpha", "revoked", []))
        self.unregister.assert_called_once_with(self.srv, "alpha")             # the server, whole: the retire step needs its delete broker as well as its credentials
        self.lifecycle.assert_not_called()
        self.unregister.return_value = {**self.unregister.return_value, "credential": "NOT revoked: disk"}      # the row is gone, the credential is not
        self.assertEqual(self.post({"op": "unregister", "room": "alpha", "receipt_id": RID, "reason": "retired"})[1]["result"]["credential"],
                         "NOT revoked: disk")

    def test_unregister_takes_only_the_common_keys_refuses_the_steward_and_its_port_and_a_non_builtin_caller_and_passes_a_core_refusal_by_name(self):
        base = {"op": "unregister", "room": "alpha", "receipt_id": RID, "reason": "x"}
        for body in ({**base, "force": True}, {**base, "hidden": True}, {k: v for k, v in base.items() if k != "reason"}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post({**base, "room": "steward"})[0], 409)
        self.assertEqual(self.post(base, room="alpha")[0], 403)
        self.rows["gamma"] = {"id": "gamma", "arc": "GAMMA", "port": 8781}
        code, out = self.post({**base, "room": "gamma"})
        self.assertEqual(code, 409)
        self.assertIn("Steward's own port 8781", out["error"])
        self.unregister.assert_not_called()
        self.unregister.side_effect = route.Refusal(409, "room alpha is not provably down (up=True); stop it and try again")
        self.assertEqual(self.post(base), (409, {"error": "room alpha is not provably down (up=True); stop it and try again"}))

    def test_registry_ops_take_exact_keys_refuse_the_steward_and_its_port_and_pass_a_core_refusal_by_name(self):
        base = {"room": "alpha", "receipt_id": RID, "reason": "x"}
        cases = [{"op": "hide", **base},                                                          # no hidden
                 {"op": "hide", **base, "hidden": True, "display_name": "A"},                    # a configure key on a hide
                 {"op": "configure", **base, "display_name": "A"},                               # no canon_foundation
                 {"op": "configure", **base, "canon_foundation": None},                          # no display_name
                 {"op": "configure", **base, "display_name": "A", "canon_foundation": None, "hidden": False},
                 {"op": "restart", **base, "hidden": True}]
        for body in cases:
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post({"op": "hide", **dict(base, room="steward"), "hidden": True})[0], 409)
        self.rows["gamma"] = {"id": "gamma", "arc": "GAMMA", "port": 8781}
        code, out = self.post({"op": "hide", **dict(base, room="gamma"), "hidden": True})
        self.assertEqual(code, 409)
        self.assertIn("Steward's own port 8781", out["error"])
        self.hide.assert_not_called()
        self.configure.assert_not_called()
        self.hide.side_effect = route.Refusal(404, "unknown room alpha")
        self.assertEqual(self.post({"op": "hide", **base, "hidden": True}), (404, {"error": "unknown room alpha"}))

    # P23-267: op mode asks the room to set its OWN mode over its link; this process writes nothing in that room's home.
    STORED = {"mode": "dormant", "since": 1, "by": "steward", "source": "state"}

    def mode_body(self, **over):
        return {"op": "mode", "room": "alpha", "receipt_id": RID, "reason": "idle it", "mode": "dormant", **over}

    def set_mode(self, status=200, answer=None, **kw):
        answer = {"receipt": {"id": RID}, "mode": self.STORED} if answer is None else answer
        return mock.patch.object(route.steward_link, "set_mode", return_value=(status, answer, RID), **kw)

    def test_mode_asks_the_room_to_set_its_own_and_echoes_the_request_with_no_boot_or_op_id(self):
        with self.set_mode() as setter:
            code, out = self.post(self.mode_body())
        self.assertEqual((code, out["op"], out["room"], out["receipt_id"], out["reason"], out["boot_id_before"], out["op_id"]),
                         (200, "mode", "alpha", RID, "idle it", None, None))
        self.assertEqual((out["result"]["room"]["id"], out["result"]["mode"]), ("alpha", self.STORED))
        setter.assert_called_once_with("alpha", "dormant", RID)
        self.lifecycle.assert_not_called()

    def test_mode_takes_exact_keys_refuses_an_unknown_mode_by_name_the_steward_its_port_and_a_non_builtin_caller_and_calls_nothing(self):
        cases = [{k: v for k, v in self.mode_body().items() if k != "mode"}, self.mode_body(hidden=True), self.mode_body(force=True),
                 {k: v for k, v in self.mode_body().items() if k != "reason"}, {k: v for k, v in self.mode_body().items() if k != "receipt_id"},
                 self.mode_body(mode="sleepy"), self.mode_body(mode=None), self.mode_body(mode=["live"]), self.mode_body(mode="DORMANT")]
        with self.set_mode() as setter:
            for body in cases:
                code, out = self.post(body)
                self.assertEqual(code, 400, body)
            self.assertIn("one of ['live', 'away', 'dormant']", self.post(self.mode_body(mode="sleepy"))[1]["error"])
            self.assertEqual(self.post(self.mode_body(room="steward"))[0], 409)
            self.assertEqual(self.post(self.mode_body(), room="alpha")[0], 403)
            self.rows["gamma"] = {"id": "gamma", "arc": "GAMMA", "port": 8781}
            code, out = self.post(self.mode_body(room="gamma"))
            self.assertEqual(code, 409)
            self.assertIn("Steward's own port 8781", out["error"])
        setter.assert_not_called()

    def test_a_room_that_answers_a_4xx_is_a_409_nothing_changed_and_an_old_daemon_is_named(self):
        for status, answer, said in ((404, {"error": "refused", "detail": "no such route"}, "older daemon"), (400, {"detail": "bad"}, "bad"),
                                     (403, {"error": "refused", "detail": "a steward link credential is required"}, "credential"), (409, [], "no detail")):
            with self.subTest(status=status), self.set_mode(status, answer):
                code, out = self.post(self.mode_body())
            self.assertEqual(code, 409)
            self.assertIn(said, out["error"])
            self.assertIn("nothing was changed", out["error"])

    def test_a_room_5xx_may_follow_the_write_so_it_is_a_502_may_have_changed_never_nothing_changed(self):
        """revw3 HOLD 1421883: Mode.set writes mode.json before it records the event, so a post-write failure reaches the Steward as a 500."""
        post_write = {"error": "refused", "detail": "the mode change failed (OSError); the room's mode may or may not have changed, read it"}
        for status, answer in ((500, post_write), (500, []), (503, {"error": "mode not running"}), (502, {}), (504, {"detail": "slow"})):
            with self.subTest(status=status), self.set_mode(status, answer):
                code, out = self.post(self.mode_body())
            self.assertEqual(code, 502)
            self.assertIn(f"answered {status}", out["error"])
            self.assertIn("may have changed", out["error"])
            self.assertIn("room_state", out["error"])
            self.assertNotIn("nothing was changed", out["error"])

    def test_a_200_that_does_not_echo_the_receipt_the_mode_and_a_stored_read_is_a_502_unknown(self):
        bad = [{"receipt": {"id": OP}, "mode": self.STORED}, {"receipt": {"id": RID}, "mode": {**self.STORED, "mode": "away"}},
               {"receipt": {"id": RID}, "mode": {**self.STORED, "source": "default"}}, {"receipt": {"id": RID}, "mode": {**self.STORED, "source": "error"}},
               {"receipt": {"id": RID}, "mode": "dormant"}, {"receipt": {"id": RID}}, {"mode": self.STORED}, {"receipt": RID, "mode": self.STORED}, {}]
        for answer in bad:
            with self.subTest(answer=answer), self.set_mode(200, answer):
                code, out = self.post(self.mode_body())
            self.assertEqual(code, 502)
            self.assertIn("without the expected echo", out["error"])
            self.assertIn("room_state", out["error"])
        with self.set_mode(200, []):      # not even an object
            self.assertEqual(self.post(self.mode_body())[0], 502)

    def test_a_link_failure_before_anything_left_is_a_409_and_one_that_had_begun_to_leave_is_a_502_may_have_changed(self):
        refused = route.steward_link.StewardLinkError("unreachable", "room alpha is not running")
        sent = route.steward_link.StewardLinkError("timeout", "room alpha gave no answer within 15 s (mode response)", maybe_sent=True)
        with self.set_mode(side_effect=refused):
            code, out = self.post(self.mode_body())
        self.assertEqual(code, 409)
        self.assertIn("not running", out["error"])
        self.assertIn("nothing was changed", out["error"])
        with self.set_mode(side_effect=sent):
            code, out = self.post(self.mode_body())
        self.assertEqual(code, 502)
        self.assertIn("may have changed", out["error"])
        self.assertNotIn("nothing was changed", out["error"])

    def test_create_runs_the_shared_core_on_only_the_registry_fields_and_the_answer_names_the_room_it_made(self):
        body = {"op": "create", "receipt_id": RID, "reason": "new", "display_name": "New", "project_dir": "C:/work/new", "arc": "newroom", "scaffold": True}
        code, out = self.post(body)
        self.assertEqual((code, out["op"], out["room"], out["receipt_id"], out["boot_id_before"], out["op_id"]), (200, "create", "newroom", RID, None, None))
        self.assertEqual(out["result"]["room"]["id"], "newroom")
        self.create_core.assert_called_once_with({"display_name": "New", "project_dir": "C:/work/new", "arc": "newroom", "scaffold": True},
                                                  self.srv.credentials, self.srv.fleet_rows)     # orch#152: the server's own, so the core can arm the watcher
        self.lifecycle.assert_not_called()

    def test_create_takes_exact_keys_names_no_room_needs_the_steward_and_passes_a_core_refusal_by_name(self):
        base = {"op": "create", "receipt_id": RID, "reason": "x", "display_name": "N", "project_dir": "C:/work/n"}
        cases = [{k: v for k, v in base.items() if k != "project_dir"}, {k: v for k, v in base.items() if k != "display_name"},
                 {k: v for k, v in base.items() if k != "reason"}, {**base, "room": "alpha"}, {**base, "port": 9000}, {**base, "hidden": True}]
        for body in cases:
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post(base, room="alpha")[0], 403)
        self.create_core.assert_not_called()
        self.create_core.side_effect = route.Refusal(400, "project_dir is already registered: C:/work/n")
        self.assertEqual(self.post(base), (400, {"error": "project_dir is already registered: C:/work/n"}))      # a refusal with no create_id carries no such key

    def test_a_create_with_every_form_field_reaches_the_shared_core_whole(self):
        """P46-13: the route already took each CREATE_FIELDS key; the tool now sends them, so the whole form lands in create_core unchanged."""
        form = {"display_name": "New", "project_dir": "C:/work/new", "canon_foundation": "C:/canon/A", "arc": "newroom", "scaffold": True, "start_now": False,
                "owner": "octo", "repo": "new", "git_name": "Octo Cat", "git_email": "octo@example.com", "gh_confirm": {"login": "octo-cat"}, "account": "main",
                "roster": ["DESK"], "desk_grants": ["delete"], "guest": "briefcx", "guest_thread": "t1", "oc_vendor": "codex"}
        self.assertEqual(set(form), route.CREATE_FIELDS)
        code, out = self.post({"op": "create", "receipt_id": RID, "reason": "new", **form})
        self.assertEqual((code, out["op"], out["room"]), (200, "create", "newroom"))
        self.create_core.assert_called_once_with(form, self.srv.credentials, self.srv.fleet_rows)

    def test_gh_account_is_a_read_with_no_room_and_no_receipt_and_answers_the_cores_login_and_credential_word_only(self):
        code, out = self.post({"op": "gh_account"})
        self.assertEqual((code, out), (200, {"op": "gh_account", "result": {"login": "octo-cat", "credential": "stored"}}))
        self.gh_account.assert_called_once_with()
        for body in ({"op": "gh_account", "room": "alpha"}, {"op": "gh_account", "reason": "x"}, {"op": "gh_account", "receipt_id": RID}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post({"op": "gh_account"}, room="alpha")[0], 403)
        self.assertEqual(self.gh_account.call_count, 1)
        self.gh_account.side_effect = route.Refusal(409, "gh_not_logged_in: gh is not logged in")
        self.assertEqual(self.post({"op": "gh_account"}), (409, {"error": "gh_not_logged_in: gh is not logged in"}))
        for core in (self.lifecycle, self.create_core, self.hide, self.configure, self.unregister):
            core.assert_not_called()

    def test_accounts_is_a_read_of_exactly_op_and_answers_the_cores_rows_or_its_named_refusal(self):
        """orch#363: the same label+owner list the form's dropdown reads; no room, receipt or reason, and an unreadable list is the core's named 502."""
        code, out = self.post({"op": "accounts"})
        self.assertEqual((code, out), (200, {"op": "accounts", "result": {"accounts": [{"label": "acct1", "owner": "acme"}]}}))
        self.accounts.assert_called_once_with()
        for body in ({"op": "accounts", "room": "alpha"}, {"op": "accounts", "reason": "x"}, {"op": "accounts", "receipt_id": RID},
                     {"op": "accounts", "owner": "acme"}):
            code, out = self.post(body)
            self.assertEqual(code, 400, body)
            self.assertIn("does not handle", out["error"])
        self.assertEqual(self.post({"op": "accounts"}, room="alpha")[0], 403)
        self.assertEqual(self.accounts.call_count, 1)
        self.accounts.side_effect = route.Refusal(502, "accounts: the steward room answered 409 with no usable account list")
        self.assertEqual(self.post({"op": "accounts"}), (502, {"error": "accounts: the steward room answered 409 with no usable account list"}))
        for core in (self.lifecycle, self.create_core, self.hide, self.configure, self.unregister):
            core.assert_not_called()

    def test_creates_is_a_read_of_exactly_op_and_answers_the_cores_rows_or_its_named_refusal(self):
        """P46-22: the recent creates with their full ids; no room, receipt, reason or create_id, a non-Steward caller is refused, and an unreadable
        records folder is the core's named refusal, never an empty list."""
        code, out = self.post({"op": "creates"})
        self.assertEqual((code, out), (200, {"op": "creates", "result": self.creates.return_value}))
        self.creates.assert_called_once_with()
        for body in ({"op": "creates", "room": "alpha"}, {"op": "creates", "reason": "x"}, {"op": "creates", "receipt_id": RID}, {"op": "creates", "create_id": CID}):
            code, out = self.post(body)
            self.assertEqual(code, 400, body)
            self.assertIn("does not handle", out["error"])
        self.assertEqual(self.post({"op": "creates"}, room="alpha")[0], 403)
        self.assertEqual(self.creates.call_count, 1)
        self.creates.side_effect = route.Refusal(500, "the create records will not list (PermissionError)")
        self.assertEqual(self.post({"op": "creates"}), (500, {"error": "the create records will not list (PermissionError)"}))
        for core in (self.lifecycle, self.create_core, self.hide, self.configure, self.unregister):
            core.assert_not_called()

    def test_create_status_answers_the_shared_cores_view_for_that_id_whatever_shape_it_has(self):
        """The core (switchboard_rooms.create_status_core, tested there) decides record view, retained receipt or flagged `discard`; the route repeats it."""
        code, out = self.post({"op": "create_status", "create_id": CID})
        self.assertEqual((code, out["op"], out["create_id"]), (200, "create_status", CID))
        self.status_core.assert_called_once_with(CID)
        self.assertEqual((out["result"]["create_id"], out["result"]["outcome"], [s["step"] for s in out["result"]["steps"]]), (CID, "waiting", ["check", "verify"]))
        self.status_core.return_value = self.discard_core.return_value      # a discarded create: the retained receipt answers
        self.assertEqual(self.post({"op": "create_status", "create_id": CID})[1]["result"]["outcome"], "discarded")

    def test_discard_runs_the_shared_core_with_the_server_and_the_id_and_echoes_the_request_with_no_room_boot_or_op(self):
        code, out = self.post({"op": "discard", "create_id": CID, "receipt_id": RID, "reason": "stuck create"})
        self.assertEqual((code, out["op"], out["create_id"], out["receipt_id"], out["reason"], out["boot_id_before"], out["op_id"]),
                         (200, "discard", CID, RID, "stuck create", None, None))
        self.assertEqual((out["result"]["outcome"], out["result"]["residuals"]), ("discarded", []))
        self.discard_core.assert_called_once_with(self.srv, CID)
        self.assertNotIn("room", out)
        for core in (self.lifecycle, self.create_core, self.unregister, self.hide, self.configure):
            core.assert_not_called()

    def test_discard_takes_exact_keys_with_no_room_needs_the_steward_and_passes_a_core_refusal_by_name_with_its_create_id(self):
        base = {"op": "discard", "create_id": CID, "receipt_id": RID, "reason": "x"}
        for body in ({k: v for k, v in base.items() if k != "create_id"}, {k: v for k, v in base.items() if k != "receipt_id"},
                     {k: v for k, v in base.items() if k != "reason"}, {**base, "room": "alpha"}, {**base, "force": True}, {**base, "create_id": "abc"},
                     {**base, "create_id": CID.upper()}, {**base, "create_id": 5}, {**base, "receipt_id": "short"}, {**base, "reason": ""}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post(base, room="alpha")[0], 403)
        self.discard_core.assert_not_called()
        self.discard_core.side_effect = route.Refusal(409, "a step of this create is running now; try again when it settles", CID)
        self.assertEqual(self.post(base), (409, {"error": "a step of this create is running now; try again when it settles", "create_id": CID}))
        self.discard_core.side_effect = None
        self.discard_core.return_value = {**self.discard_core.return_value, "outcome": "discarded_partial", "state": "partial",      # a final receipt's repeat returns it again
                                          "residuals": [{"what": "credential: NOT revoked", "owner": "Stew", "next": "revoke both copies"}]}
        for _ in range(2):
            self.assertEqual(self.post(base)[1]["result"]["outcome"], "discarded_partial")

    def test_resume_runs_the_shared_core_with_the_server_and_the_id_only_and_echoes_the_request_with_no_room_boot_or_op(self):
        """P46-17: the core is called with no adopt, so its default False holds; the answer is the flow's view, not a receipt."""
        code, out = self.post({"op": "resume", "create_id": CID, "receipt_id": RID, "reason": "retry seats"})
        self.assertEqual((code, out["op"], out["create_id"], out["receipt_id"], out["reason"], out["boot_id_before"], out["op_id"]),
                         (200, "resume", CID, RID, "retry seats", None, None))
        self.assertEqual((out["result"]["create_id"], out["result"]["outcome"], [s["step"] for s in out["result"]["steps"]]), (CID, "waiting", ["check", "seats", "verify"]))
        self.resume_core.assert_called_once_with(self.srv, CID)
        self.assertNotIn("room", out)
        for core in (self.lifecycle, self.create_core, self.unregister, self.hide, self.configure, self.discard_core):
            core.assert_not_called()

    def test_resume_takes_exact_keys_refuses_adopt_by_name_needs_the_steward_and_passes_a_core_refusal_by_name(self):
        base = {"op": "resume", "create_id": CID, "receipt_id": RID, "reason": "x"}
        for body in ({k: v for k, v in base.items() if k != "create_id"}, {k: v for k, v in base.items() if k != "receipt_id"},
                     {k: v for k, v in base.items() if k != "reason"}, {**base, "room": "alpha"}, {**base, "adopt": True}, {**base, "adopt": False},
                     {**base, "create_id": "abc"}, {**base, "create_id": 5}, {**base, "reason": ""}):
            self.assertEqual(self.post(body)[0], 400, body)
        code, out = self.post({**base, "adopt": True})
        self.assertIn("adopt", out["error"])      # refused by name: The owner's own pass, never a Steward field
        self.assertEqual(self.post(base, room="alpha")[0], 403)
        self.resume_core.assert_not_called()
        self.resume_core.side_effect = route.Refusal(409, f"create {CID} is being discarded; repeat Discard to finish it", CID)
        self.assertEqual(self.post(base), (409, {"error": f"create {CID} is being discarded; repeat Discard to finish it", "create_id": CID}))

    def test_create_status_takes_exact_keys_needs_the_steward_and_passes_an_unknown_id_by_name(self):
        for body in ({"op": "create_status"}, {"op": "create_status", "create_id": "abc"}, {"op": "create_status", "create_id": CID.upper()},
                     {"op": "create_status", "create_id": CID, "room": "alpha"}, {"op": "create_status", "create_id": CID, "receipt_id": RID},
                     {"op": "create_status", "create_id": 5}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post({"op": "create_status", "create_id": CID}, room="alpha")[0], 403)
        self.status_core.assert_not_called()
        self.status_core.side_effect = route.Refusal(404, f"no create record {CID}")
        self.assertEqual(self.post({"op": "create_status", "create_id": CID}), (404, {"error": f"no create record {CID}"}))

    def test_a_create_refusal_that_came_from_a_record_carries_its_create_id_back_to_the_steward(self):
        base = {"op": "create", "receipt_id": RID, "reason": "x", "display_name": "N", "project_dir": "C:/work/n"}
        self.create_core.side_effect = route.Refusal(409, "the remote step failed (create abc)", OP)
        self.assertEqual(self.post(base), (409, {"error": "the remote step failed (create abc)", "create_id": OP}))

    def test_only_the_builtin_steward_credential_confers_authority(self):
        self.assertEqual(self.post({"op": "restart", "room": "beta", "receipt_id": RID, "reason": "x"}, room="alpha")[0], 403)
        self.lifecycle.assert_not_called()

    def test_a_registered_legacy_steward_row_is_refused_though_its_token_is_a_valid_room_credential(self):
        self.rows["steward"] = {"id": "steward", "arc": "STEWARD", "port": 8781}      # Store.room accepts it as a registered room
        code, out = self.restart()
        self.assertEqual(code, 403)
        self.assertIn("registered room named steward", out["error"])
        self.lifecycle.assert_not_called()

    def test_no_composed_host_up_is_refused(self):
        for host in (None, types.SimpleNamespace(own_boot=lambda: None)):
            self.srv.host = host
            code, out = self.restart()
            self.assertEqual(code, 403, host)
            self.assertIn("no composed Steward host", out["error"])
        self.lifecycle.assert_not_called()

    def test_a_token_that_is_not_the_builtin_copy_is_refused_even_as_the_steward_id(self):
        (self.homes["steward"] / "state" / "switchboard_outbound.token").write_text("x" * 40, encoding="ascii")
        self.assertEqual(self.restart()[0], 401)
        self.lifecycle.assert_not_called()

    def test_the_steward_is_never_a_target_and_bodies_take_exact_keys(self):
        self.assertEqual(self.restart(room="steward")[0], 409)
        cases = [{"op": "restart", "room": "alpha", "receipt_id": RID},                              # no reason
                 {"op": "restart", "room": "alpha", "receipt_id": RID, "reason": "  "},
                 {"op": "restart", "room": "alpha", "receipt_id": RID, "reason": "x" * 201},
                 {"op": "restart", "room": "alpha", "receipt_id": "abc", "reason": "x"},
                 {"op": "restart", "room": "alpha", "receipt_id": RID, "reason": "x", "force": True},
                 {"op": "stop", "room": "alpha", "receipt_id": RID},                                  # P46-23: a stop takes the common four and nothing else
                 {"op": "stop", "room": "alpha", "receipt_id": RID, "reason": "x", "hidden": True},
                 {"op": "stop", "room": "alpha", "receipt_id": "abc", "reason": "x"},
                 {"op": "status", "room": "alpha", "receipt_id": RID},
                 {"op": "reboot", "room": "alpha"}, {}]
        for body in cases:
            code, out = self.post(body)
            self.assertEqual(code, 400, body)
            self.assertIn("error", out)
        self.lifecycle.assert_not_called()

    def test_a_room_on_the_steward_port_is_refused_for_every_op_before_the_core_runs(self):
        self.rows["gamma"] = {"id": "gamma", "arc": "GAMMA", "port": 8781}            # a registry row can hold 8781 under any other id
        for op in ("start", "restart", "stop"):
            code, out = self.post({"op": op, "room": "gamma", "receipt_id": RID, "reason": "x"})
            self.assertEqual(code, 409, op)
            self.assertIn("Steward's own port 8781", out["error"])
        self.lifecycle.assert_not_called()

    def test_a_refusal_from_the_lifecycle_core_is_a_named_answer_not_a_success(self):
        self.lifecycle.side_effect = route.Refusal(409, "room alpha is not provably on its port")
        code, out = self.restart()
        self.assertEqual((code, out), (409, {"error": "room alpha is not provably on its port"}))

    def test_status_is_a_fresh_read_that_takes_no_receipt_and_binds_completion_to_the_op(self):
        self.read = {"receipt": {"room_id": "alpha", "op_id": OP, "state": "ok", "boot_id": "new", "old_boot_id": "old"},
                     "live": {"room_id": "alpha", "boot_id": "new"}}
        code, out = self.post({"op": "status", "room": "alpha", "op_id": OP, "before": "old"})
        self.assertEqual((code, out["completion"], out["op_id"]), (200, "ok", OP))
        code, out = self.post({"op": "status", "room": "alpha"})
        self.assertEqual((code, out["completion"]), (200, None))
        self.lifecycle.assert_not_called()


class Completion(unittest.TestCase):
    live = {"room_id": "alpha", "boot_id": "new"}

    def receipt(self, **over):
        return {"room_id": "alpha", "op_id": OP, "state": "ok", "boot_id": "new", "old_boot_id": "old", **over}

    def verdict(self, receipt=None, live=None, before="old", op=OP):
        return route.completion(self.receipt() if receipt is None else receipt, self.live if live is None else live, "alpha", op, before)

    def test_ok_needs_this_ops_ok_receipt_a_new_boot_and_the_live_boot_equal_to_it(self):
        self.assertEqual(self.verdict(), "ok")

    def test_a_later_operations_receipt_or_a_third_boot_is_superseded_never_this_ops_success(self):
        self.assertEqual(self.verdict(receipt=self.receipt(op_id="1" * 32)), "superseded")
        self.assertEqual(self.verdict(live={"room_id": "alpha", "boot_id": "third"}), "superseded")

    def test_unproved_new_boot_or_unreadable_state_is_unknown(self):
        self.assertEqual(self.verdict(receipt=self.receipt(boot_id="old")), "unknown")                # boot equals the old one
        self.assertEqual(self.verdict(before="new"), "unknown")                                       # the caller already saw this boot
        self.assertEqual(route.completion(None, self.live, "alpha", OP, "old"), "unknown")
        self.assertEqual(route.completion(self.receipt(room_id="beta"), self.live, "alpha", OP, "old"), "unknown")
        self.assertEqual(self.verdict(live={"room_id": "beta", "boot_id": "new"}), "unknown")
        self.assertEqual(self.verdict(receipt=self.receipt(state="weird")), "unknown")
        self.assertEqual(route.completion(self.receipt(), None, "alpha", OP, "old"), "unknown")
        self.assertEqual(self.verdict(live={}), "unknown")

    def test_in_flight_and_failed_receipts_are_pending_and_failed(self):
        for state in ("accepted", "running"):
            self.assertEqual(self.verdict(receipt=self.receipt(state=state)), "pending")
        self.assertEqual(self.verdict(receipt=self.receipt(state="failed")), "failed")


if __name__ == "__main__":
    unittest.main()
