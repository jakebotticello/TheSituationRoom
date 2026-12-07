"""Derived project tags and bootstrap selection without registry schema changes."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import config, registry
from room.tests.registry_fixture import HISTORIC_TSAR


class ProjectTag(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name).resolve()
        self.path = self.root / "rooms.json"

    def row(self, name, arc, port, hidden=False):
        return dict(HISTORIC_TSAR, id=name, arc=arc, port=port, hidden=hidden,
                    project_dir=str(self.root / name), room_home=str(self.root / (name + "-room")),
                    canon_foundation=None)

    def save(self, *rows):
        self.path.write_text(json.dumps({"version": 1, "rooms": {r["id"]: r for r in rows}}), encoding="utf-8")

    def boot(self, args, **overrides):
        env = os.environ.copy()
        for name in ("ROOM_ID", "ROOM_ARC", "ROOM_TAG", "ROOM_PROJECT_DIR", "ROOM_HOME", "ROOM_PORT",
                     "ROOM_CANON_FOUNDATION"):
            env.pop(name, None)
        config_file = self.root / "machine_config.json"          # a launch needs the machine config (P49-2 require()); this one is a temp file
        config_file.write_text(json.dumps({"universal_root": str(self.root), "universal_docs": ["House_Rules.md"], "product_root": str(self.root)}), encoding="utf-8")
        env.update(ROOM_REGISTRY=str(self.path), ROOM_MACHINE_CONFIG=str(config_file), **overrides)
        script = ("import json, sys; sys.argv = " + repr(["room", *args]) + "; import room.__main__; "
                  "from room import config; print(json.dumps([config.PROJECT, config.ROOM_ARC, config.ROOM_TAG, "
                  "str(config.ROOM_HOME), config.PORT]))")
        return subprocess.run([sys.executable, "-B", "-c", script], cwd=config.REPO, env=env,
                              capture_output=True, text=True)

    def test_tag_uses_the_existing_slug_without_persisting_it(self):
        for arc, expected in (("HARNESS_tsar", "harness_tsar"), ("2_Alpha", "project_2_alpha"),
                              ("A" * 70, "a" * 64), ("A___B", "a_b")):
            self.assertEqual(registry.tag_of({"arc": arc}), expected)
        self.save(HISTORIC_TSAR)
        before = self.path.read_bytes()
        self.assertEqual(registry.tag_of(registry.get("tsar", self.path)), "harness_tsar")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn("tag", registry.get("tsar", self.path))
        self.assertNotIn("tag", registry.FIELDS)

    def test_collision_names_both_rooms_including_hidden_rows(self):
        for second_arc in ("a_arc", "A__arc"):
            self.save(self.row("first", "A_arc", 19001), self.row("second", second_arc, 19002, hidden=True))
            with self.subTest(arc=second_arc), self.assertRaises(registry.RegistryError) as caught:
                registry.load(self.path)
            for text in ("first", "second", "a_arc"):
                self.assertIn(text, str(caught.exception))

    def test_create_suffixes_a_shipped_tsar_tag_collision(self):
        self.save(HISTORIC_TSAR)
        project = self.root / "harness-tsar"
        project.mkdir()
        with mock.patch.object(registry, "_port_free", return_value=True):
            entry = registry.create("Harness", str(project), path=self.path)
        self.assertEqual((entry["id"], registry.tag_of(entry)), ("harness_tsar_2", "harness_tsar_2"))
        self.assertEqual(registry.load(self.path), {"tsar": HISTORIC_TSAR, entry["id"]: entry})

    def test_create_suffixes_a_hidden_row_tag_collision(self):
        other = self.row("other", "ALPHA", 19001, hidden=True)
        self.save(other)
        project = self.root / "alpha"
        project.mkdir()
        with mock.patch.object(registry, "_port_free", return_value=True):
            entry = registry.create("Alpha", str(project), path=self.path)
        self.assertEqual((entry["id"], registry.tag_of(entry)), ("alpha_2", "alpha_2"))
        self.assertEqual(registry.load(self.path), {"other": other, entry["id"]: entry})

    def test_create_checks_the_actual_truncated_suffix_tag(self):
        base = "a" * 59 + "_bbbb"
        first = self.row("first", base.upper(), 19001)
        second = self.row("second", "a" * 59 + "_2", 19002)
        self.save(first, second)
        project = self.root / base
        project.mkdir()
        with mock.patch.object(registry, "_port_free", return_value=True):
            entry = registry.create("Long", str(project), path=self.path)
        self.assertEqual(entry["id"], "a" * 59 + "__3")
        self.assertEqual(registry.tag_of(entry), "a" * 59 + "_3")
        self.assertNotEqual(entry["arc"], registry.tag_of(entry))
        self.assertEqual(registry.load(self.path), {"first": first, "second": second, entry["id"]: entry})

    def test_arc_update_is_refused_before_lock_even_for_the_same_value(self):
        self.save(HISTORIC_TSAR)
        before = self.path.read_bytes()
        for value in (HISTORIC_TSAR["arc"], "NEW_ARC"):
            with mock.patch.object(registry, "_locked") as locked, self.assertRaisesRegex(registry.RegistryError, "arc"):
                registry._set("tsar", "arc", value, self.path)
            locked.assert_not_called()
        self.assertEqual(self.path.read_bytes(), before)

    def test_configure_and_hide_preserve_arc_tag_and_reject_custom_tag(self):
        self.save(HISTORIC_TSAR)
        configured = registry.configure("tsar", "Renamed", HISTORIC_TSAR["canon_foundation"], self.path)
        hidden = registry.set_hidden("tsar", True, self.path)
        for row in (configured, hidden):
            self.assertEqual((row["arc"], registry.tag_of(row)), ("HARNESS_tsar", "harness_tsar"))
            self.assertEqual(set(row), registry.FIELDS)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["rooms"]["tsar"]["tag"] = "custom"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(registry.RegistryError, "entry fields"):
            registry.load(self.path)

    def test_bare_launch_refuses_by_name_with_and_without_room_home_and_for_any_row(self):
        # The real entry, `python -m room`, with no tsar row in the synthetic registry: a regression could never boot tsar.
        self.save(self.row("other", "OTHER_ARC", 19002))
        for env in ({}, {"ROOM_HOME": str(self.root / "isolated")}, {"ROOM_ARC": "OTHER_ARC", "ROOM_ID": "other"}):
            e = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
            e.update(ROOM_REGISTRY=str(self.path), **env)
            run = subprocess.run([sys.executable, "-B", "-m", "room"], cwd=config.REPO, env=e,
                                 capture_output=True, text=True, timeout=60)
            with self.subTest(env=env):
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("pass --room <id>", run.stderr)

    def test_a_bare_import_is_not_a_launch_and_keeps_its_arc_coherence_check(self):
        self.save(HISTORIC_TSAR, self.row("other", "OTHER_ARC", 19002))
        self.assertEqual(self.boot([], ROOM_HOME=str(self.root / "isolated")).returncode, 0)
        incoherent = self.boot([], ROOM_ARC="OTHER_ARC", ROOM_HOME=str(self.root / "isolated"))
        self.assertNotEqual(incoherent.returncode, 0)
        self.assertIn("arc", incoherent.stderr)

    def test_room_boot_selects_tag_and_exports_the_stored_home(self):
        self.save(HISTORIC_TSAR, self.row("other", "OTHER_ARC", 19002))
        explicit = self.boot(["--room", "other"], ROOM_TAG="forged")
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        self.assertEqual(json.loads(explicit.stdout), ["other", "OTHER_ARC", "other_arc",
                                                       str(self.root / "other-room"), 19002])
        tsar = self.boot(["--room", "tsar"])
        self.assertEqual(tsar.returncode, 0, tsar.stderr)
        self.assertEqual(json.loads(tsar.stdout)[3], HISTORIC_TSAR["room_home"])

    def test_room_boot_refuses_a_missing_registry_and_an_absent_row_by_name(self):
        run = self.boot(["--room", "tsar"])                 # no rooms.json: no row is invented
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("is missing", run.stderr)
        self.save(HISTORIC_TSAR)
        run = self.boot(["--room", "other"])
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("has no row", run.stderr)

    def test_both_boot_forms_refuse_whole_registry_collision(self):
        self.save(HISTORIC_TSAR, self.row("hidden", "harness__tsar", 19002, hidden=True))
        for args in ([], ["--room", "hidden"]):
            run = self.boot(args)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("tsar", run.stderr)
            self.assertIn("hidden", run.stderr)

    def test_standalone_config_import_derives_tag_without_reading_registry(self):
        env = dict(os.environ, ROOM_ARC="TEST_ARC", ROOM_TAG="forged", ROOM_REGISTRY=str(self.root / "no-read"),
                   ROOM_HOME=str(self.root / "named"))
        script = ("from unittest.mock import patch; from room import registry; "
                  "p=patch.object(registry, 'load', side_effect=AssertionError('registry read')); p.start(); "
                  "from room import config; print(config.ROOM_TAG)")
        run = subprocess.run([sys.executable, "-B", "-c", script], cwd=config.REPO, env=env,
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "test_arc")
