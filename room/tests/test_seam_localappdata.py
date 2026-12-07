"""tools/seam_run.py isolate (orch#153) and seed_registry (orch#156): LOCALAPPDATA joins the ROOM_* overrides, so the machine registry and the canon group config
resolve inside the run's sandbox, in the process and in a child Python process, never to the live %LOCALAPPDATA%\\TSaR\\machine."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import registry

REPO = pathlib.Path(__file__).resolve().parents[2]
SEAM_RUN = REPO / "tools" / "seam_run.py"
PROBE = ("import json, sys; sys.path.insert(0, sys.argv[1]); from room import registry, canon_serve; "
         "print(json.dumps({'machine': str(registry.machine_path()), 'config': str(canon_serve.CONFIG)}))")


def load():
    spec = importlib.util.spec_from_file_location("seam_run_under_test", SEAM_RUN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)             # main() is guarded: importing arms nothing and runs nothing
    return mod


def under(path, root):
    return pathlib.Path(path).resolve().is_relative_to(pathlib.Path(root).resolve())


def child(env):
    out = subprocess.run([sys.executable, "-c", PROBE, str(REPO)], env=env, capture_output=True, text=True, check=True, cwd=REPO)
    return json.loads(out.stdout)


class Isolate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sandbox = pathlib.Path(tmp.name)
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        self.before = os.environ.get("LOCALAPPDATA")
        load().isolate(self.sandbox)

    def test_the_machine_paths_resolve_inside_the_sandbox_in_the_process_and_in_a_child(self):
        self.assertTrue(under(registry.machine_path(), self.sandbox), registry.machine_path())
        got = child(dict(os.environ))
        for key in ("machine", "config"):
            with self.subTest(key=key):
                self.assertTrue(under(got[key], self.sandbox), got[key])

    def test_red_control_a_run_that_isolates_only_the_room_overrides_still_reaches_the_machine_dir(self):
        """The old seam_run: every ROOM_* override, LOCALAPPDATA untouched. The child's paths leave the sandbox."""
        env = dict(os.environ)
        if self.before is None:
            env.pop("LOCALAPPDATA")
        else:
            env["LOCALAPPDATA"] = self.before
        got = child(env)
        self.assertFalse(under(got["config"], self.sandbox), got["config"])

    def test_every_room_override_still_points_into_the_sandbox_and_the_port_is_zero(self):
        for key in ("ROOM_DB", "ROOM_HOME", "ROOM_STATE", "ROOM_CHAIRS_ROOT", "ROOM_RELAY_ROOT"):
            with self.subTest(key=key):
                self.assertTrue(under(os.environ[key], self.sandbox), os.environ[key])
        self.assertEqual(os.environ["ROOM_PORT"], "0")


SEED_PROBE = ("import json, sys; sys.path.insert(0, sys.argv[1]); from room import registry, __main__; "
              "print(json.dumps({'path': str(registry.PATH), 'rooms': sorted(registry.load(registry.PATH))}))")


def listing(directory):
    """Names, sizes and mtimes of a directory, or None when it is absent: metadata only, no file is opened."""
    if not directory.is_dir():
        return None
    return sorted((e.name, e.stat().st_size, e.stat().st_mtime_ns) for e in os.scandir(directory))


class Seed(unittest.TestCase):
    """seam_run.seed_registry (orch#156): the sandbox holds a synthetic machine registry, so the path judge and the
    `room.__main__` import find the registry they refuse to run without."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sandbox = pathlib.Path(tmp.name).resolve()
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("ROOM_REGISTRY", None)
        self.run_mod = load()
        self.run_mod.isolate(self.sandbox)
        self.live = pathlib.Path.home() / "AppData" / "Local" / "TSaR" / "machine"

    def test_the_seeded_document_is_one_tsar_row_with_every_path_in_the_sandbox(self):
        from room.tests.registry_fixture import HISTORIC_TSAR
        dest = self.run_mod.seed_registry(self.sandbox)
        self.assertTrue(under(dest, self.sandbox), dest)
        data = json.loads(dest.read_text(encoding="utf-8"))
        self.assertEqual((data["version"], sorted(data["rooms"])), (1, ["tsar"]))
        row = data["rooms"]["tsar"]
        self.assertEqual(set(row), registry.FIELDS)
        for key in ("project_dir", "room_home", "canon_foundation"):
            with self.subTest(key=key):
                self.assertTrue(under(row[key], self.sandbox), row[key])
        self.assertEqual(registry.load(dest)["tsar"], row)                 # the registry's own validation accepts it
        self.assertFalse(under(HISTORIC_TSAR["project_dir"], self.sandbox))   # the shared fixture row was copied, not edited

    def test_a_child_process_imports_room_main_and_loads_the_registry_from_the_sandbox(self):
        dest = self.run_mod.seed_registry(self.sandbox)
        out = subprocess.run([sys.executable, "-c", SEED_PROBE, str(REPO)], env=dict(os.environ), capture_output=True,
                             text=True, cwd=REPO)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        self.assertEqual((pathlib.Path(got["path"]).resolve(), got["rooms"]), (dest, ["tsar"]))

    def test_the_live_machine_directory_is_untouched(self):
        before = listing(self.live)
        self.run_mod.seed_registry(self.sandbox)
        self.assertEqual(listing(self.live), before)

    def test_red_control_an_inherited_registry_override_and_a_destination_outside_the_sandbox_are_refused(self):
        with mock.patch.dict(os.environ, {"ROOM_REGISTRY": str(self.sandbox / "live.json")}):
            with self.assertRaisesRegex(SystemExit, "ROOM_REGISTRY"):
                self.run_mod.seed_registry(self.sandbox)
        other = self.sandbox / "other"
        other.mkdir()
        with self.assertRaisesRegex(SystemExit, "outside the sandbox"):
            self.run_mod.seed_registry(other)
        self.assertFalse(registry.machine_path().exists())


if __name__ == "__main__":
    unittest.main()
