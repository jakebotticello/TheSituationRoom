"""P49-27: room.bundled_room, the trigger file of the TSaR project room that ships with the package, and the CLI that arms it.

    python -m unittest room.tests.test_bundled_room

A scratch LOCALAPPDATA only; the registry is a stub, so no real room, profile or machine folder is read. The seed that consumes the file is
tested with the switchboard's own fixtures in test_switchboard_rooms (SeedBundled).
"""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from room import bundled_room, machine_config, registry, scaffold


class Trigger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.base / "local")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ROOM_MACHINE_CONFIG", None)
        self.machine = self.base / "local" / "TSaR" / "machine"
        self.product = self.base / "product"
        self.product.mkdir()
        self.rooms = {}
        patch = mock.patch.object(registry, "load", lambda *a, **k: dict(self.rooms))
        patch.start()
        self.addCleanup(patch.stop)

    def config(self, **keys):
        self.machine.mkdir(parents=True, exist_ok=True)
        (self.machine / machine_config.FILE).write_text(json.dumps(keys), encoding="utf-8")

    def test_the_initial_text_is_a_pending_document_the_loader_accepts(self):
        self.machine.mkdir(parents=True)
        bundled_room.path().write_text(bundled_room.initial_text(), encoding="utf-8")
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "pending", "create_id": None, "reason": None})

    def test_an_absent_file_reads_none_and_a_malformed_one_is_named(self):
        self.assertIsNone(bundled_room.load())
        self.machine.mkdir(parents=True)
        for text in ("not json", "[]", json.dumps({"version": 1, "state": "pending", "create_id": None}),
                     json.dumps({"version": 1, "state": "done", "create_id": None, "reason": None}),
                     json.dumps({"version": 1, "state": "seeded", "create_id": "xyz", "reason": None}),
                     json.dumps({"version": 1, "state": "seeded", "create_id": None, "reason": None, "extra": 1})):
            with self.subTest(text=text):
                bundled_room.path().write_text(text, encoding="utf-8")
                with self.assertRaises(bundled_room.BundledError) as caught:
                    bundled_room.load()
                self.assertIn(bundled_room.FILE, str(caught.exception))

    def test_save_replaces_the_document_and_caps_the_reason(self):
        bundled_room.save("failed", "ab" * 16, "x" * 900)
        got = bundled_room.load()
        self.assertEqual((got["state"], got["create_id"], len(got["reason"])), ("failed", "ab" * 16, bundled_room.REASON_CAP))

    def test_the_form_is_start_now_false_with_the_product_root_and_no_git_or_roster_key(self):
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"])
        self.assertEqual(bundled_room.form(), {"display_name": "TSaR", "project_dir": str(self.product), "scaffold": True, "start_now": False})

    def test_the_normal_trigger_bytes_carry_no_roster_key(self):
        self.assertEqual(bundled_room.initial_text(), json.dumps({"version": 1, "state": "pending", "create_id": None, "reason": None}, indent=2) + "\n")

    def test_a_preview_trigger_carries_an_empty_roster_the_loader_accepts(self):
        self.machine.mkdir(parents=True)
        bundled_room.path().write_text(bundled_room.initial_text([]), encoding="utf-8")
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": []})

    def test_a_roster_other_than_the_empty_list_is_refused_by_name(self):
        self.machine.mkdir(parents=True)
        for roster in (["DESK"], None, "", {}, 0):
            with self.subTest(roster=roster):
                bundled_room.path().write_text(json.dumps({"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": roster}), encoding="utf-8")
                with self.assertRaises(bundled_room.BundledError) as caught:
                    bundled_room.load()
                self.assertIn("roster", str(caught.exception))

    def test_the_form_sends_the_roster_only_when_the_trigger_holds_one(self):
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"])
        self.machine.mkdir(parents=True, exist_ok=True)
        bundled_room.path().write_text(bundled_room.initial_text(), encoding="utf-8")
        self.assertNotIn("roster", bundled_room.form())
        bundled_room.path().write_text(bundled_room.initial_text([]), encoding="utf-8")
        self.assertEqual(bundled_room.form(), {"display_name": "TSaR", "project_dir": str(self.product), "scaffold": True, "start_now": False, "roster": []})

    def test_a_preview_trigger_carries_the_preference_and_the_first_provider(self):
        self.machine.mkdir(parents=True)
        for preference, first in (("claude", "claude"), ("codex", "codex"), ("both", "claude"), ("both", "codex")):
            with self.subTest(preference=preference, first=first):
                bundled_room.path().write_text(bundled_room.initial_text([], preference, first), encoding="utf-8")
                self.assertEqual(bundled_room.load(), {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": [],
                                                       "preference": preference, "first": first})

    def test_an_inconsistent_preference_is_refused_by_name(self):
        self.machine.mkdir(parents=True)
        base = {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": []}
        for extra in ({"preference": "claude"}, {"first": "claude"}, {"preference": "gemini", "first": "claude"}, {"preference": "claude", "first": "codex"},
                      {"preference": "both", "first": "both"}, {"preference": "codex", "first": None}):
            with self.subTest(extra=extra):
                bundled_room.path().write_text(json.dumps({**base, **extra}), encoding="utf-8")
                with self.assertRaises(bundled_room.BundledError) as caught:
                    bundled_room.load()
                self.assertRegex(str(caught.exception), "preference|first")
        bundled_room.path().write_text(json.dumps({k: v for k, v in base.items() if k != "roster"} | {"preference": "claude", "first": "claude"}), encoding="utf-8")
        with self.assertRaises(bundled_room.BundledError):
            bundled_room.load()                                   # a preference without the empty roster is not a preview trigger

    def test_auto_start_is_true_or_absent_and_only_beside_a_preference(self):
        self.machine.mkdir(parents=True)
        bundled_room.path().write_text(bundled_room.initial_text([], "claude", "claude", True), encoding="utf-8")
        self.assertIs(bundled_room.load()["auto_start"], True)
        base = {"version": 1, "state": "pending", "create_id": None, "reason": None, "roster": []}
        for doc in ({**base, "auto_start": True}, {**base, "preference": "claude", "first": "claude", "auto_start": False},
                    {**base, "preference": "claude", "first": "claude", "auto_start": 1}):
            with self.subTest(doc=doc):
                bundled_room.path().write_text(json.dumps(doc), encoding="utf-8")
                with self.assertRaises(bundled_room.BundledError) as caught:
                    bundled_room.load()
                self.assertIn("auto_start", str(caught.exception))

    def test_save_keeps_auto_start_and_the_form_never_sends_it(self):
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"])
        bundled_room.path().write_text(bundled_room.initial_text([], "both", "claude", True), encoding="utf-8")
        bundled_room.save("seeded", "ab" * 16)
        self.assertIs(bundled_room.load()["auto_start"], True)
        self.assertNotIn("auto_start", bundled_room.form())

    def test_the_form_sends_the_oc_vendor_only_for_a_codex_first_preview_and_a_model_only_for_a_claude_first_one(self):
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"])
        self.machine.mkdir(parents=True, exist_ok=True)
        claude, codex = {"oc_model": "claude-sonnet-5-5"}, {"oc_vendor": "codex"}
        for preference, first, sent in (("claude", "claude", claude), ("both", "claude", claude), ("codex", "codex", codex), ("both", "codex", codex)):
            with self.subTest(preference=preference, first=first):
                bundled_room.path().write_text(bundled_room.initial_text([], preference, first), encoding="utf-8")
                self.assertEqual(bundled_room.form(), {"display_name": "TSaR", "project_dir": str(self.product), "scaffold": True, "start_now": False,
                                                       "roster": [], **sent})

    def test_save_keeps_the_roster_the_trigger_holds(self):
        self.machine.mkdir(parents=True)
        bundled_room.path().write_text(bundled_room.initial_text([]), encoding="utf-8")
        bundled_room.save("seeded", "ab" * 16)
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "seeded", "create_id": "ab" * 16, "reason": None, "roster": []})
        bundled_room.path().write_text(bundled_room.initial_text([], "both", "codex"), encoding="utf-8")
        bundled_room.save("failed", None, "x")
        self.assertEqual(bundled_room.load(), {"version": 1, "state": "failed", "create_id": None, "reason": "x", "roster": [], "preference": "both", "first": "codex"})

    def preview(self, preference, first, state="seeded", create_id="ab" * 16, **keys):
        """A seeded preview machine: the config with `vendors` and a trigger holding the selection, a create id and the seed state."""
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"], vendors=preference, **keys)
        text = json.loads(bundled_room.initial_text([], preference, first, True))
        bundled_room.path().write_text(json.dumps({**text, "state": state, "create_id": create_id}), encoding="utf-8")

    def test_widen_takes_claude_or_codex_to_both_writing_only_the_preference_and_vendors(self):
        for first in ("claude", "codex"):
            with self.subTest(first=first):
                self.preview(first, first, time_zone="UTC")
                before = bundled_room.load()
                done = bundled_room.widen("both")
                self.assertEqual(done, {"action": "widened", "preference": "both", "first": first, "vendors": "both"})
                self.assertEqual(bundled_room.load(), {**before, "preference": "both"})        # first, create id, state and the rest stay
                self.assertEqual(machine_config.load()["time_zone"], "UTC")                    # the other config keys stay

    def test_widen_to_the_selection_already_held_is_unchanged_and_finishes_a_half_done_widen(self):
        self.preview("both", "claude")
        self.assertEqual(bundled_room.widen("both")["action"], "unchanged")
        self.preview("claude", "claude")
        machine_config.set_key("vendors", "both")                                      # the config was widened, then the run stopped before the trigger
        self.assertEqual(bundled_room.widen("both")["action"], "widened")
        self.assertEqual((bundled_room.load()["preference"], machine_config.load()["vendors"]), ("both", "both"))

    def test_widen_refuses_narrowing_a_swap_an_unknown_choice_and_a_non_preview_machine_writing_nothing(self):
        for held, first, wanted in (("both", "claude", "claude"), ("both", "claude", "codex"), ("claude", "claude", "codex"), ("codex", "codex", "claude"),
                                    ("claude", "claude", "gemini"), ("claude", "claude", None)):
            with self.subTest(held=held, wanted=wanted):
                self.preview(held, first)
                trigger, config = bundled_room.path().read_bytes(), machine_config.path().read_bytes()
                with self.assertRaises(bundled_room.BundledError):
                    bundled_room.widen(wanted)
                self.assertEqual((bundled_room.path().read_bytes(), machine_config.path().read_bytes()), (trigger, config))
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"])
        bundled_room.path().write_text(bundled_room.initial_text(), encoding="utf-8")
        with self.assertRaisesRegex(bundled_room.BundledError, "not seeded as a preview"):
            bundled_room.widen("both")

    def test_the_cli_widens_and_refuses_a_narrowing_with_exit_one(self):
        self.preview("codex", "codex")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(bundled_room.main(["widen", "both"]), 0)
        self.assertEqual(json.loads(out.getvalue())["preference"], "both")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(bundled_room.main(["widen", "claude"]), 1)

    def test_set_key_refuses_an_unknown_key_a_bad_value_and_an_absent_file_by_name(self):
        with self.assertRaisesRegex(machine_config.MachineConfigError, "missing"):
            machine_config.set_key("vendors", "both")
        self.config(product_root=str(self.product), universal_root=str(self.base), universal_docs=["A.md"])
        for key, value, word in (("vendor", "both", "not a"), ("vendors", "all", "vendors"), ("vendors", None, "vendors")):
            with self.subTest(key=key), self.assertRaisesRegex(machine_config.MachineConfigError, word):
                machine_config.set_key(key, value)
        self.assertNotIn("vendors", machine_config.load())

    def test_no_product_root_or_a_bad_config_refuses_by_name(self):
        with self.assertRaises(bundled_room.BundledError) as caught:
            bundled_room.form()
        self.assertIn("product_root", str(caught.exception))
        self.config(bogus=1)
        with self.assertRaises(bundled_room.BundledError) as caught:
            bundled_room.form()
        self.assertIn("bogus", str(caught.exception))

    def test_arm_writes_the_pending_file_and_never_overwrites_it(self):
        self.config(product_root=str(self.product))
        self.assertEqual(bundled_room.arm(), str(bundled_room.path()))
        self.assertEqual(bundled_room.load()["state"], "pending")
        bundled_room.save("seeded", "ab" * 16)
        with self.assertRaises(bundled_room.BundledError) as caught:
            bundled_room.arm()
        self.assertIn("never overwrites", str(caught.exception))
        self.assertEqual(bundled_room.load()["state"], "seeded")

    def test_arm_refuses_when_a_room_is_already_on_the_clone_and_writes_nothing(self):
        self.config(product_root=str(self.product))
        self.rooms = {"tsar": {"id": "tsar", "project_dir": str(self.product)}}
        with self.assertRaises(bundled_room.BundledError) as caught:
            bundled_room.arm()
        self.assertIn("already registered", str(caught.exception))
        self.assertFalse(bundled_room.path().exists())

    def test_arm_refuses_when_the_registry_will_not_read(self):
        self.config(product_root=str(self.product))
        with mock.patch.object(registry, "load", side_effect=registry.RegistryError("rooms.json is missing")):
            with self.assertRaises(bundled_room.BundledError) as caught:
                bundled_room.arm()
        self.assertIn("rooms.json is missing", str(caught.exception))
        self.assertFalse(bundled_room.path().exists())

    def test_the_cli_arms_then_refuses_a_second_run_with_exit_one(self):
        self.config(product_root=str(self.product))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(bundled_room.main(["arm"]), 0)
            self.assertEqual(bundled_room.main(["arm"]), 1)
        self.assertEqual(json.loads(out.getvalue()), {"armed": str(bundled_room.path())})
        self.assertIn("bundled_room:", err.getvalue())


class ShippedClone(unittest.TestCase):
    """Q1: the seed's scaffold step runs on the person's own clone and must leave `git status` as it found it. The files are this tree's own
    (.gitignore, CLAUDE.md, AGENTS.md, canon/BOOT.md, the changelog README) in a scratch git repo with a foundation doc, and scaffold.scaffold is the real one."""
    REPO = pathlib.Path(__file__).resolve().parents[2]
    SHIPPED = (".gitignore", "CLAUDE.md", "AGENTS.md", "canon/BOOT.md", "canon/changelog/_README.md")

    def git(self, folder, *args):
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(folder), *args], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_fill_on_a_clone_with_the_shipped_files_changes_nothing_git_can_see(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name).resolve()
        clone = base / "tsar"
        for rel in self.SHIPPED:
            (clone / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.REPO / rel, clone / rel)
        (clone / "canon" / "foundation").mkdir()
        (clone / "canon" / "foundation" / "Project_Canon.md").write_text("# canon\n", encoding="utf-8")
        self.git(clone, "init", "-q")
        self.git(clone, "add", "-A")
        self.git(clone, "commit", "-q", "-m", "base")
        before = self.git(clone, "status", "--porcelain", "--untracked-files=all")
        sources = base / "canon_sources.json"
        sources.write_text("{}", encoding="utf-8")
        with mock.patch.object(scaffold, "_imports", return_value=""):
            made = scaffold.scaffold(str(clone), sources=str(sources), create_id="a" * 32)
        self.assertEqual(made["mode"], "adopt")
        self.assertEqual(made["gitignore_added"], [])                                  # the ignore lines it would add are already shipped
        self.assertEqual((before, self.git(clone, "status", "--porcelain", "--untracked-files=all")), ("", ""))
        self.assertEqual(made["added"], ["trash/.gitignore"])                          # the one file it writes, inside the ignored trash/


if __name__ == "__main__":
    unittest.main()
