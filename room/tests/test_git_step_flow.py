"""P46-3: room/git_step.py's GitStep driven by the create_flow runner (the crash-recovery paths the contract names), over real git in
temporary folders with the machine's and the user's own git config switched off. The four phases themselves are pinned in test_git_step.

    python -m unittest room.tests.test_git_step_flow
"""
import os
import pathlib
import subprocess
import tempfile
import unittest

from room import create_flow, git_step, scaffold_step
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
ORIGIN = "git@github.com:acme/widgets.git"


def isolated(args, **kw):
    return subprocess.run(args, env=ENV, **kw)


class Scaffold(create_flow.Step):
    """Stands in for the scaffold step: it records the mode and added files the git step reads from ctx.prior('scaffold')."""
    name = "scaffold"

    def __init__(self, applied):
        self.applied = applied

    def prepare(self, ctx):
        return create_flow.skipped("not asked") if self.applied == "skipped" else {"stub": True}

    def apply(self, ctx, intent):
        return dict(self.applied)


class Base(unittest.TestCase):
    def workspace(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.root = self.tmp / "proj"
        self.root.mkdir()
        self.store = create_flow.Store(self.tmp / "creates")
        self.sources = self.tmp / "canon_sources.json"
        self.sources.write_text("{}", encoding="utf-8")

    def setUp(self):
        self.workspace()
        self.git("init", "--initial-branch=master")
        (self.root / "CLAUDE.md").write_text("x\n", encoding="utf-8")

    def git(self, *args):
        result = isolated(["git", "-C", str(self.root), *args], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def flow(self, applied=None, **form):
        body = {"project_dir": str(self.root), "git_name": "Pat Doe", "git_email": "pat@example.com", "owner": "Acme", "repo": "Widgets", **form}
        record = create_flow.new_record(self.store, body, ("scaffold", "git"))
        steps = {"scaffold": Scaffold(applied or {"mode": "new"}), "git": git_step.GitStep(run=isolated)}
        return record["create_id"], create_flow.Flow(self.store, steps, record["create_id"])

    def real_flow(self, **form):
        """The same flow with the real ScaffoldStep (room/scaffold_step.py) in front of the git step, so the git step reads the record the
        scaffold really writes. The scaffold's canon_sources.json is a temporary file."""
        body = {"project_dir": str(self.root), "git_name": "Pat Doe", "git_email": "pat@example.com", "owner": "Acme", "repo": "Widgets", **form}
        record = create_flow.new_record(self.store, body, ("scaffold", "git"))
        steps = {"scaffold": scaffold_step.ScaffoldStep(sources=str(self.sources)), "git": git_step.GitStep(run=isolated)}
        return record["create_id"], create_flow.Flow(self.store, steps, record["create_id"])

    def git_rec(self, create_id):
        return self.store.load(create_id)["steps"][1]

    def scaffold_rec(self, create_id):
        return self.store.load(create_id)["steps"][0]


class Normal(Base):
    def test_a_new_scaffold_ends_with_one_stamped_root_commit_and_the_recorded_facts(self):
        create_id, flow = self.flow()
        flow.advance()
        rec = self.git_rec(create_id)
        head = self.git("rev-parse", "HEAD")
        self.assertEqual((rec["state"], rec["reason"]), ("done", None))
        self.assertEqual(rec["applied"]["root"], head)
        self.assertEqual(rec["intent"]["stamp"], f"Create-Id: {create_id}")
        self.assertEqual(self.git("remote", "get-url", "origin"), ORIGIN)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Create-Id,valueonly)"), create_id)

    def test_a_skipped_scaffold_is_an_existing_repo_with_no_scaffold_paths_to_commit(self):
        create_id, flow = self.flow("skipped")
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual(rec["state"], "failed")                       # no commit and nothing the scaffold added: named, not guessed
        self.assertIn("no scaffold-added path", rec["reason"])
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "master")

    def test_history_this_create_did_not_make_is_kept_with_the_named_reason(self):
        self.git("add", "-A")
        self.git("-c", "user.name=Else", "-c", "user.email=else@example.com", "commit", "-m", "first")
        create_id, flow = self.flow()
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual((rec["state"], rec["reason"]), ("kept", "history exists, not made by this create"))
        self.assertEqual(self.git("config", "--local", "user.name"), "Pat Doe")
        self.assertEqual(self.git("remote", "get-url", "origin"), ORIGIN)

    def test_a_rerun_of_a_finished_flow_changes_nothing(self):
        create_id, flow = self.flow()
        flow.advance()
        head = self.git("rev-parse", "HEAD")
        flow.advance()
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")


class RealScaffold(Base):
    """The git step behind the real ScaffoldStep: what it reads is the record scaffold.scaffold() and ScaffoldStep.adopted write, not a stub."""

    def setUp(self):
        self.workspace()

    def adopt_repo(self):
        """An existing repo with no commit and the user's own files, one of them a .gitignore the scaffold will append to."""
        self.git("init", "--initial-branch=master")
        for name, text in (("mine.txt", "mine\n"), ("CLAUDE.md", "my own\n"), (".gitignore", "*.pyc\n")):
            (self.root / name).write_text(text, encoding="utf-8")

    def tracked(self):
        return self.git("ls-files").splitlines()

    def test_a_new_scaffold_commits_its_whole_folder_on_main(self):
        create_id, flow = self.real_flow(scaffold=True)
        flow.advance()
        self.assertEqual(self.scaffold_rec(create_id)["applied"]["mode"], "new")
        self.assertEqual((self.git_rec(create_id)["state"], self.git_rec(create_id)["reason"]), ("done", None))
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertTrue({"CLAUDE.md", "canon/BOOT.md", ".gitignore"} <= set(self.tracked()))

    def test_an_existing_repo_fill_commits_only_the_files_the_scaffold_added(self):
        self.adopt_repo()
        create_id, flow = self.real_flow()
        flow.advance()
        applied = self.scaffold_rec(create_id)["applied"]
        self.assertEqual(applied["mode"], "adopt")                                           # the mode the old git step 409'd on
        self.assertNotIn("CLAUDE.md", applied["added"])                                       # the user's file was kept, not rewritten
        rec = self.git_rec(create_id)
        self.assertEqual((rec["state"], rec["reason"]), ("done", None))
        expected = sorted((set(applied["added"]) | {".gitignore"}) - {"trash/.gitignore"})    # the .gitignore it appended to; its own trash/ stays ignored
        self.assertEqual(sorted(self.tracked()), expected)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "master")
        self.assertEqual(sorted(self.git("status", "--porcelain", "--untracked-files=all").splitlines()), ["?? CLAUDE.md", "?? mine.txt"])
        self.assertEqual((self.root / "CLAUDE.md").read_text(encoding="utf-8"), "my own\n")
        self.assertIn("*.pyc", self.git("show", "HEAD:.gitignore").splitlines())

    def test_a_crash_adopted_fill_names_no_files_so_the_commit_is_refused_not_guessed(self):
        self.adopt_repo()
        create_id, flow = self.real_flow()
        flow.advance(until="scaffold")
        record = self.store.load(create_id)
        record["steps"][0].update(state="running", applied=None)                              # the crash: scaffold done on disk, no record
        self.store.save(record)
        flow.advance()
        self.assertEqual(self.scaffold_rec(create_id)["applied"]["added"], [])               # ScaffoldStep.adopted's record: no file list
        rec = self.git_rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("no scaffold-added path", rec["reason"])
        self.assertEqual(self.tracked(), [])
        self.assertFalse(isolated(["git", "-C", str(self.root), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True).returncode == 0)

    def test_a_crash_adopted_new_scaffold_still_commits_its_own_empty_folder(self):
        create_id, flow = self.real_flow(scaffold=True)
        flow.advance(until="scaffold")
        record = self.store.load(create_id)
        record["steps"][0].update(state="running", applied=None)
        self.store.save(record)
        flow.advance()
        self.assertEqual(self.scaffold_rec(create_id)["applied"]["mode"], "new")
        self.assertEqual(self.git_rec(create_id)["state"], "done")
        self.assertIn("canon/BOOT.md", self.tracked())


class Crashes(Base):
    def crashed(self, create_id, applied=None):
        """The record as a crash leaves it: the git step running, its intent on disk, no outcome."""
        record = self.store.load(create_id)
        rec = record["steps"][1]
        rec.update(state="running", applied=applied, reason=None)
        self.store.save(record)

    def test_a_crash_after_all_the_work_is_adopted_as_this_creates(self):
        create_id, flow = self.flow()
        flow.advance()
        intent = self.git_rec(create_id)["intent"]
        record = self.store.load(create_id)
        record["steps"][1].update(state="running", applied=None, intent=intent)
        self.store.save(record)
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual((rec["state"], rec["reason"]), ("kept", "adopted after an interrupted run"))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_a_crash_part_way_through_apply_is_finished_by_running_apply_again(self):
        create_id, flow = self.flow()
        flow.advance(until="scaffold")
        record = self.store.load(create_id)
        step = git_step.GitStep(run=isolated)
        ctx = create_flow.Ctx(record)
        intent = step.prepare(ctx)
        record["steps"][1].update(state="running", intent=intent, applied=None)
        self.store.save(record)
        self.git("config", "--local", "user.name", "Pat Doe")          # the interrupted run reached this far
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual(rec["state"], "done")
        self.assertEqual(self.git("config", "--local", "user.email"), "pat@example.com")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_a_root_commit_that_appears_unstamped_after_the_intent_fails_and_an_adopt_resume_keeps_it(self):
        create_id, flow = self.flow()
        flow.advance(until="scaffold")
        record = self.store.load(create_id)
        intent = git_step.GitStep(run=isolated).prepare(create_flow.Ctx(record))
        record["steps"][1].update(state="running", intent=intent, applied=None)
        self.store.save(record)
        self.git("add", "-A")
        self.git("-c", "user.name=Else", "-c", "user.email=else@example.com", "commit", "-m", "someone else's first commit")
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("not provably this create's", rec["reason"])
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        flow.advance(resume=True, adopt=True)
        self.assertEqual(self.git_rec(create_id)["state"], "kept")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")


class Refusals(Base):
    def test_a_missing_scaffold_step_is_a_named_failure(self):
        record = create_flow.new_record(self.store, {"project_dir": str(self.root), "git_name": "Pat Doe", "git_email": "pat@example.com",
                                                      "owner": "Acme", "repo": "Widgets"}, ("git",))
        flow = create_flow.Flow(self.store, {"git": git_step.GitStep(run=isolated)}, record["create_id"])
        flow.advance()
        rec = self.store.load(record["create_id"])["steps"][0]
        self.assertEqual(rec["state"], "failed")
        self.assertIn("scaffold step done first", rec["reason"])

    def test_provenance_comes_from_the_scaffolds_own_mode_and_never_from_kept(self):
        note = {"state": "done", "applied": {"mode": "adopt", "added": ["AGENTS.md"], "gitignore_added": ["secrets/"]}}
        self.assertEqual(git_step._provenance(note), (False, ["AGENTS.md", ".gitignore"]))
        self.assertEqual(git_step._provenance({"state": "done", "applied": {"mode": "new"}}), (True, None))
        for state, applied in (("kept", None), ("skipped", None), ("kept", {"mode": "kept"}), ("kept", {"mode": "resume", "added": []})):
            self.assertEqual(git_step._provenance({"state": state, "applied": applied}), (False, []), (state, applied))

    def test_an_unknown_scaffold_mode_fails_rather_than_guessing(self):
        create_id, flow = self.flow({"mode": "mystery"})
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("no known mode", rec["reason"])
        self.assertFalse(isolated(["git", "-C", str(self.root), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True).returncode == 0)

    def test_another_repos_origin_fails_by_name(self):
        self.git("remote", "add", "origin", "git@github.com:acme/other.git")
        create_id, flow = self.flow()
        flow.advance()
        rec = self.git_rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("git@github.com:acme/other.git", rec["reason"])


if __name__ == "__main__":
    unittest.main()
