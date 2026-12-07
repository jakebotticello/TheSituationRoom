"""P21-1 T1 step 4a (contract §1a): the one-time registry import copies the validated source bytes, never overwrites, and fails
loud, leaving the source the one authoritative file."""
import contextlib
import io
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import registry, registry_import


def row(room_id, port, home):
    return {"id": room_id, "display_name": room_id, "project_dir": str(pathlib.Path(home).parent / room_id),
            "arc": room_id, "port": port, "room_home": str(home), "canon_foundation": None, "hidden": False}


class Import(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name).resolve()
        self.source = self.dir / "old" / "rooms.json"
        self.dest = self.dir / "machine" / "rooms.json"
        self.source.parent.mkdir()
        self.data = {"version": 1, "rooms": {"tsar": row("tsar", 8787, self.dir / "tsar-room"),
                                             "other": row("other", 8790, self.dir / "other-room")},
                     "retired_homes": [str(self.dir / "gone-room")]}

    def write_source(self, raw=None):
        self.source.write_bytes(raw if raw is not None else json.dumps(self.data, indent=2).encode() + b"\n")
        return self.source.read_bytes()

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = registry_import.main(["--source", str(self.source), "--dest", str(self.dest), *args])
        return code, out.getvalue(), err.getvalue()

    def test_the_destination_is_the_exact_source_bytes_whatever_the_whitespace(self):
        for raw in (json.dumps(self.data).encode(),                                    # compact
                    json.dumps(self.data, indent=4).replace("\n", "\r\n").encode()):   # other indent, CRLF
            with self.subTest(raw=raw[:20]):
                self.dest.unlink(missing_ok=True)
                expected = self.write_source(raw)
                report = registry_import.import_registry(self.source, self.dest)
                self.assertEqual(self.dest.read_bytes(), expected)
                self.assertEqual(self.source.read_bytes(), expected)
                self.assertEqual((report["rooms"], report["count"]), (["other", "tsar"], 2))

    def test_retired_homes_come_across_and_the_import_is_visible_to_the_registry_reader(self):
        self.write_source()
        registry_import.import_registry(self.source, self.dest)
        self.assertEqual(registry.retired_homes(self.dest), self.data["retired_homes"])
        self.assertEqual(sorted(registry.load(self.dest)), ["other", "tsar"])

    def test_an_existing_destination_refuses_and_is_left_alone(self):
        self.write_source()
        self.dest.parent.mkdir()
        self.dest.write_bytes(b"theirs")
        with self.assertRaises(registry.RegistryError) as cm:
            registry_import.import_registry(self.source, self.dest)
        self.assertIn("never overwrites", str(cm.exception))
        self.assertEqual(self.dest.read_bytes(), b"theirs")
        self.assertEqual([p.name for p in self.dest.parent.iterdir()], ["rooms.json"])      # no temp left behind

    def test_a_missing_or_invalid_source_refuses_and_makes_nothing(self):
        with self.assertRaises(registry.RegistryError) as cm:
            registry_import.import_registry(self.dir / "absent" / "rooms.json", self.dest)
        self.assertIn("no fallback row", str(cm.exception))
        self.assertFalse((self.dir / "absent").exists())
        for raw in (b"not json", json.dumps({"version": 2, "rooms": {}}).encode(), b"\xff\xfe"):
            with self.subTest(raw=raw):
                self.write_source(raw)
                with self.assertRaises(registry.RegistryError):
                    registry_import.import_registry(self.source, self.dest)
                self.assertFalse(self.dest.exists())
                self.assertEqual(self.source.read_bytes(), raw)

    def test_a_copy_that_reads_back_different_is_deleted_and_the_source_stands(self):
        original = self.write_source()
        real = registry_import._read
        calls = []

        def torn(path):
            raw, data = real(path)
            calls.append(path)
            return (raw, data) if len(calls) < 3 else (raw + b" ", data)     # the third read is the destination read-back

        with mock.patch.object(registry_import, "_read", torn):
            with self.assertRaises(registry.RegistryError) as cm:
                registry_import.import_registry(self.source, self.dest)
        self.assertIn("read back different", str(cm.exception))
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.source.read_bytes(), original)

    def test_verify_compares_parsed_data_and_reports_both_hashes(self):
        self.write_source()
        registry_import.import_registry(self.source, self.dest)
        self.dest.write_bytes(json.dumps(self.data).encode())                       # same data, other bytes
        report = registry_import.verify(self.source, self.dest)
        self.assertEqual(report["action"], "verified")
        self.assertNotEqual(report["source_sha256"], report["dest_sha256"])

    def test_verify_names_the_room_that_differs_and_main_exits_nonzero(self):
        self.write_source()
        registry_import.import_registry(self.source, self.dest)
        self.data["rooms"]["other"]["hidden"] = True
        self.dest.write_bytes(json.dumps(self.data).encode())
        code, out, err = self.run_main("--verify")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("differ: other", err)
        self.data["rooms"]["other"]["hidden"] = False
        self.data["retired_homes"] = []
        self.dest.write_bytes(json.dumps(self.data).encode())
        self.assertIn("retired_homes", self.run_main("--verify")[2])

    def test_main_prints_the_report_and_exits_zero_then_refuses_a_second_import(self):
        self.write_source()
        code, out, _ = self.run_main()
        self.assertEqual((code, json.loads(out)["rooms"]), (0, ["other", "tsar"]))
        code, out, err = self.run_main()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("already exists", err)

    def test_the_machine_path_is_under_localappdata(self):
        with mock.patch.dict("os.environ", {"LOCALAPPDATA": str(self.dir)}):
            self.assertEqual(registry.machine_path(), self.dir / "TSaR" / "machine" / "rooms.json")


if __name__ == "__main__":
    unittest.main()
