"""Own-user producer uses a clean export repo, never a destination or credential."""
import pathlib
import tempfile
import unittest

from unittest.mock import patch

from room import push_bundle
from pushbroker import policy
from tools import push_bundle as hand_run


OID = "a" * 40


class Producer(unittest.TestCase):
    def test_checkout_config_and_refs_are_not_passed_to_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / ".git" / "objects").mkdir(parents=True)
            calls = []
            def run(args, **kw):
                calls.append((args, kw))
                if "cat-file" in args:
                    return "commit\n"
                if "bundle" in args and "create" in args:
                    path = pathlib.Path(args[args.index("create") + 2])
                    path.write_bytes(b"# v2 git bundle\n" + OID.encode() + b" refs/heads/broker-export\n\nPACK")
                return ""
            path = push_bundle.produce(root, "r", OID, root / "git.exe", run=run)
            self.assertEqual(path, root / "_scratch" / "push-bundles" / "r" / (OID + ".bundle"))
            for args, kw in calls:
                self.assertNotIn("--all", args)
                self.assertNotIn("push", args)
                self.assertNotIn(str(root / ".git"), args)
                self.assertEqual(kw["env"]["GIT_OBJECT_DIRECTORY"], str(root / ".git" / "objects"))

    def test_alternates_refused_without_running_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / ".git" / "objects" / "info").mkdir(parents=True)
            (root / ".git" / "objects" / "info" / "alternates").write_text("elsewhere")
            with self.assertRaisesRegex(policy.Refused, "alternates"):
                push_bundle.produce(root, "r", OID, root / "git.exe", run=lambda *a, **k: self.fail("ran git"))


class Build(unittest.TestCase):
    """What the push tool calls: Git by absolute path, and a failure that names a reason and never a path or message."""

    def test_git_comes_from_path_as_an_absolute_path_and_the_bundle_is_returned(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp:
            git = pathlib.Path(tmp) / "git.exe"
            git.touch()
            with patch.object(push_bundle.shutil, "which", return_value=str(git)):
                path = push_bundle.build("W", "r", OID, produce=lambda *a: calls.append(a) or "bundle")
        self.assertEqual(path, "bundle")
        self.assertEqual(calls, [("W", "r", OID, git.resolve())])

    def test_missing_git_is_named(self):
        with patch.object(push_bundle.shutil, "which", return_value=None):
            with self.assertRaisesRegex(policy.Refused, "^push bundle not produced: git unavailable$"):
                push_bundle.build("W", "r", OID, produce=lambda *a: self.fail("produced"))

    def test_a_refusal_keeps_its_fixed_text_and_any_other_failure_is_generic(self):
        def refuse(*a):
            raise policy.Refused("source alternates, shallow or grafts unsupported")

        def explode(*a):
            raise OSError("C:\\private\\path detail")
        with patch.object(push_bundle.shutil, "which", return_value="C:\\git.exe"):
            with self.assertRaisesRegex(policy.Refused, "^push bundle not produced: source alternates, shallow or grafts unsupported$"):
                push_bundle.build("W", "r", OID, produce=refuse)
            with self.assertRaises(policy.Refused) as caught:
                push_bundle.build("W", "r", OID, produce=explode)
        self.assertEqual(str(caught.exception), "push bundle not produced: producer failed")
        self.assertNotIn("private", str(caught.exception))


class HandRun(unittest.TestCase):
    def test_the_wrapper_still_runs_the_same_producer(self):
        with patch.object(hand_run, "produce", return_value="made") as made, \
             patch("sys.argv", ["push_bundle", "W", "r", OID, "--git", "G"]), patch("builtins.print") as shown:
            hand_run.main()
        made.assert_called_once_with("W", "r", OID, "G")
        shown.assert_called_once_with("made")


if __name__ == "__main__":
    unittest.main()
