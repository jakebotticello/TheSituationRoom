"""P49-2 (G134): room.init seeds a machine that has never run TSaR, with the seven files a bare clone lacks, and refuses to touch one
that has any of them. It makes no project room: the registry starts empty. config.json carries the universal root and the product root.

    python -m unittest room.tests.test_init

Every run is on a scratch LOCALAPPDATA and temp folders; nothing here reads or writes the real machine folder. The ordered proof
(LaunchOrder) runs the launch points' check, machine_config.require(), and peer.frame_image in fresh processes; it never starts a daemon.
"""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from room import bundled_room, canon_import, canon_serve, config, flags, init, machine_config, peer, registry, resolve, roster

NAMES = ("rooms.json", "canon_sources.json", "canon_floor.json", "canon_decls.json", "decls_moved", "flags.json", "config.json")
RULES, GOVERNOR = "# Her rules\n\n## 1. One\nbody one\n", "# Her governor\nbody\n"
REPO = pathlib.Path(__file__).resolve().parents[2]
DOCS = ["House_Rules.md", "How_We_Work.md"]          # her own names: nothing in init or boot may spell the two owner files


class Seed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.local = self.base / "local"
        self.local.mkdir()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ROOM_MACHINE_CONFIG", None)
        self.product = self.base / "product"
        (self.product / "frame").mkdir(parents=True)
        for name in init.FRAME_FILES:
            (self.product / "frame" / name).write_text("@echo off\n", encoding="utf-8")
        self.universal = self.base / "universal"
        self.universal.mkdir()
        (self.universal / DOCS[0]).write_text(RULES, encoding="utf-8")
        (self.universal / DOCS[1]).write_text(GOVERNOR, encoding="utf-8")
        self.paths = init.outputs()
        self.machine = self.local / "TSaR" / "machine"

    def run_init(self):
        return init.run(str(self.universal), str(self.product), DOCS)

    def present(self):
        return sorted(name for name, path in self.paths.items() if os.path.lexists(path))

    def refused(self, *words):
        with self.assertRaises(init.InitError) as caught:
            self.run_init()
        for word in words:
            self.assertIn(word, str(caught.exception))
        return caught.exception


class Seeded(Seed):
    def test_the_outputs_are_the_seven_named_files_in_the_machine_and_secret_folders(self):
        self.assertEqual(sorted(self.paths), sorted(NAMES))
        self.assertEqual(self.paths["flags.json"].parent, self.local / "TSaR" / "switchboard_secret")
        for name in set(NAMES) - {"flags.json"}:
            self.assertEqual(self.paths[name].parent, self.machine, name)

    def test_a_bare_profile_refuses_before_init_and_reads_every_file_after_with_no_room_registered(self):
        # the control: with no machine folder each owner refuses, as it does today
        with self.assertRaises(registry.RegistryError):
            registry.load(self.paths["rooms.json"])
        with self.assertRaises((OSError, ValueError)):
            roster.load_declarations(self.paths["canon_decls.json"])
        self.assertEqual(self.present(), [])
        done = self.run_init()
        self.assertEqual([s["outcome"] for s in done["steps"]], ["done"] * 7)
        self.assertEqual(self.present(), sorted(NAMES))
        self.assertEqual(registry.load(self.paths["rooms.json"]), {})                 # no project room: the first is created from the cockpit
        seeded = flags.load(self.paths["flags.json"], flags.SWITCHBOARD_KEYS, environ={})       # the file alone: no env override can fake it
        self.assertEqual(seeded.values, {"letters": True, "telegram": False, "universal": False, "canon": True})
        self.assertEqual((seeded.sources["canon"], seeded.sources["letters"]), ("file", "file"))
        self.assertEqual(roster.load_declarations(self.paths["canon_decls.json"]), {})
        self.assertEqual(machine_config.load(self.paths["config.json"]),
                         {"universal_root": str(self.universal), "universal_docs": DOCS, "product_root": str(self.product)})
        self.assertEqual(self.paths["decls_moved"].read_bytes(), b"")
        self.assertEqual(config._decls_default(), str(self.paths["canon_decls.json"]))      # the marker makes the room read the seeded file

    def test_time_zone_is_written_only_when_given_and_echoed_from_the_read_back_config(self):
        """P49-23: no --time-zone leaves no key (the machine reads UTC); a named zone is checked against the zone data first and echoed."""
        self.assertEqual(self.run_init()["time_zone"], "UTC")
        self.assertNotIn("time_zone", machine_config.load(self.paths["config.json"]))
        for path in self.paths.values():
            path.unlink()
        done = init.run(str(self.universal), str(self.product), DOCS, "America/Chicago")
        self.assertEqual(done["time_zone"], "America/Chicago")
        self.assertEqual(machine_config.load(self.paths["config.json"])["time_zone"], "America/Chicago")

    def test_an_unknown_or_malformed_time_zone_refuses_by_name_and_writes_nothing(self):
        for bad in ("Nowhere/Land", "Chicago", ""):
            with self.assertRaises(init.InitError) as caught:
                init.run(str(self.universal), str(self.product), DOCS, bad)
            self.assertIn("--time-zone", str(caught.exception))
            self.assertEqual(self.present(), [], bad)

    def test_the_cli_takes_time_zone_and_prints_it_back(self):
        argv = ["--universal", str(self.universal), "--universal-docs", *DOCS, "--product-root", str(self.product), "--time-zone", "America/Denver"]
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(init.main(argv), 0)
        self.assertEqual(json.loads(out.getvalue())["time_zone"], "America/Denver")

    def test_canon_sources_hold_the_universal_group_alone(self):
        self.run_init()
        data = json.loads(self.paths["canon_sources.json"].read_text(encoding="utf-8"))
        self.assertEqual(list(data), ["universal"])
        self.assertEqual(data["universal"]["root"], str(self.universal))

    def test_canon_serve_returns_the_universal_docs_from_the_root_level_group(self):
        # serving, not schema: canon_import --verify checks readback only. The universal group serves ".", where the docs sit.
        self.run_init()
        with mock.patch.object(canon_serve, "CONFIG", self.paths["canon_sources.json"]), \
                mock.patch.dict(canon_serve._cache, {"mtime": None, "data": None}):
            rules = canon_serve.fetch("universal", DOCS[0])
            governor = canon_serve.fetch("universal", DOCS[1])
            self.assertFalse(rules.startswith("ERROR"), rules)
            self.assertIn("body one", rules)
            self.assertIn("# Her governor", governor)

    def test_a_universal_group_shaped_like_a_project_group_would_serve_nothing(self):
        # the red control for serve_dirs ["."]: a project group's ["canon"] shape finds no root-level doc
        self.run_init()
        data = json.loads(self.paths["canon_sources.json"].read_text(encoding="utf-8"))
        data["universal"]["serve_dirs"] = ["canon"]
        wrong = self.base / "wrong_sources.json"
        wrong.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.object(canon_serve, "CONFIG", wrong), mock.patch.dict(canon_serve._cache, {"mtime": None, "data": None}):
            self.assertTrue(canon_serve.fetch("universal", DOCS[0]).startswith("ERROR"))

    def test_the_import_verify_takes_explicit_temp_sources_and_the_seeded_pair_matches(self):
        self.run_init()
        stage = self.base / "stage"
        stage.mkdir()
        (stage / "s.json").write_text(self.paths["canon_sources.json"].read_text(encoding="utf-8"), encoding="utf-8")
        (stage / "f.json").write_text(self.paths["canon_floor.json"].read_text(encoding="utf-8"), encoding="utf-8")
        report = canon_import.verify(stage / "s.json", stage / "f.json", self.machine)
        self.assertEqual(report["action"], "verified")
        self.assertEqual(json.loads(self.paths["canon_floor.json"].read_text(encoding="utf-8")),
                         {"floor": [f"universal/{name}" for name in DOCS]})

    def test_a_fresh_process_sees_the_universal_root_the_file_names(self):
        self.run_init()
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        env.update(ROOM_HOME=str(self.base / "home"), ROOM_ID="tsar")
        code = "from room import config; print(config.CANON_SOURCES[config.PROJECT]['universal'])"
        done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, str(self.universal)), done.stderr)

    def test_the_cli_prints_each_path_and_exits_zero_then_refuses_a_rerun(self):
        out, err = io.StringIO(), io.StringIO()
        argv = ["--universal", str(self.universal), "--universal-docs", *DOCS, "--product-root", str(self.product)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(init.main(argv), 0)
        answer = json.loads(out.getvalue())
        self.assertEqual(answer["action"], "seeded")
        self.assertEqual({s["path"] for s in answer["steps"]}, {str(p) for p in self.paths.values()})
        before = {name: path.read_bytes() for name, path in self.paths.items()}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(init.main(argv), 1)
        self.assertIn("init: check:", err.getvalue())
        self.assertEqual({name: path.read_bytes() for name, path in self.paths.items()}, before)


class LaunchOrder(Seed):
    """The ordered proof, each check a FRESH process on the scratch profile: before init the launch points' check (machine_config.require)
    refuses by name and the frame identity is unresolved; after init both read the seeded values; a config without product_root refuses
    again; a re-run of init refuses. No daemon starts and no port binds."""

    def child(self, code):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}      # LOCALAPPDATA is the scratch one (Seed.setUp)
        return subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)

    def require(self):
        return self.child("import json, sys\nfrom room import machine_config\ntry:\n    print(json.dumps(machine_config.require()))\n"
                          "except machine_config.MachineConfigError as exc:\n    print('REFUSED', exc)\n    sys.exit(3)\n")

    def frame(self):
        done = self.child("from room import peer; print(peer.frame_image())")
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_require_and_the_frame_identity_refuse_before_init_and_read_the_seeded_values_after(self):
        bare = self.require()
        self.assertEqual(bare.returncode, 3, bare.stderr)
        self.assertIn("is missing at", bare.stdout)
        self.assertIn("python -m room.init", bare.stdout)
        self.assertEqual(self.frame(), "None")                              # no config: the frame gate fails closed
        self.run_init()
        good = self.require()
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout), {"universal_root": str(self.universal), "universal_docs": DOCS, "product_root": str(self.product)})
        self.assertEqual(self.frame(), peer._normal(self.product / "frame" / ".venv" / "Scripts" / "pythonw.exe"))
        seeded = self.paths["config.json"].read_bytes()
        self.paths["config.json"].write_text(json.dumps({"universal_root": str(self.universal)}), encoding="utf-8")
        lacking = self.require()
        self.assertEqual(lacking.returncode, 3, lacking.stderr)
        self.assertIn("lacks product_root", lacking.stdout)
        self.assertEqual(self.frame(), "None")
        self.paths["config.json"].write_bytes(seeded)
        self.assertEqual(self.require().returncode, 0)
        self.refused("never overwrites")                                    # init does not repair or re-seed a machine that has its files


class Refusals(Seed):
    def test_any_one_of_the_seven_existing_refuses_by_name_and_writes_nothing_else(self):
        for name in NAMES:
            with self.subTest(existing=name):
                path = self.paths[name]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}" if name.endswith(".json") else "", encoding="utf-8")
                self.refused(name, "never overwrites")
                self.assertEqual(self.present(), [name])
                self.assertEqual(path.read_bytes(), b"{}" if name.endswith(".json") else b"")
                path.unlink()

    def test_a_product_root_missing_relative_or_without_the_frame_launcher_files_refuses(self):
        for value in ("relative", str(self.base / "gone")):
            with self.subTest(value=value), self.assertRaises(init.InitError):
                init.run(str(self.universal), value, DOCS)
        for name in init.FRAME_FILES:
            with self.subTest(missing=name):
                (self.product / "frame" / name).unlink()
                self.refused(f"frame/{name}", "not a TSaR clone")
                (self.product / "frame" / name).write_text("@echo off\n", encoding="utf-8")
        self.assertEqual(self.present(), [])

    def test_a_relative_or_missing_universal_refuses(self):
        for universal in ("relative", self.base / "gone"):
            with self.subTest(universal=str(universal)), self.assertRaises(init.InitError):
                init.run(str(universal), str(self.product), DOCS)
        self.assertEqual(self.present(), [])

    def test_a_universal_folder_with_an_empty_required_doc_or_none_refuses_and_init_writes_none(self):
        (self.universal / DOCS[1]).write_text("", encoding="utf-8")
        self.refused(DOCS[1], "init does not write them")
        (self.universal / DOCS[1]).unlink()
        (self.universal / DOCS[0]).unlink()
        self.refused(DOCS[0], DOCS[1])
        self.assertEqual(self.present(), [])
        self.assertEqual(sorted(p.name for p in self.universal.iterdir()), [])

    def test_a_bad_universal_docs_list_refuses_by_name_and_writes_nothing(self):
        for docs, word in (([], "non-empty list"), (["sub/House_Rules.md"], "not a plain .md file name"), (["House_Rules.txt"], "not a plain .md"),
                           ([DOCS[0], DOCS[0].lower()], "listed twice"), ([DOCS[0], "Absent.md"], "Absent.md")):
            with self.subTest(docs=docs), self.assertRaises(init.InitError) as caught:
                init.run(str(self.universal), str(self.product), docs)
            self.assertIn(word, str(caught.exception))
            self.assertEqual(self.present(), [])

    def test_the_cli_requires_universal_docs(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            init.main(["--universal", str(self.universal), "--product-root", str(self.product)])
        self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.present(), [])

    def test_no_localappdata_refuses(self):
        os.environ.pop("LOCALAPPDATA")
        with self.assertRaises(init.InitError) as caught:
            self.run_init()
        self.assertIn("LOCALAPPDATA", str(caught.exception))

    def test_a_step_that_fails_after_others_ran_removes_this_runs_files(self):
        real = init._create

        def fail_on_flags(path, text):
            if path.name == "flags.json":
                raise init.InitError("write", "disk said no")
            return real(path, text)

        with mock.patch.object(init, "_create", fail_on_flags):
            error = self.refused("disk said no", "removed this run's files")
        self.assertEqual(error.step, "write")
        self.assertEqual(self.present(), [])                # rooms.json, canon pair, decls and marker are all gone again
        self.run_init()                                      # so a re-run is not blocked by its own debris
        self.assertEqual(self.present(), sorted(NAMES))


class Bundled(Seed):
    """P49-27: --bundled-room adds the eighth file, the pending trigger of the TSaR room; without it init is as it was."""

    def run_bundled(self):
        return init.run(str(self.universal), str(self.product), DOCS, bundled=True)

    def test_the_flag_adds_the_pending_trigger_as_an_eighth_file_and_makes_no_room(self):
        self.assertEqual(sorted(init.outputs()), sorted(NAMES))                              # the default stays seven
        self.assertEqual(sorted(init.outputs(True)), sorted((*NAMES, bundled_room.FILE)))
        done = self.run_bundled()
        self.assertEqual([s["outcome"] for s in done["steps"]], ["done"] * 8)
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "pending", "create_id": None, "reason": None})
        self.assertEqual(registry.load(self.paths["rooms.json"]), {})                      # init still makes no room: the switchboard seeds it

    def test_without_the_flag_no_trigger_is_written(self):
        self.run_init()
        self.assertIsNone(bundled_room.load())

    def test_an_existing_trigger_refuses_by_name_and_writes_nothing(self):
        bundled_room.path().parent.mkdir(parents=True)
        bundled_room.path().write_text("{}", encoding="utf-8")
        with self.assertRaises(init.InitError) as caught:
            self.run_bundled()
        self.assertIn(bundled_room.FILE, str(caught.exception))
        self.assertEqual(self.present(), [])

    def test_a_failed_trigger_write_removes_this_runs_files(self):
        real = init._create

        def fail_on_trigger(path, text):
            if path.name == bundled_room.FILE:
                raise init.InitError("write", "disk said no")
            return real(path, text)

        with mock.patch.object(init, "_create", fail_on_trigger), self.assertRaises(init.InitError):
            self.run_bundled()
        self.assertFalse(os.path.lexists(bundled_room.path()))
        self.assertEqual([name for name in self.paths if os.path.lexists(self.paths[name])], [])

    def test_preview_writes_the_trigger_with_an_empty_roster_and_echoes_what_it_read_back(self):
        done = init.run(str(self.universal), str(self.product), DOCS, preview=True)
        self.assertEqual([s["outcome"] for s in done["steps"]], ["done"] * 8)
        self.assertEqual(bundled_room.load()["roster"], [])
        self.assertEqual(done["roster"], [])

    def test_preview_defaults_to_claude_and_echoes_the_preference_and_first(self):
        done = init.run(str(self.universal), str(self.product), DOCS, preview=True)
        self.assertEqual((done["preference"], done["first"]), ("claude", "claude"))
        self.assertEqual((bundled_room.load()["preference"], bundled_room.load()["first"]), ("claude", "claude"))

    def test_preview_writes_the_disclosed_activation_intent(self):
        done = init.run(str(self.universal), str(self.product), DOCS, preview=True)
        self.assertIs(done["auto_start"], True)
        self.assertIs(bundled_room.load()["auto_start"], True)

    def test_preview_takes_each_preference_and_both_needs_its_first(self):
        for preference, first, want in (("codex", None, "codex"), ("both", "codex", "codex"), ("both", "claude", "claude")):
            with self.subTest(preference=preference, first=first):
                self.setUp()
                done = init.run(str(self.universal), str(self.product), DOCS, preview=True, preference=preference, first=first)
                self.assertEqual((done["preference"], done["first"]), (preference, want))
        self.setUp()
        with self.assertRaises(init.InitError) as caught:
            init.run(str(self.universal), str(self.product), DOCS, preview=True, preference="both")
        self.assertIn("--first", str(caught.exception))
        self.assertEqual(self.present(), [])                                                 # refused before any write

    def test_a_first_that_is_not_selected_or_an_unknown_provider_refuses_before_any_write(self):
        for preference, first in (("claude", "codex"), ("gemini", None), ("both", "gemini")):
            with self.subTest(preference=preference, first=first), self.assertRaises(init.InitError):
                init.run(str(self.universal), str(self.product), DOCS, preview=True, preference=preference, first=first)
            self.assertEqual(self.present(), [])

    def test_the_provider_flags_without_preview_are_refused(self):
        with self.assertRaises(init.InitError) as caught:
            init.run(str(self.universal), str(self.product), DOCS, bundled=True, preference="codex")
        self.assertIn("--preview", str(caught.exception))

    def test_the_normal_and_bundled_runs_echo_no_roster_and_write_none(self):
        done = self.run_bundled()
        self.assertFalse({"roster", "preference", "first"} & set(done))
        self.assertFalse({"roster", "preference", "first"} & set(bundled_room.load()))

    def test_the_cli_takes_preview_alone_and_writes_the_eighth_file(self):
        argv = ["--universal", str(self.universal), "--universal-docs", *DOCS, "--product-root", str(self.product), "--preview"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(init.main(argv), 0)
        self.assertEqual(bundled_room.load()["roster"], [])
        self.assertEqual(json.loads(out.getvalue())["roster"], [])

    def test_the_cli_takes_the_flag(self):
        argv = ["--universal", str(self.universal), "--universal-docs", *DOCS, "--product-root", str(self.product), "--bundled-room"]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(init.main(argv), 0)
        self.assertEqual(bundled_room.load()["state"], "pending")


class OwnersAgree(Seed):
    """init spells shapes it cannot import (room.config binds a home at import, and a bare machine has none): pin them to their owners."""

    def test_the_flags_file_is_where_the_switchboard_reads_it(self):
        # resolve's folder list always holds the profile spelling AND the LOCALAPPDATA one (which init writes under), so on a scratch
        # LOCALAPPDATA the file's folder must be one of them, never only the real profile's
        self.assertIn(self.paths["flags.json"].parent, [pathlib.Path(p) for p in resolve._product_dirs("switchboard_secret")])
        self.assertEqual(self.paths["flags.json"].name, flags.FILE)

    def test_the_names_init_writes_are_the_ones_boot_demands(self):
        self.run_init()
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROOM_")}
        env.update(ROOM_HOME=str(self.base / "home"), ROOM_ID="tsar")
        code = "from room import canon; print(','.join(canon.universal_docs()))"
        done = subprocess.run([sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, ",".join(DOCS)), done.stderr)

    def test_the_frame_launcher_files_are_the_ones_the_launcher_names(self):
        source = (REPO / "launcher" / "TSaR.cs").read_text(encoding="utf-8")
        self.assertIn('"run.cmd"', source)                  # the launcher falls back to frame\run.cmd, which calls setup.cmd
        self.assertIn("setup.cmd", (REPO / "frame" / "run.cmd").read_text(encoding="utf-8"))
        self.assertEqual(init.FRAME_FILES, ("run.cmd", "setup.cmd"))


if __name__ == "__main__":
    unittest.main()
