"""P46-2: room/scaffold_step.py. The scaffold step's prepare and readback are bound to one create_id: only a BOOT.md stamped with it and a
fully observed folder is `kept`; an unstamped git repo is filled in, never refused and never overwritten; nothing here writes.

    python -m unittest room.tests.test_scaffold_step
"""
import json
import types
import unittest
from unittest import mock

from room import create_flow, scaffold, scaffold_step
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule
from room.create_flow import Result, StepError
from room.tests.test_scaffold import Base, git_ok

CID = "cr-20261114-0001"


def top_is(path, code=0):
    """A git `run` whose `rev-parse --show-toplevel` answers `path` (or fails with `code`), so a test names what git reads without a real repo."""
    return lambda args, **kw: types.SimpleNamespace(returncode=code, stdout=str(path) if path else "", stderr="")


class Prepare(Base):
    def setUp(self):
        super().setUp()
        self.git = top_is(self.root)                                                       # git reads the folder itself as a repo's top level

    def prepare(self, cid=CID):
        return scaffold_step.prepare(str(self.root), cid, self.sources, self.git)

    def build(self, cid=CID):
        return scaffold.scaffold(str(self.root), sources=self.sources, templates=self.templates, run=git_ok, create_id=cid)

    def test_an_absent_or_empty_folder_is_new_and_nothing_is_written(self):
        self.assertEqual(self.prepare()["verdict"], "new")
        self.assertFalse(self.root.exists())
        self.root.mkdir()
        self.assertEqual((self.prepare()["verdict"], self.prepare()["group"]), ("new", "My-Project"))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_the_stamp_is_written_to_boot_frontmatter_and_read_back(self):
        self.build()
        boot = (self.root / "canon" / "BOOT.md").read_text(encoding="utf-8")
        self.assertTrue(boot.startswith(f"---\ntype: boot\ndescription: ") and f"\ncreate: {CID}\n" in boot.split("---")[1])
        self.assertEqual(scaffold_step.boot_stamp(self.root), CID)
        other = self.tmp / "unstamped"
        scaffold.scaffold(str(other), sources=self.sources, templates=self.templates, run=git_ok)
        self.assertIsNone(scaffold_step.boot_stamp(other))

    def test_a_finished_scaffold_stamped_with_this_create_is_kept_and_another_creates_is_filled(self):
        self.build()
        self.assertEqual(self.prepare()["verdict"], "kept")
        self.assertEqual(self.prepare("cr-other")["verdict"], "fill")              # a stamp for another create is not this create's work

    def test_a_stamp_in_the_body_or_a_lookalike_is_not_a_stamp(self):
        self.build()
        boot = self.root / "canon" / "BOOT.md"
        text = boot.read_text(encoding="utf-8").replace(f"create: {CID}\n", "")
        boot.write_text(text + f"\ncreate: {CID}\n", encoding="utf-8")             # outside the frontmatter
        self.assertIsNone(scaffold_step.boot_stamp(self.root))
        self.assertEqual(self.prepare()["verdict"], "fill")

    def test_a_stamped_folder_that_lost_a_piece_is_filled_not_kept(self):
        self.build()
        (self.root / "AGENTS.md").unlink()
        self.assertEqual(self.prepare()["verdict"], "fill")
        self.build()                                                                # the fill, run through the scaffold itself
        self.assertEqual(self.prepare()["verdict"], "kept")

    def test_a_marker_resumes_and_a_non_repo_folder_with_files_fails_by_name(self):
        self.root.mkdir()
        (self.root / scaffold.MARKER).write_text("x", encoding="utf-8")
        self.assertEqual(self.prepare()["verdict"], "resume")
        (self.root / scaffold.MARKER).unlink()
        (self.root / "mine.txt").write_text("keep", encoding="utf-8")
        got = self.prepare()
        self.assertEqual(got["verdict"], "failed")
        self.assertIn("neither a git repo nor an unfinished scaffold", got["reason"])
        for way in ("an empty or new folder", "the root of an existing git repo", "scaffold false"):      # orch 1005481: both routes named, plus the opt-out
            self.assertIn(way, got["reason"])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["mine.txt"])             # nothing was written

    def test_a_marker_resumes_even_when_the_folder_has_other_files_and_no_git(self):         # revw 1005449 (1)
        self.root.mkdir()
        (self.root / scaffold.MARKER).write_text("x", encoding="utf-8")
        (self.root / "CLAUDE.md").write_text("half built", encoding="utf-8")
        self.assertEqual(self.prepare()["verdict"], "resume")

    def test_a_git_repo_with_no_stamp_is_filled_and_bad_input_fails_before_any_read(self):
        (self.root / ".git").mkdir(parents=True)
        self.assertEqual(self.prepare()["verdict"], "fill")
        for bad in ("rel/dir", None, 5):
            self.assertEqual(scaffold_step.prepare(bad, CID, self.sources, self.git)["verdict"], "failed")
        self.assertEqual(scaffold_step.prepare(str(self.tmp / "!!!"), CID, self.sources, self.git)["verdict"], "failed")
        (self.tmp / "afile").write_text("x", encoding="utf-8")
        self.assertIn("is not a folder", scaffold_step.prepare(str(self.tmp / "afile"), CID, self.sources, self.git)["reason"])

    def test_a_dot_git_that_git_does_not_read_as_this_folders_own_repo_is_refused_by_name(self):      # revw 1005449 (3)
        (self.root / ".git").mkdir(parents=True)
        parent = self.tmp / "parent"
        for label, git in (("a parent repo's top level", top_is(parent)), ("git cannot read it", top_is(None, 128)),
                           ("git is not there", mock.Mock(side_effect=OSError("no git")))):
            with self.subTest(label):
                got = scaffold_step.prepare(str(self.root), CID, self.sources, git)
                self.assertEqual(got["verdict"], "failed")
                self.assertIn("does not read as this folder's own repo", got["reason"])
                self.assertIn("scaffold false", got["reason"])
        self.assertEqual(self.prepare()["verdict"], "fill")                                  # the same folder with git agreeing

    def test_a_non_empty_subfolder_of_a_parent_repo_has_no_dot_git_of_its_own_and_is_refused(self):
        (self.tmp / ".git").mkdir(exist_ok=True)                                              # a parent repo around self.root
        self.root.mkdir()
        (self.root / "mine.txt").write_text("keep", encoding="utf-8")
        got = self.prepare()
        self.assertEqual(got["verdict"], "failed")
        self.assertIn("neither a git repo nor an unfinished scaffold", got["reason"])


class Observe(Base):
    def test_a_finished_scaffold_is_complete_and_each_gap_is_named(self):
        scaffold.scaffold(str(self.root), sources=self.sources, templates=self.templates, run=git_ok, create_id=CID)
        seen = scaffold_step.observe(self.root, "My-Project", self.sources)
        self.assertTrue(seen["complete"], seen)
        self.assertEqual((seen["stamp"], seen["marker"], seen["git"], seen["group_ok"]), (CID, False, True, True))
        (self.root / "canon" / "infra").rmdir()
        (self.root / ".gitignore").write_text("dist/\n", encoding="utf-8")
        (self.root / scaffold.MARKER).write_text("x", encoding="utf-8")
        seen = scaffold_step.observe(self.root, "My-Project", self.sources)
        self.assertFalse(seen["complete"])
        self.assertEqual(seen["missing"], ["canon/infra"])
        self.assertIn("secrets/", seen["ignore_missing"])
        self.assertTrue(seen["marker"])

    def test_a_group_at_another_root_or_an_unreadable_sources_file_is_not_observed(self):
        scaffold.scaffold(str(self.root), sources=self.sources, templates=self.templates, run=git_ok, create_id=CID)
        data = json.loads(self.sources.read_text(encoding="utf-8"))
        data["My-Project"]["root"] = "C:/elsewhere/other"
        self.sources.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(scaffold_step.observe(self.root, "My-Project", self.sources)["group_ok"])
        self.sources.write_text("{not json", encoding="utf-8")
        seen = scaffold_step.observe(self.root, "My-Project", self.sources)
        self.assertEqual((seen["group_ok"], seen["complete"]), (False, False))

    def test_an_existing_foundation_file_counts_and_an_empty_foundation_does_not(self):
        (self.root / ".git").mkdir(parents=True)
        scaffold.scaffold(str(self.root), sources=self.sources, templates=self.templates, create_id=CID)
        for p in (self.root / "canon" / "foundation").iterdir():
            p.unlink()
        self.assertFalse(scaffold_step.observe(self.root, "My-Project", self.sources)["foundation"])
        self.assertFalse(scaffold_step.observe(self.root, "My-Project", self.sources)["complete"])
        (self.root / "canon" / "foundation" / "notes.txt").write_text("x", encoding="utf-8")            # a non-md file is not a foundation doc
        (self.root / "canon" / "foundation" / "sub").mkdir()
        (self.root / "canon" / "foundation" / "sub" / "Deep.md").write_text("y", encoding="utf-8")      # nor is a subfolder, whatever it holds
        self.assertFalse(scaffold_step.observe(self.root, "My-Project", self.sources)["foundation"])
        (self.root / "canon" / "foundation" / "Real.md").write_text("z", encoding="utf-8")
        self.assertTrue(scaffold_step.observe(self.root, "My-Project", self.sources)["foundation"])


class Step(Base):
    """The four-function step the flow runs (spine contract rev 3 §2), over a real temp folder with git stubbed."""

    def setUp(self):
        super().setUp()
        self.step = scaffold_step.ScaffoldStep(self.sources, run=top_is(self.root))
        self.real = scaffold.scaffold
        patcher = mock.patch.object(scaffold, "scaffold", lambda *a, **k: self.real(*a, templates=self.templates, run=git_ok, **k))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rows = {}                                                                      # the registry rows apply reads for `claimed`; never the machine's own file
        patcher = mock.patch.object(scaffold_step.registry, "load", lambda: self.rows)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ctx(self, **form):
        return types.SimpleNamespace(form={"scaffold": True, "project_dir": str(self.root), **form}, create_id=CID)

    def cycle(self):
        """One whole run: prepare, apply, readback, verdict -> (intent, the verdict Result)."""
        ctx = self.ctx()
        intent = self.step.prepare(ctx)
        if isinstance(intent, Result):                                                      # prepare already found it finished
            return intent, intent
        applied = self.step.apply(ctx, intent)
        return intent, self.step.verdict(ctx, intent, applied, self.step.readback(ctx, intent))

    def omitted(self, folder=None):
        """A form with no scaffold key at all, the way the Create form's unticked box and any API caller that omits it arrive."""
        return types.SimpleNamespace(form={"project_dir": str(folder or self.root)}, create_id=CID)

    def test_false_is_the_one_opt_out_and_a_true_or_omitted_key_lets_the_folder_decide(self):
        self.assertFalse(scaffold_step.wanted({"scaffold": False}))
        for form in ({"scaffold": True}, {}):
            self.assertTrue(scaffold_step.wanted(form))
        self.assertEqual(self.step.prepare(self.ctx(scaffold=False)).state, "skipped")
        self.assertEqual(self.step.prepare(self.ctx())["mode"], "new")                       # true over a missing folder
        self.assertEqual(self.step.prepare(self.omitted())["mode"], "new")                   # omitted over the same missing folder: The owner's live case
        self.root.mkdir()
        self.assertEqual(self.step.prepare(self.omitted())["mode"], "new")                   # omitted over an empty folder

    def test_a_non_empty_folder_that_is_not_a_repo_is_refused_by_name_for_true_and_omitted_alike(self):
        self.root.mkdir()
        (self.root / "mine.txt").write_text("keep", encoding="utf-8")
        for ctx in (self.ctx(), self.omitted()):
            with self.assertRaises(StepError) as e:
                self.step.prepare(ctx)
            self.assertEqual(e.exception.status, 409)
            self.assertIn("neither a git repo nor an unfinished scaffold", e.exception.message)
            self.assertIn("no room was registered", e.exception.message)
        self.assertEqual(self.step.prepare(self.ctx(scaffold=False)).state, "skipped")        # the caller said no: left alone, as before
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["mine.txt"])

    def test_an_existing_repo_is_filled_with_the_key_omitted_or_true_and_left_alone_when_the_form_says_false(self):
        """orch 987040: the form runs this step for an existing repo too; an explicit false is left alone."""
        (self.root / ".git").mkdir(parents=True)
        got = self.step.prepare(self.omitted())
        self.assertEqual((got["mode"], got["group"]), ("fill", "My-Project"))
        self.assertEqual(self.step.prepare(self.ctx(scaffold=False)).state, "skipped")
        self.assertEqual(self.step.prepare(self.ctx())["mode"], "fill")                    # scaffold true over a repo is the same fill

    def test_a_repo_git_does_not_read_as_this_folders_own_is_refused_before_a_write_on_the_omitted_key_too(self):
        (self.root / ".git").mkdir(parents=True)
        step = scaffold_step.ScaffoldStep(self.sources, run=top_is(self.tmp / "parent"))
        with self.assertRaises(StepError) as e:
            step.prepare(self.omitted())
        self.assertEqual(e.exception.status, 409)
        self.assertIn("does not read as this folder's own repo", e.exception.message)

    def test_a_new_folder_is_done_with_a_path_free_echo_and_its_rerun_is_kept(self):
        intent, first = self.cycle()
        self.assertEqual((intent["mode"], first.state, first.echo["mode"], first.echo["canon_group"]), ("new", "done", "new", "added"))
        self.assertNotIn(str(self.tmp), json.dumps(first.echo))                            # the page's view carries no path
        ctx = self.ctx()
        again = self.step.prepare(ctx)                                                      # stamped, complete: nothing to do
        self.assertEqual((again.state, again.echo["canon_group"]), ("kept", "present"))
        self.assertNotIn(str(self.tmp), json.dumps(again.echo))

    def test_a_folder_that_is_already_a_canon_group_runs_the_whole_step_under_that_group_and_its_rerun_is_kept(self):
        """G120: prepare, apply and readback all use the held group's name, so the readback finds the group and the step finishes."""
        (self.root / ".git").mkdir(parents=True)
        row = {"root": str(self.root), "serve_dirs": ["."]}
        self.sources.write_text(json.dumps({"other": self.other, "x": row}), encoding="utf-8")
        intent, first = self.cycle()
        self.assertEqual((intent["group"], intent["mode"]), ("x", "fill"))
        self.assertEqual((first.state, first.echo["group"], first.echo["canon_group"]), ("done", "x", "present"))
        self.assertEqual(json.loads(self.sources.read_text(encoding="utf-8")), {"other": self.other, "x": row})
        again = self.step.prepare(self.ctx())
        self.assertEqual((again.state, again.echo["group"]), ("kept", "x"))

    def test_two_groups_on_the_folder_fail_the_step_by_name_before_a_write(self):
        (self.root / ".git").mkdir(parents=True)
        self.sources.write_text(json.dumps({"x": {"root": str(self.root)}, "y": {"root": str(self.root)}}), encoding="utf-8")
        with self.assertRaises(StepError) as e:
            self.step.prepare(self.ctx())
        self.assertEqual(e.exception.status, 409)
        self.assertIn("'x', 'y'", e.exception.message)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), [".git"])

    def test_a_group_whose_root_is_gone_is_replaced_with_every_registered_folder_claimed_and_a_claimed_one_is_refused(self):
        """P46-6: apply passes every registry row's project_dir as `claimed`; a replaced group is done with a path-free echo, and a gone root
        that a registered room still claims keeps the 409."""
        gone = self.tmp / "gone" / "My-Project"
        self.sources.write_text(json.dumps({"My-Project": {"root": str(gone)}, "other": self.other}), encoding="utf-8")
        self.rows = {"alpha": {"project_dir": str(gone)}}
        ctx = self.ctx()
        with self.assertRaises(StepError) as e:
            self.step.apply(ctx, self.step.prepare(ctx))
        self.assertEqual(e.exception.status, 409)
        self.rows = {"alpha": {"project_dir": str(self.tmp / "alpha")}}
        seen, real = [], scaffold.scaffold
        with mock.patch.object(scaffold, "scaffold", lambda *a, **k: seen.append(k.get("claimed")) or real(*a, **k)):
            intent, result = self.cycle()
        self.assertEqual(seen, [[str(self.tmp / "alpha")]])
        self.assertEqual((result.state, result.echo["canon_group"]), ("done", "replaced"))
        self.assertNotIn(str(self.tmp), json.dumps(result.echo))

    def test_an_existing_repo_is_filled_then_kept_and_its_own_files_survive(self):
        (self.root / ".git").mkdir(parents=True)
        (self.root / "CLAUDE.md").write_text("mine\n", encoding="utf-8")
        intent, first = self.cycle()
        self.assertEqual((intent["mode"], first.state, first.echo["git"]), ("fill", "done", "kept"))
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "mine\n")
        intent, second = self.cycle()                                                       # an existing repo has no stamp of ours in a BOOT it kept; the fill finds nothing to add
        self.assertEqual(second.state, "kept")

    def test_a_crash_after_the_effect_is_ours_only_when_the_stamp_and_every_piece_are_there(self):
        ctx = self.ctx()
        intent = self.step.prepare(ctx)
        self.step.apply(ctx, intent)                                                        # the effect landed; the outcome was never recorded
        self.assertEqual(self.step.provenance(ctx, intent, self.step.readback(ctx, intent)), "ours")
        self.assertEqual(self.step.adopted(ctx, intent, {})["canon_group"], "present")
        (self.root / "AGENTS.md").unlink()
        self.assertEqual(self.step.provenance(ctx, intent, self.step.readback(ctx, intent)), "none")        # a missing piece: apply again
        other = types.SimpleNamespace(form=ctx.form, create_id="cr-other")
        (self.root / "AGENTS.md").write_text("x", encoding="utf-8")
        self.assertEqual(self.step.provenance(other, intent, self.step.readback(other, intent)), "none")    # another create's stamp is not ours

    def test_a_crash_after_scaffold_returns_and_before_applied_is_saved_resumes_to_kept_not_a_false_refusal(self):
        """create_steps f-r F1 (orch 986583): the folder is built and stamped, the record has an intent and no applied."""
        store = create_flow.Store(self.tmp / "creates")
        steps = {"scaffold": self.step}
        record = create_flow.new_record(store, {"display_name": "B", "project_dir": str(self.root), "scaffold": True}, ["scaffold"])
        with mock.patch.object(create_flow.Flow, "_applied", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            create_flow.Flow(store, steps, record["create_id"]).advance()
        saved = store.load(record["create_id"])["steps"][0]
        self.assertEqual((saved["state"], saved["applied"], saved["intent"]["mode"]), ("running", None, "new"))
        self.assertTrue((self.root / "canon" / "BOOT.md").exists())                          # the effect landed
        step = create_flow.Flow(store, steps, record["create_id"]).advance(resume=True)["steps"][0]
        self.assertEqual((step["state"], step["reason"]), ("kept", "adopted after an interrupted run"))
        self.assertEqual(step["echo"]["canon_group"], "present")

    def test_an_incomplete_readback_fails_and_names_what_is_missing(self):
        ctx = self.ctx()
        intent = self.step.prepare(ctx)
        applied = self.step.apply(ctx, intent)
        (self.root / "canon" / "infra").rmdir()
        (self.root / scaffold.MARKER).write_text("x", encoding="utf-8")
        got = self.step.verdict(ctx, intent, applied, self.step.readback(ctx, intent))
        self.assertEqual(got.state, "failed")
        for part in ("unfinished-scaffold marker", "missing: canon/infra"):
            self.assertIn(part, got.reason)

    def test_a_scaffold_refusal_in_apply_keeps_todays_409_text(self):
        err = scaffold.ScaffoldError("git", "git init exited 128", ["check", "files"], ["CLAUDE.md"])
        with mock.patch.object(scaffold, "scaffold", side_effect=err), self.assertRaises(StepError) as e:
            self.step.apply(self.ctx(), {"project_dir": str(self.root), "group": "My-Project", "mode": "new"})
        self.assertEqual(e.exception.status, 409)
        for text in ("Failed at git", "check, files", "CLAUDE.md", "no room was registered"):
            self.assertIn(text, e.exception.message)

    def test_an_omitted_key_fill_that_meets_a_canon_clash_keeps_the_409_and_names_both_fixes_and_an_explicit_true_does_not(self):
        """orch 989912: no skip. The message names the clashing paths, resolve it or send scaffold=false; scaffold true is today's text."""
        (self.root / ".git").mkdir(parents=True)
        taken = self.tmp / "another_place"
        taken.mkdir()                                                                        # a root still on disk is a real clash; a gone one is replaced (P46-6)
        self.sources.write_text(json.dumps({"My-Project": {"root": str(taken)}}), encoding="utf-8")
        omitted = types.SimpleNamespace(form={"project_dir": str(self.root)}, create_id=CID)
        intent = self.step.prepare(omitted)
        self.assertEqual(intent["mode"], "fill")
        with self.assertRaises(StepError) as e:
            self.step.apply(omitted, intent)
        self.assertEqual(e.exception.status, 409)
        for text in (str(taken), str(self.root), "scaffold=false", "resolve the clash", "no room was registered"):
            self.assertIn(text, e.exception.message)
        with self.assertRaises(StepError) as e:
            self.step.apply(self.ctx(), intent)                                              # scaffold: true
        self.assertIn(str(taken), e.exception.message)
        self.assertNotIn("scaffold=false", e.exception.message)
        self.assertEqual(self.step.prepare(types.SimpleNamespace(form={"project_dir": str(self.root), "scaffold": False}, create_id=CID)).state, "skipped")

    def test_an_omitted_key_clash_in_a_new_or_resumed_folder_gets_no_existing_repo_advice(self):
        """F1: only a fill is an existing repo, so the default-fill sentence and its scaffold=false way out are not told for new or resume."""
        taken = self.tmp / "another_place"
        taken.mkdir()
        self.sources.write_text(json.dumps({"My-Project": {"root": str(taken)}}), encoding="utf-8")
        omitted = types.SimpleNamespace(form={"project_dir": str(self.root)}, create_id=CID)
        for mode in ("new", "resume"):
            with self.subTest(mode=mode), self.assertRaises(StepError) as e:
                self.step.apply(omitted, {"project_dir": str(self.root), "group": "My-Project", "mode": mode})
            self.assertIn(str(taken), e.exception.message)
            self.assertNotIn("scaffold=false", e.exception.message)
            self.assertNotIn("existing repo", e.exception.message)

    def test_a_non_clash_refusal_in_an_omitted_key_fill_gets_no_scaffold_false_hint(self):
        err = scaffold.ScaffoldError("check", "sources unreadable", ["check"], [])
        omitted = types.SimpleNamespace(form={"project_dir": str(self.root)}, create_id=CID)
        with mock.patch.object(scaffold, "scaffold", side_effect=err), self.assertRaises(StepError) as e:
            self.step.apply(omitted, {"project_dir": str(self.root), "group": "My-Project", "mode": "fill"})
        self.assertNotIn("scaffold=false", e.exception.message)


if __name__ == "__main__":
    unittest.main()
