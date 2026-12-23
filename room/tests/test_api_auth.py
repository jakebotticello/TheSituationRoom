"""test_api_auth.py v1.2: fake-store proofs for API credentials and per-room billing mode."""
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from room import api_keys, auth_mode


DUMMY = "inert-probe-value"
STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


class Missing(Exception):
    winerror = 1168


class FakeCredentials:
    def __init__(self):
        self.rows = {}
        self.calls = []

    def CredRead(self, target, kind, flags):
        self.calls.append(("read", target, kind, flags))
        if target not in self.rows:
            raise Missing()
        return dict(self.rows[target])

    def CredWrite(self, row, flags):
        value = row["CredentialBlob"]
        if not isinstance(value, str):
            raise TypeError("CredentialBlob must be Unicode text")
        blob = value.encode("utf-16-le")
        if len(blob) > 2560:
            raise ValueError("CredentialBlob exceeds the native byte limit")
        self.calls.append(("write", row["TargetName"], flags))
        self.rows[row["TargetName"]] = {**row, "CredentialBlob": blob, "LastWritten": STAMP}

    def CredDelete(self, target, kind, flags):
        self.calls.append(("delete", target, kind, flags))
        if target not in self.rows:
            raise Missing()
        del self.rows[target]


class Keys(unittest.TestCase):
    def setUp(self):
        self.driver = FakeCredentials()
        self.keys = api_keys.KeyStore(self.driver)

    def test_absence_is_explicit_and_clear_is_idempotent(self):
        wanted = {"vendor": "claude", "key_set": False, "updated_at": None, "max_chars": 1280}
        self.assertEqual(self.keys.status("claude"), wanted)
        self.assertFalse(self.keys.is_set("claude"))
        self.assertEqual(self.keys.clear_key("claude"), wanted)
        with self.assertRaisesRegex(api_keys.KeyStoreError, "needs a stored key"):
            self.keys.for_spawn("claude")

    def test_settings_set_read_and_clear_never_return_the_value(self):
        for vendor in api_keys.TARGETS:
            with self.subTest(vendor=vendor):
                view = self.keys.set_key(vendor, DUMMY)
                self.assertEqual(view, {"vendor": vendor, "key_set": True, "updated_at": STAMP.isoformat(), "max_chars": 1280})
                self.assertNotIn(DUMMY, json.dumps(view))
                self.assertTrue(self.keys.is_set(vendor))
                self.assertEqual(self.keys.status(vendor), view)
                self.assertEqual(self.keys.for_spawn(vendor), DUMMY)
                self.assertFalse(self.keys.clear_key(vendor)["key_set"])

    def test_fixed_product_targets_have_current_user_persistence(self):
        self.keys.set_key("claude", DUMMY)
        self.keys.set_key("codex", DUMMY + "-other")
        self.assertEqual(set(self.driver.rows), {"TSaR/anthropic_api_key", "TSaR/openai_api_key"})
        for row in self.driver.rows.values():
            self.assertEqual((row["Type"], row["Persist"], row["UserName"]), (1, 2, "TSaR"))
        self.keys.clear_key("claude")
        self.assertEqual(self.keys.for_spawn("codex"), DUMMY + "-other")

    def test_native_boundary_requires_text_and_returns_utf16le_bytes(self):
        target = api_keys.TARGETS["claude"]
        with self.assertRaises(TypeError):
            self.driver.CredWrite({"TargetName": target, "CredentialBlob": DUMMY.encode("ascii")}, 0)
        self.assertEqual(self.driver.rows, {})
        self.keys.set_key("claude", DUMMY)
        self.assertEqual(self.driver.rows[target]["CredentialBlob"], DUMMY.encode("utf-16-le"))
        self.assertEqual(self.keys.for_spawn("claude"), DUMMY)

    def test_native_blob_byte_limit_accepts_1280_ascii_and_refuses_1281_before_driver(self):
        value = "a" * 1280
        self.keys.set_key("claude", value)
        self.assertEqual(len(self.driver.rows[api_keys.TARGETS["claude"]]["CredentialBlob"]), 2560)
        self.assertEqual(self.keys.for_spawn("claude"), value)
        self.driver.calls.clear()
        with self.assertRaisesRegex(api_keys.KeyStoreError, "2560-byte limit"):
            self.keys.set_key("claude", value + "a")
        self.assertEqual(self.driver.calls, [])

    def test_invalid_vendor_or_value_reaches_no_backend(self):
        for vendor in ("openai", "", None, [], "claude/other"):
            for operation in (self.keys.status, self.keys.clear_key, self.keys.is_set, self.keys.for_spawn):
                with self.assertRaises(api_keys.KeyStoreError):
                    operation(vendor)
        for value in (None, "", "has space", "a\n", "a\0b", "\u00e9", "a" * 1281):
            with self.assertRaises(api_keys.KeyStoreError):
                self.keys.set_key("claude", value)
        self.assertEqual(self.driver.calls, [])

    def test_unreadable_is_not_treated_as_absent_and_native_errors_are_hidden(self):
        for method, action in (("CredRead", lambda: self.keys.status("claude")),
                               ("CredWrite", lambda: self.keys.set_key("claude", DUMMY)),
                               ("CredDelete", lambda: self.keys.clear_key("claude"))):
            with self.subTest(method=method), mock.patch.object(self.driver, method, side_effect=RuntimeError(DUMMY)):
                with self.assertRaises(api_keys.KeyStoreError) as caught:
                    action()
                self.assertNotIn(DUMMY, str(caught.exception))
                self.assertIsNone(caught.exception.__cause__)

    def test_malformed_stored_value_is_refused_without_echo(self):
        for row in ({}, {"CredentialBlob": "wrong-type"}, {"CredentialBlob": b""}, {"CredentialBlob": b"\xff"},
                    {"CredentialBlob": b"\x00\xd8"}, {"CredentialBlob": b"a\x00" * 1281},
                    {"CredentialBlob": b"\x80\x00"}, {"CredentialBlob": b"a\x00\x00\x00"}):
            self.driver.rows[api_keys.TARGETS["claude"]] = row
            with self.assertRaisesRegex(api_keys.KeyStoreError, "stored key is invalid"):
                self.keys.status("claude")

    def test_noop_write_and_noop_clear_fail_the_readback(self):
        with mock.patch.object(self.driver, "CredWrite"):
            with self.assertRaisesRegex(api_keys.KeyStoreError, "did not match"):
                self.keys.set_key("claude", DUMMY)
        self.keys.set_key("claude", DUMMY)
        with mock.patch.object(self.driver, "CredDelete"):
            with self.assertRaisesRegex(api_keys.KeyStoreError, "could not be confirmed"):
                self.keys.clear_key("claude")


class Modes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.file = self.root / "room-a" / "auth_mode.json"
        self.keys = api_keys.KeyStore(FakeCredentials())
        self.modes = auth_mode.ModeStore(self.file, self.keys)

    def write(self, value):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(value, encoding="utf-8")

    def test_absent_defaults_are_subscription_and_are_detached(self):
        modes = self.modes.load()
        modes["claude"] = "api"
        self.assertEqual(self.modes.load(), {"claude": "sub", "codex": "sub"})
        self.assertFalse(self.file.exists())

    def test_writer_requires_key_and_echoes_stored_mode_without_key_in_state(self):
        with self.assertRaisesRegex(auth_mode.ModeError, "needs a stored key"):
            self.modes.save({"vendor": "claude", "auth_mode": "api"})
        self.assertFalse(self.file.exists())
        self.keys.set_key("claude", DUMMY)
        echo = self.modes.save({"vendor": "claude", "auth_mode": "api"})
        self.assertEqual(echo, {"vendor": "claude", "auth_mode": "api"})
        self.assertEqual(json.loads(self.file.read_text()), {"claude": "api", "codex": "sub"})
        self.assertNotIn(DUMMY, self.file.read_text())
        self.assertNotIn(DUMMY, json.dumps(echo))

    def test_vendor_changes_preserve_other_vendor_and_other_room(self):
        for vendor in api_keys.TARGETS:
            self.keys.set_key(vendor, DUMMY)
        self.modes.save({"vendor": "claude", "auth_mode": "api"})
        self.assertEqual(self.modes.load(), {"claude": "api", "codex": "sub"})
        other = auth_mode.ModeStore(self.root / "room-b" / "auth_mode.json", self.keys)
        self.assertEqual(other.load(), {"claude": "sub", "codex": "sub"})
        self.assertTrue(other.keys.is_set("claude"))  # product key, room-local choice

    def test_clearing_a_key_does_not_silently_change_the_selected_bill(self):
        self.keys.set_key("claude", DUMMY)
        self.modes.save({"vendor": "claude", "auth_mode": "api"})
        self.keys.clear_key("claude")
        self.assertEqual(self.modes.load()["claude"], "api")
        with self.assertRaises(api_keys.KeyStoreError):
            self.keys.for_spawn("claude")
        self.assertEqual(self.modes.save({"vendor": "claude", "auth_mode": "sub"}),
                         {"vendor": "claude", "auth_mode": "sub"})

    def test_unknown_missing_or_invalid_request_is_refused_before_write(self):
        for body, message in (({"vendor": "claude", "auth_mode": "sub", "extra": 1}, "unknown key 'extra'"),
                              ({"vendor": "claude"}, "missing 'auth_mode'"),
                              ({"vendor": "other", "auth_mode": "sub"}, "vendor must"),
                              ({"vendor": "claude", "auth_mode": True}, "auth_mode must"),
                              ({"vendor": "claude", "auth_mode": DUMMY}, "auth_mode must"),
                              ([], "must be a JSON object")):
            with self.subTest(message=message), self.assertRaisesRegex(auth_mode.ModeError, message) as caught:
                self.modes.save(body)
            self.assertNotIn(DUMMY, str(caught.exception))
            self.assertFalse(self.file.exists())

    def test_bad_file_never_defaults_or_gets_silently_replaced(self):
        for text in ("bad json", "[]", '{"claude":"sub"}', '{"claude":"sub","codex":"sub","extra":1}',
                     '{"claude":"invalid","codex":"sub"}'):
            self.write(text)
            with self.assertRaises(auth_mode.ModeError):
                self.modes.load()
            with self.assertRaises(auth_mode.ModeError):
                self.modes.save({"vendor": "claude", "auth_mode": "sub"})
            self.assertEqual(self.file.read_text(), text)

    def test_external_valid_change_is_read_fresh(self):
        self.write('{"claude":"api","codex":"sub"}')
        self.assertEqual(self.modes.load()["claude"], "api")
        self.write('{"claude":"sub","codex":"api"}')
        self.assertEqual(self.modes.load(), {"claude": "sub", "codex": "api"})

    def test_api_launch_env_carries_no_key_and_never_changes_base(self):
        base = {"KEEP": "1"}
        self.keys.set_key("claude", DUMMY)
        self.modes.save({"vendor": "claude", "auth_mode": "api"})
        with mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("the value must not be read here")):
            mode, env = self.modes.for_launch("claude", base)
        self.assertEqual((mode, env), ("api", {"KEEP": "1"}))
        self.assertEqual(base, {"KEEP": "1"})

    def test_api_launch_refuses_a_missing_key_and_an_unreadable_store_before_anything_starts(self):
        self.write('{"claude":"api","codex":"sub"}')
        with self.assertRaisesRegex(auth_mode.ModeError, "needs a stored key"):
            self.modes.for_launch("claude", {})
        with mock.patch.object(self.keys, "is_set", side_effect=api_keys.KeyStoreError(DUMMY)):
            with self.assertRaisesRegex(auth_mode.ModeError, "key store is unavailable") as caught:
                self.modes.for_launch("claude", {})
        self.assertNotIn(DUMMY, str(caught.exception))

    def test_api_launch_refuses_an_env_that_already_carries_a_key_name_by_name_only(self):
        self.keys.set_key("claude", DUMMY)
        self.modes.save({"vendor": "claude", "auth_mode": "api"})
        for name in auth_mode.CLAUDE_KEY_ENV:
            with self.assertRaisesRegex(auth_mode.ModeError, name) as caught:
                self.modes.for_launch("claude", {name: DUMMY})
            self.assertNotIn(DUMMY, str(caught.exception))
        self.assertEqual(self.modes.for_launch("claude", {"ANTHROPIC_MODEL": "x"})[1], {"ANTHROPIC_MODEL": "x"})

    def test_red_control_skips_the_store_entirely_and_is_refused_elsewhere(self):
        self.write('{"claude":"api","codex":"sub"}')                      # no key stored at all
        with mock.patch.object(self.keys, "is_set", side_effect=AssertionError("red must not touch the store")), \
                mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("red must not touch the store")):
            self.assertEqual(self.modes.for_launch("claude", {"K": "1"}, key_control="red"), ("api", {"K": "1"}))
        self.assertEqual(self.keys._driver_override.calls, [])
        with self.assertRaisesRegex(auth_mode.ModeError, "key_control must be"):
            self.modes.for_launch("claude", {}, key_control="green")
        self.write('{"claude":"sub","codex":"sub"}')
        with self.assertRaisesRegex(auth_mode.ModeError, "only in api mode"):
            self.modes.for_launch("claude", {}, key_control="red")

    def test_codex_api_needs_a_stored_key_like_claude_and_no_vendor_is_unavailable(self):
        self.assertEqual(auth_mode.UNAVAILABLE, {})
        with self.assertRaisesRegex(auth_mode.ModeError, "needs a stored key"):
            self.modes.save({"vendor": "codex", "auth_mode": "api"})
        self.keys.set_key("codex", DUMMY)
        self.assertEqual(self.modes.save({"vendor": "codex", "auth_mode": "api"}), {"vendor": "codex", "auth_mode": "api"})
        with mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("for_launch only asks whether a key is set")):
            self.assertEqual(self.modes.for_launch("codex", {"KEEP": "1"}), ("api", {"KEEP": "1"}))

    def test_a_codex_api_launch_refuses_an_env_that_already_carries_a_codex_key_name_by_name_only(self):
        self.keys.set_key("codex", DUMMY)
        self.modes.save({"vendor": "codex", "auth_mode": "api"})
        for name in auth_mode.CODEX_KEY_ENV:
            with self.assertRaisesRegex(auth_mode.ModeError, name) as caught:
                self.modes.for_launch("codex", {name: DUMMY})
            self.assertNotIn(DUMMY, str(caught.exception))
        self.assertEqual(self.modes.for_launch("codex", {"ANTHROPIC_API_KEY": "x"})[1], {"ANTHROPIC_API_KEY": "x"})   # another vendor's name is not this launch's concern
        self.assertEqual(self.modes.save({"vendor": "codex", "auth_mode": "sub"}), {"vendor": "codex", "auth_mode": "sub"})
        self.assertEqual(self.modes.for_launch("codex", {"OPENAI_API_KEY": "x"}), ("sub", {"OPENAI_API_KEY": "x"}))   # Subscription preserves the env

    def test_sub_launch_injects_nothing_and_never_reads_credential_manager(self):
        base = {"KEEP": "1"}
        with mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("must not read")):
            self.assertEqual(self.modes.for_launch("claude", base), ("sub", base))
        self.assertEqual(self.keys._driver_override.calls, [])

    def test_api_pane_refusal_precedes_any_credential_read(self):
        self.write('{"claude":"api","codex":"api"}')
        with mock.patch.object(self.keys, "for_spawn", side_effect=AssertionError("must not read")):
            for vendor, pane in (("claude", "Claude terminal"), ("codex", "Codex TUI")):
                with self.assertRaisesRegex(auth_mode.ModeError, pane):
                    self.modes.for_launch(vendor, {}, unsupported=pane)

    def test_store_failure_write_failure_and_noop_cannot_report_success(self):
        with mock.patch.object(self.keys, "is_set", side_effect=api_keys.KeyStoreError(DUMMY)):
            with self.assertRaisesRegex(auth_mode.ModeError, "key store is unavailable") as caught:
                self.modes.save({"vendor": "claude", "auth_mode": "api"})
            self.assertNotIn(DUMMY, str(caught.exception))
        with mock.patch.object(auth_mode.jsonstore, "write_atomic", side_effect=PermissionError(DUMMY)):
            with self.assertRaisesRegex(auth_mode.ModeError, "could not be written"):
                self.modes.save({"vendor": "claude", "auth_mode": "sub"})
        with mock.patch.object(auth_mode.jsonstore, "write_atomic"):
            with self.assertRaisesRegex(auth_mode.ModeError, "could not be confirmed"):
                self.modes.save({"vendor": "claude", "auth_mode": "sub"})


if __name__ == "__main__":
    unittest.main()
