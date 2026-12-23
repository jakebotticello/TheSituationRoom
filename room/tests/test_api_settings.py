"""test_api_settings.py v1.0: cockpit writer with injected credential and mode stores only."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import api_auth, api_keys, auth_mode
from room.tests.test_api_auth import DUMMY, FakeCredentials
from room.server import make_server
from room.store import Store


class Settings(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.driver = FakeCredentials()
        self.keys = api_keys.KeyStore(self.driver)
        self.modes = auth_mode.ModeStore(Path(temporary.name) / "modes.json", self.keys)
        self.settings = api_auth.Settings(self.keys, self.modes)

    def test_key_set_mode_and_clear_echo_only_confirmed_state(self):
        self.assertEqual(len(self.settings.get()["vendors"]), 2)
        result = self.settings.post({"action": "set_key", "vendor": "claude", "key": DUMMY})
        self.assertTrue(result["key_set"])
        self.assertEqual(result["auth_mode"], "sub")
        self.assertNotIn(DUMMY, json.dumps(result))
        result = self.settings.post({"action": "set_mode", "vendor": "claude", "auth_mode": "api"})
        self.assertEqual(result["auth_mode"], "api")
        result = self.settings.post({"action": "clear_key", "vendor": "claude"})
        self.assertFalse(result["key_set"])
        self.assertEqual(result["auth_mode"], "api")
        self.assertNotIn(DUMMY, json.dumps(self.settings.get()))

    def test_unknown_fields_and_invalid_actions_refuse_before_credential_reach(self):
        for body, detail in (({"action": "clear_key", "vendor": "claude", "extra": 1}, "unknown key 'extra'"),
                             ({"action": "set_mode", "vendor": "claude"}, "missing 'auth_mode'"),
                             ({"action": "set_key", "vendor": "claude"}, "missing 'key'"),
                             ({"action": "other", "vendor": "claude"}, "action must"),
                             ({"action": [], "vendor": "claude"}, "action must"),
                             ([], "JSON object")):
            with self.subTest(body=body), self.assertRaisesRegex(auth_mode.ModeError, detail):
                self.settings.post(body)
        self.assertEqual(self.driver.calls, [])

    def test_missing_key_never_reports_an_api_choice(self):
        with self.assertRaisesRegex(auth_mode.ModeError, "needs a stored key"):
            self.settings.post({"action": "set_mode", "vendor": "claude", "auth_mode": "api"})
        self.assertEqual(self.modes.load()["claude"], "sub")

    def test_codex_api_is_selectable_with_a_key_and_every_row_still_carries_api_unavailable(self):
        with self.assertRaisesRegex(auth_mode.ModeError, "needs a stored key"):
            self.settings.post({"action": "set_mode", "vendor": "codex", "auth_mode": "api"})
        self.settings.post({"action": "set_key", "vendor": "codex", "key": DUMMY})
        echo = self.settings.post({"action": "set_mode", "vendor": "codex", "auth_mode": "api"})
        self.assertEqual((echo["auth_mode"], echo["api_unavailable"]), ("api", None))
        self.assertNotIn(DUMMY, json.dumps(echo))
        self.assertEqual(self.modes.load()["codex"], "api")
        self.assertEqual([row["api_unavailable"] for row in self.settings.get()["vendors"]], [None, None])


class Route(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.driver = FakeCredentials()
        keys = api_keys.KeyStore(self.driver)
        self.settings = api_auth.Settings(keys, auth_mode.ModeStore(Path(temporary.name) / "modes.json", keys))
        patch = mock.patch.object(api_auth, "Settings", return_value=self.settings)
        patch.start()
        self.addCleanup(patch.stop)
        srv = make_server(Store(), "fake-cockpit", port=0)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{srv.server_address[1]}"
        srv.origin = self.url

    def call(self, body=None, token="fake-cockpit", origin=True):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Room-Token"] = token
        if origin:
            headers["Origin"] = self.url if origin is True else origin
        request = urllib.request.Request(self.url + "/api/provider-auth", headers=headers,
                                         data=None if body is None else json.dumps(body).encode(),
                                         method="GET" if body is None else "POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"null")

    def test_browser_token_and_exact_post_origin_gate_before_key_access(self):
        body = {"action": "set_key", "vendor": "claude", "key": DUMMY}
        self.assertEqual(self.call(token=None)[0], 403)
        for kwargs in ({"token": "fake-chair"}, {"origin": False}, {"origin": "http://elsewhere.invalid"}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.call(body, **kwargs)[0], 403)
        self.assertEqual(self.driver.calls, [])

    def test_key_entry_and_billing_round_trip_has_no_key_in_get_or_post_echo(self):
        status, result = self.call({"action": "set_key", "vendor": "claude", "key": DUMMY})
        self.assertEqual(status, 200)
        self.assertTrue(result["key_set"])
        self.assertNotIn(DUMMY, json.dumps(result))
        self.assertEqual(self.call({"action": "set_mode", "vendor": "claude", "auth_mode": "api"})[1]["auth_mode"], "api")
        status, result = self.call()
        self.assertEqual(status, 200)
        self.assertNotIn(DUMMY, json.dumps(result))
        self.assertEqual(result["vendors"][0]["auth_mode"], "api")
        self.assertIsNone(result["vendors"][0]["api_unavailable"])
        self.assertIsNone(result["vendors"][1]["api_unavailable"])
        status, result = self.call({"action": "set_mode", "vendor": "codex", "auth_mode": "api"})      # no Codex key stored: refused by name, never a 200
        self.assertEqual(status, 400)
        self.assertIn("needs a stored key", json.dumps(result))

    def test_unknown_key_is_named_without_mutating_the_store(self):
        status, result = self.call({"action": "clear_key", "vendor": "codex", "extra": 1})
        self.assertEqual(status, 400)
        self.assertIn("unknown key 'extra'", json.dumps(result))
        self.assertEqual(self.driver.calls, [])
