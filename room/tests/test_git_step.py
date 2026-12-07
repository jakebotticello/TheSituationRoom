"""P46-3: room/git_step.py, the Create Room flow's git step, in the spine contract's phases (prepare, apply, readback), chained
by the test-only drive() below. Real git in temporary folders, with the machine's and the user's own git config switched off so a
signing or identity default cannot change the result.

    python -m unittest room.tests.test_git_step
"""
import os
import pathlib
import subprocess
import tempfile
import types
import unittest

from room import git_step

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
ORIGIN = "git@github.com:acme/widgets.git"
CID = "c0ffee0123456789"


def isolated(args, **kw):
    return subprocess.run(args, env=ENV, **kw)


def drive(ctx):
    """The three phases in order with no runner (test-only; production runs them through create_flow.Flow, see test_git_step_flow):
    -> {"state": done|kept|failed, "reason", "echo", "intent", "applied"}."""
    result = git_step.prepare(ctx)
    if "state" in result:
        return result
    try:
        applied = git_step.apply(ctx, result)
        observed = git_step.readback(ctx, result)
    except git_step.Failed as exc:
        return {"state": "failed", "reason": str(exc), "echo": {}, "intent": result, "applied": {}}
    problem = observed["conflict"] or (f"not in place after apply: {', '.join(observed['missing'])}" if observed["missing"] else None)
    return {"state": "failed" if problem else "done", "reason": problem, "echo": observed["echo"], "intent": result, "applied": applied}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.root = self.tmp / "proj"
        self.root.mkdir()

    def git(self, *args, root=None):
        result = isolated(["git", "-C", str(root or self.root), *args], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def has_commit(self):
        return isolated(["git", "-C", str(self.root), "rev-parse", "--verify", "-q", "HEAD"], capture_output=True).returncode == 0

    def init(self, branch="master"):
        self.git("init", f"--initial-branch={branch}")

    def write(self, rel, text="x\n"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def ctx(self, create_id=CID, **over):
        form = {"project_dir": str(self.root), "git_name": "Pat Doe", "git_email": "pat@example.com", "owner": "Acme", "repo": "Widgets"}
        form.update(over)
        return types.SimpleNamespace(form=form, create_id=create_id, run=isolated)

    def step(self, **over):
        return drive(self.ctx(**over))


class FreshScaffold(Base):
    def setUp(self):
        super().setUp()
        self.init("master")
        self.write("CLAUDE.md")
        self.write("canon/BOOT.md")

    def test_identity_origin_and_one_stamped_root_commit_on_main(self):
        out = self.step(created=True, paths=None)
        self.assertEqual((out["state"], out["reason"]), ("done", None))
        self.assertEqual(self.git("config", "--local", "user.name"), "Pat Doe")
        self.assertEqual(self.git("config", "--local", "user.email"), "pat@example.com")
        self.assertEqual(self.git("remote", "get-url", "origin"), ORIGIN)
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git("log", "-1", "--format=%an <%ae>"), "Pat Doe <pat@example.com>")
        self.assertEqual(self.git("log", "-1", "--format=%B").splitlines()[0], git_step.SUBJECT)
        self.assertEqual(self.git("log", "-1", "--format=%(trailers:key=Create-Id,valueonly)"), CID)
        self.assertEqual(sorted(self.git("ls-files").splitlines()), ["CLAUDE.md", "canon/BOOT.md"])
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(out["applied"], {"identity": ["user.name", "user.email"], "origin": True, "branch": "main", "root": head})
        self.assertEqual(out["intent"]["stamp"], f"Create-Id: {CID}")
        self.assertEqual(out["echo"]["branch"], "main")
        self.assertEqual(out["echo"]["root_commit"], {"action": "made", "head": head, "root": head, "ours": True})

    def test_the_intent_names_every_identifier_before_anything_is_written(self):
        intent = git_step.prepare(self.ctx(created=True, paths=None))
        self.assertEqual((intent["identity"], intent["origin"], intent["branch"]),
                         ({"user.name": "Pat Doe", "user.email": "pat@example.com"}, ORIGIN, "main"))
        self.assertEqual(intent["commit"]["message"], f"{git_step.SUBJECT}\n\nCreate-Id: {CID}\n")
        self.assertFalse(self.has_commit())
        self.assertNotEqual(isolated(["git", "-C", str(self.root), "config", "--local", "--get", "user.name"], capture_output=True).returncode, 0)

    def test_a_rerun_adopts_the_stamped_root_and_changes_nothing(self):
        first = self.step(created=True, paths=None)
        second = self.step(created=True, paths=None)
        self.assertEqual(second["state"], "kept")
        self.assertIn("adopted", second["reason"])
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        self.assertEqual(second["echo"]["root_commit"]["root"], first["applied"]["root"])
        self.assertEqual({v["action"] for v in second["echo"]["identity"].values()}, {"kept"})

    def test_apply_is_idempotent_so_a_crash_anywhere_is_finished_by_running_it_again(self):
        ctx = self.ctx(created=True, paths=None)
        intent = git_step.prepare(ctx)
        self.git("config", "--local", "user.name", "Pat Doe")          # the interrupted run got this far
        git_step.apply(ctx, intent)
        self.assertEqual(git_step.apply(ctx, intent), {"identity": [], "origin": False, "branch": None, "root": None})
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")
        seen = git_step.readback(ctx, intent)
        self.assertEqual((seen["missing"], seen["conflict"]), ([], None))
        self.assertEqual(seen["stamped"], seen["roots"])

    def test_readback_after_an_interrupted_apply_names_what_is_missing(self):
        ctx = self.ctx(created=True, paths=None)
        intent = git_step.prepare(ctx)
        self.git("config", "--local", "user.name", "Pat Doe")
        seen = git_step.readback(ctx, intent)
        self.assertEqual(sorted(seen["missing"]), ["branch", "identity user.email", "origin", "root commit"])

    def test_a_crash_after_add_before_commit_is_finished_by_the_rerun(self):
        self.git("add", "-A")
        out = self.step(created=True, paths=None)
        self.assertEqual(out["state"], "done")
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_a_root_commit_that_appears_unstamped_after_the_intent_is_a_conflict(self):
        ctx = self.ctx(created=True, paths=None)
        intent = git_step.prepare(ctx)
        self.git("add", "-A")
        self.git("-c", "user.name=Else", "-c", "user.email=else@example.com", "commit", "-m", "someone else's first commit")
        git_step.apply(ctx, intent)
        seen = git_step.readback(ctx, intent)
        self.assertIn("not made by this create", seen["conflict"])
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")          # nothing was committed over it

    def test_history_without_this_creates_stamp_is_kept_while_identity_and_origin_are_still_set(self):
        self.git("add", "-A")
        self.git("-c", "user.name=Else", "-c", "user.email=else@example.com", "commit", "-m", "someone else's first commit")
        head = self.git("rev-parse", "HEAD")
        out = self.step(created=True, paths=None)
        self.assertEqual(out["state"], "done")
        self.assertIsNone(out["intent"]["commit"])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("config", "--local", "user.email"), "pat@example.com")
        self.assertEqual(self.git("remote", "get-url", "origin"), ORIGIN)
        self.assertEqual(out["echo"]["root_commit"], {"action": "kept-existing", "head": head, "root": head, "ours": False})
        again = self.step(created=True, paths=None)
        self.assertEqual((again["state"], again["reason"]), ("kept", "history exists, not made by this create"))

    def test_another_creates_stamp_is_not_this_creates(self):
        self.step(created=True, paths=None, create_id="aaaaaaaa11111111")
        out = self.step(created=True, paths=None)
        self.assertEqual((out["state"], out["reason"]), ("kept", "history exists, not made by this create"))
        self.assertFalse(out["echo"]["root_commit"]["ours"])

    def test_a_non_ascii_identity_is_set_and_read_back_as_written(self):            # qc_a 992923 F2
        out = self.step(created=True, paths=None, git_name="Łukasz Doe")
        self.assertEqual((out["state"], out["reason"]), ("done", None))
        self.assertEqual(out["echo"]["identity"]["user.name"], {"action": "set", "value": "Łukasz Doe"})
        self.assertEqual(self.git("config", "--local", "user.name"), "Łukasz Doe")

    def test_ignored_files_stay_out_of_the_commit(self):
        self.write(".gitignore", "secrets/\n")
        self.write("secrets/key.txt")
        self.step(created=True, paths=None)
        self.assertNotIn("secrets/key.txt", self.git("ls-files").splitlines())


class ExistingRepo(Base):
    def test_history_identity_and_branch_are_kept_and_only_origin_is_added(self):
        self.init("trunk")
        self.git("config", "user.name", "Old Name")
        self.git("config", "user.email", "old@example.com")
        self.write("a.txt")
        self.git("add", "a.txt")
        self.git("commit", "-m", "first")
        head = self.git("rev-parse", "HEAD")
        out = self.step(created=False, paths=["CLAUDE.md"])
        self.assertEqual(out["state"], "done")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("config", "--local", "user.name"), "Old Name")
        self.assertEqual(out["echo"]["identity"]["user.name"], {"action": "kept", "value": "Old Name"})
        self.assertEqual(out["echo"]["root_commit"], {"action": "kept-existing", "head": head, "root": head, "ours": False})
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "trunk")
        self.assertEqual(self.git("remote", "get-url", "origin"), ORIGIN)

    def test_an_unborn_repo_not_made_here_commits_only_the_named_paths_and_keeps_its_branch(self):
        self.init("master")
        self.write("CLAUDE.md")
        self.write("mine.txt")
        out = self.step(created=False, paths=["CLAUDE.md"])
        self.assertEqual(out["state"], "done")
        self.assertEqual(self.git("ls-files").splitlines(), ["CLAUDE.md"])
        self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), "master")
        self.assertIsNone(out["applied"]["branch"])
        self.assertIn("master", out["echo"]["branch"])

    def test_a_crash_after_the_commit_is_recognised_by_the_stamp_on_the_next_run(self):
        self.init("master")
        self.write("CLAUDE.md")
        self.step(created=False, paths=["CLAUDE.md"])
        again = self.step(created=False, paths=["CLAUDE.md"])
        self.assertEqual((again["state"], again["echo"]["root_commit"]["ours"]), ("kept", True))
        self.assertEqual(self.git("rev-list", "--count", "HEAD"), "1")

    def test_a_staged_path_the_scaffold_did_not_add_is_refused_and_no_commit_is_made(self):
        self.init("main")
        self.write("CLAUDE.md")
        self.write("mine.txt")
        self.git("add", "mine.txt")
        out = self.step(created=False, paths=["CLAUDE.md"])
        self.assertEqual(out["state"], "failed")
        self.assertIn("staged", out["reason"])
        self.assertFalse(self.has_commit())

    def test_a_named_folder_covers_its_staged_files(self):
        self.init("main")
        self.write("canon/BOOT.md")
        self.git("add", "canon")
        self.assertEqual(self.step(created=False, paths=["canon"])["state"], "done")
        self.assertEqual(self.git("ls-files").splitlines(), ["canon/BOOT.md"])

    def test_no_commit_and_no_scaffold_paths_fails_by_name(self):
        self.init("main")
        self.write("mine.txt")
        for paths in (None, []):
            out = self.step(created=False, paths=paths)
            self.assertEqual(out["state"], "failed")
            self.assertIn("no scaffold-added path", out["reason"])

    def test_a_repo_with_two_root_commits_keeps_its_history_and_still_gets_identity_and_origin(self):     # qc_a 992923 F5
        self.init("main")
        self.git("-c", "user.name=A", "-c", "user.email=a@example.com", "commit", "--allow-empty", "-m", "first root")
        self.git("checkout", "--orphan", "other")
        self.git("-c", "user.name=B", "-c", "user.email=b@example.com", "commit", "--allow-empty", "-m", "second root")
        self.git("-c", "user.name=B", "-c", "user.email=b@example.com", "merge", "--allow-unrelated-histories", "main", "-m", "join")
        self.assertEqual(len(self.git("rev-list", "--max-parents=0", "HEAD").split()), 2)
        head = self.git("rev-parse", "HEAD")
        out = self.step(created=False, paths=["CLAUDE.md"])
        self.assertEqual(out["state"], "done")
        self.assertIsNone(out["intent"]["commit"])
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("config", "--local", "user.email"), "pat@example.com")
        self.assertEqual(self.git("remote", "get-url", "origin"), ORIGIN)
        self.assertEqual(self.step(created=False, paths=["CLAUDE.md"])["state"], "kept")

    def test_paths_that_are_all_ignored_fail_and_commit_nothing(self):
        self.init("main")
        self.write(".gitignore", "*.log\n")
        self.write("a.log")
        out = self.step(created=False, paths=["a.log"])
        self.assertEqual(out["state"], "failed")
        self.assertFalse(self.has_commit())


class Origin(Base):
    def setUp(self):
        super().setUp()
        self.init("main")
        self.write("a.txt")

    def test_the_same_repo_in_another_form_is_kept(self):
        self.git("remote", "add", "origin", "https://github.com/ACME/widgets")
        out = self.step(created=True, paths=None)
        self.assertEqual(out["state"], "done")
        self.assertEqual(out["echo"]["origin"], {"action": "kept", "url": "https://github.com/ACME/widgets"})
        self.assertEqual(self.git("remote", "get-url", "origin"), "https://github.com/ACME/widgets")

    def test_another_repo_fails_by_name_before_anything_is_written(self):
        self.git("remote", "add", "origin", "git@github.com:acme/other.git")
        out = self.step(created=True, paths=None)
        self.assertEqual(out["state"], "failed")
        self.assertIn("git@github.com:acme/other.git", out["reason"])
        self.assertIn("acme/widgets", out["reason"])
        self.assertEqual(self.git("remote", "get-url", "origin"), "git@github.com:acme/other.git")
        self.assertFalse(self.has_commit())

    def test_a_non_github_origin_fails(self):
        self.git("remote", "add", "origin", "https://example.com/acme/widgets.git")
        self.assertEqual(self.step(created=True, paths=None)["state"], "failed")

    def test_an_ssh_alias_origin_for_the_same_owner_and_repo_is_kept_and_never_changed(self):
        """G120-2: The owner's origins use ssh host aliases (github-acme, github-deploy). Only owner/repo is compared."""
        for url in ("git@github-acme:Acme/Widgets.git", "ssh://git@github-deploy/acme/widgets", "ssh://git@github.com-x:2222/acme/widgets.git",
                    "git@github.com-work:acme/widgets"):
            with self.subTest(url=url):
                self.git("config", "remote.origin.url", url)
                out = self.step(created=True, paths=None)                  # the first url makes the root commit (done); a later one meets that history (kept)
                self.assertIn(out["state"], ("done", "kept"), out.get("reason"))
                self.assertEqual(out["echo"]["origin"]["action"], "kept")
                self.assertEqual(self.git("remote", "get-url", "origin"), url)

    def test_an_alias_for_another_repo_or_a_host_that_is_no_github_alias_still_fails_by_name(self):
        for url in ("git@github-acme:acme/other.git", "ssh://git@github-acme/other/widgets", "git@gitlab.com:acme/widgets.git", "git@myhost:acme/widgets.git",
                    "git@githubx:acme/widgets.git"):
            with self.subTest(url=url):
                self.git("config", "remote.origin.url", url)
                out = self.step(created=True, paths=None)
                self.assertEqual(out["state"], "failed")
                self.assertIn("not acme/widgets", out["reason"])
                self.assertEqual(self.git("remote", "get-url", "origin"), url)
                self.assertFalse(self.has_commit())

    def test_a_token_in_the_origin_url_never_reaches_a_reason_or_an_echo(self):          # qc_a 992923 F1 (synthetic URLs only)
        self.git("remote", "add", "origin", "https://user:tok3n@github.com/acme/other.git")
        out = self.step(created=True, paths=None)
        self.assertEqual(out["state"], "failed")
        self.assertIn("https://github.com/acme/other.git", out["reason"])
        self.assertNotIn("tok3n", out["reason"])
        self.git("remote", "set-url", "origin", "https://user:tok3n@github.com/acme/widgets.git")
        ctx = self.ctx(created=True, paths=None)
        intent = git_step.prepare(ctx)                      # an intent (the repo is not yet complete), so readback can run on it
        git_step.apply(ctx, intent)
        seen = git_step.readback(ctx, intent)
        self.assertNotIn("tok3n", repr(seen))
        self.assertEqual(seen["echo"]["origin"], {"action": "kept", "url": "https://github.com/acme/widgets.git"})
        self.assertEqual(self.git("remote", "get-url", "origin"), "https://user:tok3n@github.com/acme/widgets.git")      # the repo's own url is untouched

    def test_scrub_removes_userinfo_only(self):
        for url, want in (("https://u:p@h.com/a/b", "https://h.com/a/b"), ("ssh://git@github.com/a/b", "ssh://github.com/a/b"),
                          ("git@github.com:a/b.git", "git@github.com:a/b.git"), ("https://github.com/a/b", "https://github.com/a/b"), (None, None)):
            self.assertEqual(git_step._scrub(url), want)


class FillBlanks(Base):
    """G120-2: the Create form drops its blank git fields, so an existing repo's own origin and identity fill them once, before the flow."""

    def setUp(self):
        super().setUp()
        self.init("main")
        self.git("config", "remote.origin.url", "git@github-acme:Acme/Widgets.git")
        self.git("config", "user.name", "Pat Doe")
        self.git("config", "user.email", "pat@example.com")

    def fill(self, run=isolated, **form):
        return git_step.fill_blanks({"project_dir": str(self.root), "owner": "acme", **form}, run=run)

    def test_blank_owner_repo_and_identity_take_the_repos_own(self):
        got = self.fill()
        self.assertEqual((got["owner"], got["repo"], got["git_name"], got["git_email"]), ("acme", "widgets", "Pat Doe", "pat@example.com"))
        got = self.fill(repo="", git_name="  ")
        self.assertEqual((got["owner"], got["repo"], got["git_name"]), ("acme", "widgets", "Pat Doe"))

    def test_a_given_value_always_wins(self):
        got = self.fill(owner="mine", repo="Theirs", git_name="Sam", git_email="sam@example.com")
        self.assertEqual((got["owner"], got["repo"], got["git_name"], got["git_email"]), ("mine", "Theirs", "Sam", "sam@example.com"))

    def test_the_identity_git_resolves_counts_global_included(self):
        self.git("config", "--unset", "user.name")
        self.git("config", "--unset", "user.email")
        glob = self.tmp / "global.gitconfig"
        glob.write_text("[user]\n\tname = Global Gal\n\temail = gal@example.com\n", encoding="utf-8")
        got = self.fill(run=lambda args, **kw: subprocess.run(args, env={**ENV, "GIT_CONFIG_GLOBAL": str(glob)}, **kw))
        self.assertEqual((got["git_name"], got["git_email"]), ("Global Gal", "gal@example.com"))

    def test_nothing_git_can_answer_stays_blank_for_the_steps_own_refusal(self):
        self.git("config", "--unset", "user.name")
        self.git("config", "remote.origin.url", "git@gitlab.com:acme/widgets.git")
        got = self.fill()
        self.assertNotIn("git_name", got)
        self.assertNotIn("repo", got)                                     # an origin that is no github form names no repo
        self.assertEqual(got["git_email"], "pat@example.com")

    def test_the_form_is_left_alone_with_no_git_settings_no_dot_git_or_a_relative_folder(self):
        body = {"project_dir": str(self.root), "display_name": "x"}
        self.assertEqual(git_step.fill_blanks(dict(body), run=isolated), body)                  # the git step is opt-in: no key named, nothing added
        bare = self.tmp / "bare"
        bare.mkdir()
        body = {"project_dir": str(bare), "owner": "acme"}
        self.assertEqual(git_step.fill_blanks(dict(body), run=isolated), body)
        body = {"project_dir": "proj", "owner": "acme"}
        self.assertEqual(git_step.fill_blanks(dict(body), run=isolated), body)

    def test_a_token_in_the_origin_is_never_copied_into_the_form(self):
        self.git("config", "remote.origin.url", "https://user:tok3n@github.com/acme/widgets.git")
        self.assertNotIn("tok3n", repr(self.fill()))


class Refusals(Base):
    def test_a_key_the_step_does_not_handle_is_refused_by_name(self):
        out = self.step(branch="dev")
        self.assertEqual(out["state"], "failed")
        self.assertIn("['branch']", out["reason"])

    def test_a_missing_field_is_named(self):
        ctx = self.ctx()
        del ctx.form["owner"]
        out = drive(ctx)
        self.assertEqual(out["state"], "failed")
        self.assertIn("owner", out["reason"])

    def test_bad_values_are_refused_before_git_runs(self):
        self.init("main")
        for over in ({"owner": "a/b"}, {"repo": "x.git"}, {"repo": ".."}, {"git_email": "no-at"}, {"git_name": "two\nlines"},
                     {"git_name": " "}, {"created": "yes"}, {"paths": ["../x"]}, {"paths": ["C:/x"]}, {"paths": "a.txt"},
                     {"create_id": "short"}, {"create_id": "has space 12345"}, {"create_id": "line\nbreak1234"}):
            with self.subTest(over):
                self.assertEqual(self.step(**over)["state"], "failed")
        self.assertNotEqual(isolated(["git", "-C", str(self.root), "config", "--local", "--get", "user.name"], capture_output=True).returncode, 0)

    def test_a_name_or_email_starting_with_a_dash_is_refused_and_nothing_is_written(self):      # F6
        self.init("main")
        for over in ({"git_name": "-Pat"}, {"git_name": "  --global"}, {"git_email": "-x@example.com"}):
            with self.subTest(over):
                out = self.step(**over)
                self.assertEqual(out["state"], "failed")
                self.assertIn("must not start with '-'", out["reason"])
        self.assertNotEqual(isolated(["git", "-C", str(self.root), "config", "--local", "--get", "user.name"], capture_output=True).returncode, 0)

    def test_git_is_run_with_utf8_text_and_no_stdin(self):          # F2, F9
        seen = []
        def spy(args, **kw):
            seen.append(kw)
            return isolated(args, **kw)
        ctx = self.ctx()
        ctx.run = spy
        git_step.prepare(ctx)
        self.assertTrue(seen)
        for kw in seen:
            self.assertEqual((kw["encoding"], kw["stdin"]), ("utf-8", subprocess.DEVNULL))

    def test_a_folder_that_is_not_a_repo_fails(self):
        out = self.step(created=True, paths=None)
        self.assertEqual(out["state"], "failed")
        self.assertIn("not a git repository", out["reason"])

    def test_a_subfolder_of_another_repo_is_refused_and_the_parent_is_untouched(self):
        parent = self.tmp / "parent"
        (parent / "child").mkdir(parents=True)
        self.git("init", "--initial-branch=main", root=parent)
        out = drive(self.ctx(project_dir=str(parent / "child"), created=True, paths=None))
        self.assertEqual(out["state"], "failed")
        self.assertIn("inside the repository", out["reason"])
        self.assertNotEqual(isolated(["git", "-C", str(parent), "config", "--local", "--get", "user.name"], capture_output=True).returncode, 0)
        self.assertEqual(self.git("remote", root=parent), "")

    def test_a_relative_project_dir_is_refused(self):
        self.assertEqual(self.step(project_dir="proj")["state"], "failed")

    def test_a_git_that_cannot_run_is_a_named_failure(self):
        def boom(*args, **kw):
            raise FileNotFoundError("git")
        ctx = self.ctx()
        ctx.run = boom
        out = drive(ctx)
        self.assertEqual(out["state"], "failed")
        self.assertIn("FileNotFoundError", out["reason"])


if __name__ == "__main__":
    unittest.main()
