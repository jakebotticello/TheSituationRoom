"""orch#53 S3: the canon config import. Byte equality, the floor file's rename, no overwrite, both-or-neither, --verify, and a corrupt
source refused with nothing created. Everything runs in temp dirs: nothing under c:\\claude-MCP and nothing in the live machine folder."""
import contextlib
import io
import json
import pathlib
import tempfile
import unittest

from room import canon_import
from room.registry_import import RegistryError

SOURCES = {"proj": {"root": "c:/somewhere/proj", "serve_dirs": ["canon"]}}
FLOOR = {"_comment": "x", "floor": ["universal/OWNER-RULES.md"], "resend_every_n_anchors": 2}


class Import(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.sources, self.floor, self.dest = base / "canon_sources.json", base / "anchor_floor.json", base / "machine"
        self.sources.write_bytes(b'{ "proj": {"root": "c:/somewhere/proj",\r\n "serve_dirs": ["canon"]} }\n')     # odd whitespace: bytes, not re-dumped
        self.floor.write_text(json.dumps(FLOOR), encoding="utf-8")

    def run_import(self, *extra):
        return canon_import.main(["--sources", str(self.sources), "--floor", str(self.floor), "--dest-dir", str(self.dest), *extra])

    def test_it_publishes_both_files_byte_for_byte_and_renames_the_floor(self):
        self.assertEqual(self.run_import(), 0)
        self.assertEqual((self.dest / "canon_sources.json").read_bytes(), self.sources.read_bytes())
        self.assertEqual((self.dest / "canon_floor.json").read_bytes(), self.floor.read_bytes())
        self.assertFalse((self.dest / "anchor_floor.json").exists())
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()), ["canon_floor.json", "canon_sources.json"])      # no temp left

    def test_an_occupied_destination_is_never_overwritten_and_the_other_file_is_not_left_behind(self):
        self.dest.mkdir()
        (self.dest / "canon_floor.json").write_text("mine", encoding="utf-8")
        with self.assertRaisesRegex(RegistryError, "already exists"):
            canon_import.import_config(self.sources, self.floor, self.dest)
        self.assertEqual((self.dest / "canon_floor.json").read_text(encoding="utf-8"), "mine")
        self.assertFalse((self.dest / "canon_sources.json").exists())
        self.assertEqual(self.run_import(), 1)

    def test_a_corrupt_or_invalid_source_refuses_by_name_and_creates_nothing(self):
        for name, path, text, message in (("sources", self.sources, "{not json", "will not read"),
                                          ("sources", self.sources, "[]", "not a canon sources table"),
                                          ("floor", self.floor, '{"floor": []}', "no non-empty 'floor'")):
            with self.subTest(name=name, text=text):
                good = path.read_bytes()
                path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(RegistryError, message):
                    canon_import.import_config(self.sources, self.floor, self.dest)
                self.assertFalse(self.dest.exists())
                path.write_bytes(good)
        self.floor.unlink()
        with self.assertRaisesRegex(RegistryError, "is missing"):
            canon_import.import_config(self.sources, self.floor, self.dest)
        self.assertFalse(self.dest.exists())

    def test_verify_compares_parsed_data_and_prints_both_hashes(self):
        self.run_import()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_import("--verify"), 0)
        files = json.loads(out.getvalue())["files"]
        self.assertTrue(all(f["source_sha256"] == f["dest_sha256"] for f in files))
        (self.dest / "canon_sources.json").write_text(json.dumps({"proj": {"root": "c:/other"}}), encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_import("--verify"), 1)
        (self.dest / "canon_sources.json").write_text(json.dumps(SOURCES, indent=4), encoding="utf-8")                # whitespace only
        self.assertEqual(self.run_import("--verify"), 0)


if __name__ == "__main__":
    unittest.main()
