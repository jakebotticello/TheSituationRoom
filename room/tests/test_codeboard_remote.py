"""The pull-request seam, with a stand-in provider and the local pull-ref one over temporary repositories. Nothing
leaves the machine."""
import subprocess
import unittest

from room import codeboard_remote
from room.tests.test_codeboard_source import ENGI, RepoCase


class Provider:
    name = "forge"

    def __init__(self, answer):
        self.answer = answer

    def fetch(self, repo, root, number):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class PullRequests(RepoCase):
    def resolve(self):
        return self.write("target.resolve", request={"kind": "pr", "number": 7})

    def test_without_a_provider_the_refusal_says_so(self):
        out = self.resolve()
        self.assertEqual((out["error"], out["detail"]),
                         ("unavailable", "no remote provider is configured for pull requests"))

    def test_the_base_is_where_the_head_left_the_base_branch(self):
        self.git("checkout", "-q", "-b", "topic")
        self.put("topic.txt", "topic\n")
        head = self.commit("topic work")
        self.git("checkout", "-q", "main")
        self.put("main.txt", "main\n")
        tip = self.commit("main moved on")
        self.remote.provider = Provider({"base": tip, "head": head, "title": "Topic"})
        out = self.resolve()
        self.assertEqual(out["target"], {"kind": "pr", "provider": "forge", "number": 7, "base": self.first,
                                         "head": head, "title": "Topic"})
        self.assertEqual((out["pins"], out["notes"]), ({"base": self.at(self.first), "head": self.at(head)}, []))

    def test_a_provider_that_cannot_answer_is_named(self):
        for answer, word in ((RuntimeError("no credential"), "no credential"),
                             ({"base": self.first, "head": "f" * 40}, "not in 'demo'"),
                             ({"head": self.first}, "KeyError")):
            with self.subTest(word=word):
                self.remote.provider = Provider(answer)
                out = self.resolve()
                self.assertEqual(out["error"], "unavailable")
                self.assertIn(word, out["detail"])
                self.assertIn("forge", out["detail"])


class LocalPullRefs(RepoCase):
    def setUp(self):
        super().setUp()
        self.remote.provider = codeboard_remote.LocalPulls()

    def merged(self, onto, other):
        """The id of a merge of `other` into `onto`, made off any branch."""
        self.git("checkout", "-q", "--detach", onto)
        self.git("merge", "-q", "--no-ff", "-m", "test merge", other)
        made = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "main")
        return made

    def ref(self, end, commit):
        self.git("update-ref", f"refs/pull/7/{end}", commit)

    def pull(self):
        """-> (base tip, head, test merge), with pull request 7's two refs standing in the repository."""
        self.git("checkout", "-q", "-b", "topic")
        self.put("topic.txt", "topic\n")
        head = self.commit("topic work")
        self.git("checkout", "-q", "main")
        self.put("main.txt", "main\n")
        tip = self.commit("main moved on")
        merge = self.merged(tip, head)
        self.ref("head", head)
        self.ref("merge", merge)
        return tip, head, merge

    def resolve(self, **args):
        return self.write("target.resolve", request={"kind": "pr", "number": 7}, **args)

    def test_the_fetched_refs_resolve_as_a_cached_test_merge_snapshot(self):
        tip, head, merge = self.pull()
        # [UNVERIFIED] until a walk over a real pull request: that GitHub orders refs/pull/N/merge's parents (base,
        # head), as git's own merge of the head into the base does here. The provider rests on this order.
        self.assertEqual(self.git("rev-parse", f"{merge}^1", f"{merge}^2").split(), [tip, head])
        said = (f"local cached test-merge snapshot; current base freshness unknown (head {head}, merge {merge}, "
                f"base parent {tip}; fetch time unknown)")
        out = self.resolve()
        self.assertEqual(out["target"], {"kind": "pr", "provider": "local-pulls", "number": 7, "base": self.first,
                                         "head": head, "title": said})
        self.assertEqual((out["pins"], out["notes"]), ({"base": self.at(self.first), "head": self.at(head)}, [said]))

    def test_refs_that_are_missing_or_do_not_match_are_refused_by_name(self):
        def refused(*words):
            out = self.resolve()
            self.assertEqual(out["error"], "unavailable", out)
            for word in words:
                self.assertIn(word, out["detail"])

        refused("refs/pull/7/head and refs/pull/7/merge not in 'demo'")
        self.ref("head", self.first)
        refused("refs/pull/7/merge not in 'demo'")
        tip, head, merge = self.pull()
        for name, moved in (("the head moved on", ("head", self.merged(head, tip))),
                            ("the parents the other way round", ("merge", self.merged(head, tip))),
                            ("not a merge", ("merge", head))):
            with self.subTest(name):
                self.ref("head", head)
                self.ref("merge", merge)
                self.ref(*moved)
                refused("refs/pull/7/merge", "as its second parent")

    def test_an_object_the_repository_does_not_hold_is_refused_and_never_fetched(self):
        _, head, _ = self.pull()
        self.write("board.create", document=self.board(self.at(self.first), [self.peek()]))
        self.git("config", "uploadpack.allowFilter", "true")
        partial = self.dir / "partial"                          # commits and trees, no file contents
        self.git("clone", "-q", "--no-checkout", "--filter=blob:none", self.repo.as_uri(), str(partial))
        self.repo = partial                                     # the project is the clone from here on
        self.git("fetch", "-q", "origin", "+refs/pull/7/head:refs/pull/7/head", "+refs/pull/7/merge:refs/pull/7/merge")
        view = self.source.view(ENGI, self.at(head))
        self.assertEqual(self.source.load(view, ["nowhere.py"])["nowhere.py"].status, "absent")
        out = self.resolve(boardId="board-a", version=1)        # the report reads the board's reference at the new pins
        self.assertEqual(out["error"], "unavailable", out)
        self.assertIn("'src/loader.py'", out["detail"])
        self.assertIn("not in the local repository", out["detail"])
        # the control: left to itself, git fetches that very file from the clone's origin
        fetched = subprocess.run(["git", "-C", str(partial), "cat-file", "-p", f"{head}:src/loader.py"],
                                 capture_output=True, check=True)
        self.assertIn(b"def load", fetched.stdout)


if __name__ == "__main__":
    unittest.main()
