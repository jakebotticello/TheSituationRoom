"""P19-27 (oc#257): room/seat_trust.py writes Claude's folder-trust key for a seat's workspace, only for a folder the room owns.

Every test writes a temp ~/.claude.json through the `path` seam and fakes git through `run`; none reads or writes the real config.

    python -m unittest room.tests.test_seat_trust
"""
import json
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import seat_trust, worktrees

KEYS = ("hasTrustDialogAccepted", "hasClaudeMdExternalIncludesApproved")


NOT_A_REPO = "fatal: not a git repository (or any of the parent directories): .git"


def git(top=None, code=0, error=None, stderr=""):
    """A stand-in for subprocess.run: git's answer for `rev-parse --show-toplevel`."""
    def run(argv, **kw):
        if error:
            raise error
        return subprocess.CompletedProcess(argv, code, stdout=(top + "\n") if top else "", stderr=stderr)
    return run


class SeatTrust(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self._tmp.name)
        self.owned, self.other = base / "owned", base / "other"
        for folder in (self.owned / "wt" / "eng1", self.other / "repo"):
            folder.mkdir(parents=True)
        self.workspace = self.owned / "wt" / "eng1"
        self.config = base / ".claude.json"
        self.config.write_text(json.dumps({"userID": "u", "projects": {"C:/elsewhere": {"keep": 1}}}), encoding="utf-8")
        self.before = self.config.read_bytes()

    def tearDown(self):
        self._tmp.cleanup()

    def go(self, workspace=None, run=None, roots=None):
        return seat_trust.seat_trust(workspace or self.workspace, self.owned / "chairs", roots=[self.owned] if roots is None else roots,
                                     path=self.config, run=run or git(self.workspace.as_posix()))

    def projects(self):
        return json.loads(self.config.read_text(encoding="utf-8"))["projects"]

    def test_a_worktree_under_an_owned_folder_is_trusted_by_its_git_top_level(self):
        self.assertEqual(self.go(), "set")
        entry = self.projects()[self.workspace.as_posix()]
        self.assertEqual([entry.get(key) for key in KEYS], [True, True])
        self.assertEqual(self.projects()["C:/elsewhere"], {"keep": 1})
        whole = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual((whole["userID"], whole["hasCompletedClaudeInChromeOnboarding"]), ("u", True))

    def test_a_second_spawn_finds_it_already_there(self):
        self.go()
        self.assertEqual(self.go(), "already")

    def test_a_folder_that_is_no_repo_is_trusted_as_exactly_itself_never_its_parent(self):
        self.assertEqual(self.go(run=git(code=128, stderr=NOT_A_REPO)), "set")
        self.assertEqual(sorted(self.projects()), sorted(["C:/elsewhere", self.workspace.as_posix()]))

    def test_only_an_affirmative_not_a_repo_may_fall_back_any_other_git_failure_writes_nothing(self):
        for name, run in (("unsafe repository", git(code=128, stderr="fatal: detected dubious ownership in repository at 'C:/x'")),
                          ("corrupt repository", git(code=128, stderr="fatal: bad object HEAD")),
                          ("failed with no words", git(code=1)),
                          ("ok with no answer", git(code=0))):
            with self.subTest(name):
                self.assertEqual(self.go(run=run), "refused")
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_red_control_a_workspace_outside_the_rooms_folders_writes_nothing(self):
        self.assertEqual(self.go(workspace=self.other / "repo", run=git((self.other / "repo").as_posix())), "refused")
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_a_git_top_level_that_escapes_to_a_broader_parent_writes_nothing(self):
        self.assertEqual(self.go(run=git(self.owned.parent.as_posix())), "refused")
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_git_that_cannot_answer_writes_nothing(self):
        for error in (OSError("no git"), subprocess.TimeoutExpired("git", 30)):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.go(run=git(error=error)), "refused")
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_a_worktrees_root_the_room_cannot_prove_writes_nothing(self):
        with mock.patch.object(worktrees, "root", side_effect=worktrees.WorktreeRootError("unproven")):
            self.assertEqual(seat_trust.seat_trust(self.workspace, self.owned / "chairs", path=self.config, run=git(self.workspace.as_posix())), "refused")
        self.assertEqual(self.config.read_bytes(), self.before)

    def test_a_missing_config_is_refused_and_not_created(self):
        self.config.unlink()
        self.assertEqual(self.go(), "refused")
        self.assertFalse(self.config.exists())

    def test_the_owned_roots_are_the_project_the_builders_root_and_the_chairs_root(self):
        with mock.patch.object(worktrees, "root", return_value="C:/wt-root"), mock.patch.object(seat_trust.config, "PROJECT_DIR", "C:/proj"):
            self.assertEqual(seat_trust.owned_roots("C:/chairs"), ["C:/proj", "C:/wt-root", "C:/chairs"])


if __name__ == "__main__":
    unittest.main()
