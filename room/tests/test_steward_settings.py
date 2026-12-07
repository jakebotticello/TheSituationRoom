"""orch#66 / P23-7: the Steward's settings file, its one reader and the switchboard's GET and POST /api/steward/settings.

    python -m unittest room.tests.test_steward_settings
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import resolve, steward_settings as settings, switchboard, switchboard_steward


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = pathlib.Path(tmp.name) / "steward" / "settings.json"

    def write(self, text):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(text, encoding="utf-8")

    def test_no_file_is_the_owners_defaults_and_says_so(self):
        got = settings.load(self.file)
        self.assertEqual((got.values, got.source), ({"checkin_min": 30, "grace_min": 10}, "default"))
        self.assertEqual(got.as_dict(), {"checkin_min": 30, "grace_min": 10, "source": "default"})

    def test_a_good_file_is_read_fresh_on_every_call(self):
        self.write('{"checkin_min": 45, "grace_min": 5}')
        self.assertEqual(settings.load(self.file).as_dict(), {"checkin_min": 45, "grace_min": 5, "source": "file"})
        self.write('{"checkin_min": 60, "grace_min": 5}')
        self.assertEqual(settings.load(self.file).values["checkin_min"], 60)

    def test_a_bad_file_is_named_never_the_defaults(self):
        for text, said in (("not json", "not valid JSON"), ("[]", "must be a JSON object"),
                           ('{"checkin_min": 30}', "missing 'grace_min'"),
                           ('{"checkin_min": 30, "grace_min": 10, "x": 1}', "unknown key 'x'"),
                           ('{"checkin_min": true, "grace_min": 10}', "checkin_min must be a whole number"),
                           ('{"checkin_min": 30.0, "grace_min": 10}', "checkin_min must be a whole number"),
                           ('{"checkin_min": "30", "grace_min": 10}', "checkin_min must be a whole number"),
                           ('{"checkin_min": 4, "grace_min": 10}', "from 5 to 240"),
                           ('{"checkin_min": 241, "grace_min": 10}', "from 5 to 240"),
                           ('{"checkin_min": 30, "grace_min": 0}', "from 1 to 60"),
                           ('{"checkin_min": 30, "grace_min": 61}', "from 1 to 60")):
            self.write(text)
            with self.assertRaises(settings.SettingsError, msg=text) as caught:
                settings.load(self.file)
            self.assertIn(said, str(caught.exception), text)
            self.assertIn(str(self.file), str(caught.exception), text)

    def test_an_unreadable_file_is_named(self):
        self.write('{"checkin_min": 30, "grace_min": 10}')
        with mock.patch.object(pathlib.Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(settings.SettingsError, r"unreadable \(PermissionError\)"):
                settings.load(self.file)

    def test_the_bounds_edges_are_accepted(self):
        for body in ({"checkin_min": 5, "grace_min": 1}, {"checkin_min": 240, "grace_min": 60}):
            self.assertEqual(settings.validate(body), body)

    def test_save_validates_writes_and_answers_with_what_reads_back(self):
        got = settings.save({"grace_min": 15, "checkin_min": 20}, self.file)
        self.assertEqual(got.as_dict(), {"checkin_min": 20, "grace_min": 15, "source": "file"})
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8")), {"checkin_min": 20, "grace_min": 15})
        with self.assertRaisesRegex(settings.SettingsError, "the request has the unknown key 'extra'"):
            settings.save({"checkin_min": 20, "grace_min": 15, "extra": 1}, self.file)
        self.assertEqual(settings.load(self.file).values, {"checkin_min": 20, "grace_min": 15})     # a refused save leaves the file

    def test_the_file_lives_under_the_steward_folder_outside_every_secret_root(self):
        self.assertEqual(settings.settings_path(), resolve.steward_dir() / "settings.json")
        self.assertEqual(resolve.steward_dir().name, "steward")
        self.assertNotIn(resolve.real(str(resolve.steward_dir())), resolve.secret_roots())


class Routes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = pathlib.Path(tmp.name) / "steward" / "settings.json"
        patch = mock.patch.object(settings, "settings_path", return_value=self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, handler, body=None, caller=switchboard.Machine()):
        request = switchboard.Request("POST" if body is not None else "GET", "/api/steward/settings", {}, {}, None,
                                      body.encode() if isinstance(body, str) else json.dumps(body).encode() if body is not None else b"")
        status, _headers, raw = handler(request, caller)
        return status, json.loads(raw)

    def test_both_routes_are_registered_machine_only(self):
        seen = []
        switchboard_steward.add_routes(lambda method, path, handler, auth: seen.append((method, path, auth)))
        self.assertIn(("GET", "/api/steward/settings", "machine"), seen)
        self.assertIn(("POST", "/api/steward/settings", "machine"), seen)
        for caller in (None, switchboard.Room("alpha")):
            self.assertEqual(self.call(switchboard_steward.settings_get, caller=caller)[0], 401)
            self.assertEqual(self.call(switchboard_steward.settings_post, {"checkin_min": 20, "grace_min": 5}, caller=caller)[0], 401)
        self.assertFalse(self.file.exists())

    def test_get_answers_the_defaults_then_what_was_saved(self):
        self.assertEqual(self.call(switchboard_steward.settings_get), (200, {"checkin_min": 30, "grace_min": 10, "source": "default"}))
        self.assertEqual(self.call(switchboard_steward.settings_post, {"checkin_min": 20, "grace_min": 5}),
                         (200, {"checkin_min": 20, "grace_min": 5, "source": "file"}))
        self.assertEqual(self.call(switchboard_steward.settings_get), (200, {"checkin_min": 20, "grace_min": 5, "source": "file"}))

    def test_a_bad_body_is_refused_by_name_and_writes_nothing(self):
        for body, said in (({"checkin_min": 20}, "takes ['checkin_min', 'grace_min']"),
                           ({"checkin_min": 20, "grace_min": 5, "x": 1}, "does not handle ['x']"),
                           ({"checkin_min": 20, "grace_min": 90}, "grace_min must be a whole number of minutes from 1 to 60"),
                           ({"checkin_min": False, "grace_min": 5}, "checkin_min must be a whole number"),
                           ("not json", "takes a JSON object")):
            status, out = self.call(switchboard_steward.settings_post, body)
            self.assertEqual(status, 400, body)
            self.assertIn(said, out["error"], body)
        self.assertFalse(self.file.exists())

    def test_a_bad_file_is_a_named_503_never_the_defaults(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text('{"checkin_min": 30}', encoding="utf-8")
        status, out = self.call(switchboard_steward.settings_get)
        self.assertEqual(status, 503)
        self.assertIn("missing 'grace_min'", out["error"])
        self.assertNotIn("checkin_min", {k for k in out if k != "error"})

    def test_a_failed_write_is_named(self):
        with mock.patch.object(settings.jsonstore, "write_atomic", side_effect=PermissionError("denied")):
            status, out = self.call(switchboard_steward.settings_post, {"checkin_min": 20, "grace_min": 5})
        self.assertEqual((status, out), (503, {"error": "the settings file could not be written (PermissionError)"}))


if __name__ == "__main__":
    unittest.main()
