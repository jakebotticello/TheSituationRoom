"""SKILLCOPY (note room:64857; cxc2 64834; the owner 64771): room/skillcopy.py copies one reviewed in-tree skill file to
~/.claude/skills/<name>/SKILL.md (or the codex root).

    python -m room.skillcopy <src> <name> <src sha256> <absent|base sha256> [claude|codex]

Its own checks (a plain name, the source sha, the target base, no link on the path, only the two roots) are pinned here.
The Desk's single-use @OC grant for the command went with oc#267: there is no rules.py grant, preview or ladder step to
test any more; the command is an ordinary one now.

    python -m unittest room.tests.test_skillcopy
"""
import hashlib
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, skillcopy

SRC = "_scratch/v_SKILL.md"
V1, V2 = b"---\nname: validator\n---\nv1\n", b"---\nname: validator\n---\nv2\n"
SHA1, SHA2 = hashlib.sha256(V1).hexdigest(), hashlib.sha256(V2).hexdigest()


def link_dir(target, link):
    """A junction (or a directory symlink) at `link` to `target`; False when this box can make neither."""
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
        return True
    except (ImportError, OSError):
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False


class Tree:
    """A repo holding the source and a skills root, patched in as config.PROJECT_DIR (the daemon's REPO is left alone, so
    a default that read it would miss the source) and skillcopy.SKILLS."""

    def make_tree(self, base):
        self.repo, self.skills, self.codex = base / "repo", base / "skills", base / "codex_skills"
        (self.repo / "_scratch").mkdir(parents=True)
        self.skills.mkdir()
        self.codex.mkdir()
        (self.repo / SRC).write_bytes(V1)
        for p in (mock.patch.object(config, "PROJECT_DIR", self.repo), mock.patch.object(skillcopy, "SKILLS", self.skills),
                  mock.patch.object(skillcopy, "CODEX_SKILLS", self.codex)):
            p.start()
            self.addCleanup(p.stop)

    def target(self, root=None):
        return (root or self.skills) / "validator" / "SKILL.md"


class Copy(Tree, unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.make_tree(pathlib.Path(os.path.realpath(self._tmp.name)))

    def test_create_then_overwrite_each_under_its_own_base(self):
        self.assertEqual(skillcopy.main([SRC, "validator", SHA1, skillcopy.ABSENT]), 0)
        self.assertEqual(self.target().read_bytes(), V1)
        (self.repo / SRC).write_bytes(V2)
        self.assertEqual(skillcopy.main([SRC, "validator", SHA2, SHA1]), 0)
        self.assertEqual(self.target().read_bytes(), V2)
        self.assertEqual(list(self.target().parent.iterdir()), [self.target()], "no temp file left behind")

    def test_the_red_controls_refuse_by_name_and_write_nothing(self):
        self.target().parent.mkdir()
        self.target().write_bytes(V2)
        for name, sha, base, src, word in (
                ("settings.json", SHA1, SHA2, SRC, "plain skill name"),
                ("..", SHA1, SHA2, SRC, "plain skill name"),
                ("../validator", SHA1, SHA2, SRC, "plain skill name"),
                ("validator/README.md", SHA1, SHA2, SRC, "plain skill name"),
                ("validator", "0" * 64, SHA2, SRC, "changed after review"),          # mismatched source sha
                ("validator", SHA1, SHA1, SRC, "base changed"),                     # a changed target base
                ("validator", SHA1, skillcopy.ABSENT, SRC, "base changed"),         # 'absent' over a file
                ("validator", SHA1, SHA2, "../repo/" + SRC, "plain repo-relative")):
            with self.subTest(name=name, word=word):
                with self.assertRaisesRegex(skillcopy.Refused, word):
                    skillcopy.copy(src, name, sha, base)
        self.assertEqual(self.target().read_bytes(), V2)
        self.assertEqual([p.name for p in self.skills.iterdir()], ["validator"])
        self.assertEqual(skillcopy.main([SRC, "settings.json", SHA1, skillcopy.ABSENT]), 2)

    def test_the_codex_root_writes_its_own_folder_and_leaves_claudes_alone(self):
        """oc#214: the fifth word picks the codex root; the four-word form stays claude's."""
        self.assertEqual(skillcopy.main([SRC, "validator", SHA1, skillcopy.ABSENT, "codex"]), 0)
        self.assertEqual(self.target(self.codex).read_bytes(), V1)
        self.assertEqual(list(self.skills.iterdir()), [])
        self.assertEqual(skillcopy.main([SRC, "validator", SHA1, skillcopy.ABSENT, "claude"]), 0)
        self.assertEqual(self.target().read_bytes(), V1)

    def test_any_other_root_is_refused_and_writes_nothing(self):
        for root in ("elsewhere", "CODEX", "", str(self.repo), "C:/Users/x/.codex/skills", "../skills"):
            with self.subTest(root=root):
                self.assertEqual(skillcopy.main([SRC, "validator", SHA1, skillcopy.ABSENT, root]), 2)
                with self.assertRaisesRegex(skillcopy.Refused, "not a skills root"):
                    skillcopy.root_dir(root)
        self.assertEqual((list(self.skills.iterdir()), list(self.codex.iterdir())), ([], []))
        self.assertEqual(skillcopy.main([SRC, "validator", SHA1, skillcopy.ABSENT, "codex", "extra"]), 2)

    def test_a_link_at_the_target_folder_or_a_parent_is_refused(self):
        elsewhere = self.repo / "elsewhere"
        elsewhere.mkdir()
        if not link_dir(elsewhere, self.skills / "validator"):
            self.skipTest("no junction or symlink here")
        with self.assertRaisesRegex(skillcopy.Refused, "link or reparse point"):
            skillcopy.copy(SRC, "validator", SHA1, skillcopy.ABSENT)
        linked_root = self.repo / "skills_link"
        link_dir(self.skills, linked_root)
        with self.assertRaisesRegex(skillcopy.Refused, "link or reparse point"):
            skillcopy.copy(SRC, "other", SHA1, skillcopy.ABSENT, root=linked_root)
        self.assertEqual(list(elsewhere.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
