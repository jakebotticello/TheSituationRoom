"""P49-33: room.pin_codex writes the one `codex_pin` key, and every preflight refusal leaves the machine config byte-identical.

    python -m unittest room.tests.test_pin_codex
"""
import hashlib
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import codex, machine_config, pin_codex

SCHEMA_BYTES = b'{"schema": 1}'


def done(code=0, out="", err=""):
    return subprocess.CompletedProcess([], code, out, err)


class Pin(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.file = self.dir / "config.json"
        self.file.write_text(json.dumps({"time_zone": "UTC"}, indent=2) + "\n", encoding="utf-8")
        self.exe = self.dir / "codex.exe"
        self.exe.write_bytes(b"stand-in codex")
        self.want = {"exe": str(self.exe), "exe_sha256": hashlib.sha256(b"stand-in codex").hexdigest().upper(),
                     "schema_sha256": hashlib.sha256(SCHEMA_BYTES).hexdigest().upper()}

    def runner(self, version=(0, "codex-cli 0.164.0\n"), schema=0, npm_root=None):
        def run(argv, **_):
            if argv[1:] == ["--version"]:
                return done(version[0], version[1])
            if argv[1:3] == ["app-server", "generate-json-schema"]:
                if schema == 0:
                    (pathlib.Path(argv[argv.index("--out") + 1]) / pin_codex.SCHEMA_FILE).write_bytes(SCHEMA_BYTES)
                return done(schema, "", "no schema")
            if argv[1:] == ["root", "-g"]:
                return done(0, f"{npm_root}\n")
            raise AssertionError(argv)
        return run

    def pin(self, **kw):
        return pin_codex.run(exe=kw.pop("exe", str(self.exe)), file=self.file, runner=kw.pop("runner", None) or self.runner(), **kw)

    def refused(self, word, **kw):
        before = self.file.read_bytes()
        with self.assertRaisesRegex(pin_codex.PinCodexError, word):
            self.pin(**kw)
        self.assertEqual(self.file.read_bytes(), before)             # a preflight refusal writes nothing
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.endswith(".tmp")], [])

    def verified(self, word=None, runner=None):
        runner = runner or self.runner()
        if word is None:
            return pin_codex.verify(file=self.file, runner=runner)
        with self.assertRaisesRegex(pin_codex.PinCodexError, word):
            pin_codex.verify(file=self.file, runner=runner)

    def test_verify_passes_a_whole_pin_and_writes_nothing(self):
        self.pin()
        before = self.file.read_bytes()
        self.assertEqual(self.verified(), self.want)
        self.assertEqual(self.file.read_bytes(), before)

    def test_verify_names_what_is_off(self):
        self.verified("no Codex build is pinned")                           # no pin yet
        self.pin()
        self.verified("different protocol schema", runner=self.runner_with_schema(b'{"schema": 2}'))
        self.verified("schema generation failed", runner=self.runner(schema=1))
        self.exe.write_bytes(b"another build")
        self.verified("not the pinned build")
        self.exe.unlink()
        self.verified("is not at")

    def runner_with_schema(self, body):
        def run(argv, **_):
            (pathlib.Path(argv[argv.index("--out") + 1]) / pin_codex.SCHEMA_FILE).write_bytes(body)
            return done(0)
        return run

    def test_it_writes_the_pin_the_reader_holds_and_keeps_the_other_keys(self):
        result = self.pin()
        self.assertEqual((result["action"], result["codex_pin"], result["version"]), ("set", self.want, "0.164.0"))
        self.assertEqual(machine_config.load(self.file), {"time_zone": "UTC", "codex_pin": self.want})

    def test_the_same_pin_again_is_echoed_and_the_file_is_not_replaced(self):
        self.pin()
        before = self.file.read_bytes()
        with mock.patch("os.replace", side_effect=AssertionError("replaced")):
            self.assertEqual(self.pin()["action"], "unchanged")
        self.assertEqual(self.file.read_bytes(), before)

    def test_a_different_pin_needs_replace(self):
        other = {**self.want, "exe_sha256": "AB" * 32}
        self.file.write_text(json.dumps({"codex_pin": other}), encoding="utf-8")
        self.refused("different pin is already set")
        self.assertEqual(self.pin(replace=True)["action"], "replaced")
        self.assertEqual(machine_config.load(self.file)["codex_pin"], self.want)

    def test_each_preflight_refusal_writes_nothing(self):
        self.refused("no codex at", exe=str(self.dir / "nope.exe"))
        self.refused("does not answer --version", runner=self.runner(version=(1, "")))
        self.refused("does not answer --version", runner=self.runner(version=(0, "not a version")))
        self.refused("schema generation failed", runner=self.runner(schema=1))
        self.file.unlink()
        with self.assertRaisesRegex(pin_codex.PinCodexError, "is missing"):
            self.pin()

    def test_the_exe_is_found_under_npm_global_only_when_it_is_the_one(self):
        root = self.dir / "npm"
        (root / "@openai" / "codex" / "bin").mkdir(parents=True)
        first = root / "@openai" / "codex" / "bin" / "codex.exe"
        first.write_bytes(b"x")
        with mock.patch("room.pin_codex.shutil.which", return_value="npm.cmd"):
            self.assertEqual(pin_codex.find_exe(self.runner(npm_root=root)), str(first))
            second = root / "@openai" / "other" / "codex.exe"
            second.parent.mkdir(parents=True)
            second.write_bytes(b"y")
            with self.assertRaisesRegex(pin_codex.PinCodexError, "several codex.exe"):
                pin_codex.find_exe(self.runner(npm_root=root))
            with self.assertRaisesRegex(pin_codex.PinCodexError, "no codex.exe"):
                pin_codex.find_exe(self.runner(npm_root=self.dir / "empty"))

    def test_a_readback_that_disagrees_fails_loudly_and_says_the_file_may_have_changed(self):
        refused = machine_config.MachineConfigError("wrote codex_pin but the reader holds None")      # what set_key raises on a bad read-back
        with mock.patch.object(pin_codex.machine_config, "set_key", side_effect=refused):
            with self.assertRaisesRegex(pin_codex.PinCodexError, "may have changed"):
                self.pin()

    def test_the_local_hash_and_schema_name_match_the_rooms_own(self):
        self.assertEqual(pin_codex._sha256(self.exe), codex.sha256_file(self.exe))
        self.assertEqual(pin_codex.SCHEMA_FILE, codex.MANIFEST["schema_file"])


if __name__ == "__main__":
    unittest.main()
