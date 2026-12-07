"""orch#144 S7b: the Steward's own rules file and judge, against the REAL rules engine (no fake verdicts).

    python -m unittest room.tests.test_steward_rules
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, rules, steward_judge as sj

REPO = "C:/projects/sample/tsar"
WT = f"{REPO}/_scratch/wt/w1"
OPS = [("fetch", {}, None), ("worktree_list", {}, None), ("prune", {}, None), ("status", {}, WT),
       ("worktree_add", {"name": "n1", "branch": "feat/x", "base_ref": "main"}, None), ("worktree_remove", {"name": "n1"}, None),
       ("worktree_stash_remove", {"name": "n1"}, None),
       ("ff", {"source_ref": "main"}, WT), ("branch_delete", {"branch": "feat/x"}, None)]


def judge(command, actor=sj.STEWARD_ACTOR):
    return sj.judge(command, actor, REPO)


class Allowed(unittest.TestCase):
    def test_every_op_renders_to_a_command_the_file_allows_by_its_own_row(self):
        for op, args, where in OPS:
            with self.subTest(op=op):
                command = " ".join(sj.render(op, args, REPO, where))
                verdict = judge(command)
                self.assertEqual(verdict["disposition"], "allow", (command, verdict))
                self.assertTrue(verdict["class"].startswith("steward ") and verdict["class"] != "steward default", verdict)

    def test_the_file_parses_with_the_engines_own_parser_and_ends_in_a_catch_all_deny(self):
        doc = rules.parse(sj.RULES_PATH.read_text(encoding="utf-8"))
        last = doc["rules"][-1]
        self.assertEqual((last["class"], last["disposition"], last["tool"]), ("steward default", "deny", ["*"]))
        self.assertTrue(all(r["disposition"] == "allow" for r in doc["rules"] if r["class"] != "steward floor" and r is not last))

    def test_no_row_carries_protected_write_the_one_key_that_reads_the_targets_chair_bindings(self):
        doc = rules.parse(sj.RULES_PATH.read_text(encoding="utf-8"))
        self.assertEqual([r["class"] for r in doc["rules"] if "protected_write" in r], [])


class Denied(unittest.TestCase):
    def test_the_floor_is_denied_in_every_form(self):
        for tail in ("reset --hard", "clean -fd", "commit -m x", "add -A", "push origin main", "config user.name x", "checkout -- a.txt",
                     "branch -D feat/x", "worktree remove --force _scratch/wt/w1", "merge --ff-only main --force", "reflog expire --all",
                     "update-ref -d refs/heads/x", "restore a.txt", "rm a.txt", "gc"):
            with self.subTest(tail=tail):
                verdict = judge(f"git -C {REPO} {tail}")
                if verdict["rule"] == "builtin":              # the engine's own secret/config verdict runs first and may escalate: still never an allow
                    self.assertIn(verdict["disposition"], ("deny", "escalate"), verdict)
                else:
                    self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "steward floor"), verdict)

    def test_a_command_line_config_override_is_denied_even_on_an_allowed_op(self):
        for flag in ("-c core.hooksPath=x", "-c core.fsmonitor=true", "-c alias.fetch=!x"):
            with self.subTest(flag=flag):
                self.assertEqual(judge(f"git {flag} -C {REPO} fetch origin")["disposition"], "deny")

    def test_anything_else_falls_to_the_catch_all_deny(self):
        for command in (f"git -C {REPO} log", f"git -C {REPO} stash push -u", f"git -C {REPO} rebase main", f"git -C {REPO} fetch origin; whoami",
                        f"git -C {REPO} fetch origin && rm -rf x", "rm -rf x", f"git -C {REPO} worktree add --detach {WT} main"):
            with self.subTest(command=command):
                verdict = judge(command)
                self.assertEqual(verdict["disposition"], "deny", verdict)

    def test_the_backup_stash_and_pin_are_two_exact_allows_and_every_other_form_is_denied(self):
        rid, oid = "a" * 32, "b" * 40
        stash, pin = " ".join(sj.render_stash(WT, rid)), " ".join(sj.render_pin(REPO, rid, oid))
        self.assertEqual((judge(stash)["class"], judge(pin)["class"]), ("steward backup stash", "steward backup pin"))
        for command in (f"git -C {REPO} stash push -u -m steward-backup-{rid}",              # not inside _scratch/wt
                        f"git -C {WT} stash push -u -m other-{rid}", f"git -C {WT} stash push -a -m steward-backup-{rid}",
                        f"git -C {WT} stash push -u -m steward-backup-{rid} -- a.txt", f"git -C {WT} stash drop", f"git -C {WT} stash pop",
                        f"git -C {WT} stash clear", f"git -C {REPO} tag steward-backup/{rid}", f"git -C {REPO} tag steward-backup/{rid} {oid} -f",
                        f"git -C {REPO} tag -d steward-backup/{rid}", f"git -C {REPO} tag v1 {oid}", f"git -C {REPO} tag steward-backup/{rid} main",
                        f"git -C {REPO} update-ref refs/steward-backups/{rid} {oid}", f"git -C {REPO} worktree remove --force {WT}"):
            with self.subTest(command=command):
                self.assertEqual(judge(command)["disposition"], "deny", command)

    def test_the_backup_renderers_refuse_a_bad_receipt_oid_or_path(self):
        for call in (lambda: sj.render_stash(WT, "short"), lambda: sj.render_stash(WT, "A" * 32), lambda: sj.render_stash("a b", "a" * 32),
                     lambda: sj.render_pin(REPO, "a" * 32, "b" * 39), lambda: sj.render_pin(REPO, "a" * 32, "main")):
            with self.assertRaises(sj.ArgError):
                call()

    def test_a_worktree_remove_outside_scratch_wt_is_not_allowed(self):
        self.assertEqual(judge(f"git -C {REPO} worktree remove {REPO}/room")["disposition"], "deny")


class Actor(unittest.TestCase):
    def test_a_non_steward_actor_is_refused_before_the_engine_is_called(self):
        command = " ".join(sj.render("fetch", {}, REPO))
        self.assertEqual(judge(command)["disposition"], "allow")
        with mock.patch.object(rules.Rules, "evaluate", side_effect=AssertionError("the engine was called")) as engine:
            for actor in ("oc", "desk", "engi5", "", None, "STEWARD", "steward ", "steward\n"):
                with self.subTest(actor=actor):
                    verdict = judge(command, actor)
                    self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "steward actor"))
            engine.assert_not_called()

    def test_the_rows_match_nothing_but_the_steward_even_through_the_isolated_engine(self):
        command = " ".join(sj.render("fetch", {}, REPO))
        self.assertEqual(sj._isolated().evaluate("PowerShell", {"command": command}, REPO, REPO, chair="oc")["disposition"], "deny")

    def test_it_has_no_roles_and_no_permissions(self):
        engine = sj._isolated()
        self.assertEqual((engine.roles("steward"), engine.permissions_of("steward"), engine.boot_reads), ((), (), None))


class Independence(unittest.TestCase):
    def test_the_targets_rules_toml_is_never_consulted(self):
        command = " ".join(sj.render("fetch", {}, REPO))
        with tempfile.TemporaryDirectory() as tmp:
            deny_all = pathlib.Path(tmp) / "rules.toml"
            deny_all.write_text('[[rule]]\nclass = "x"\ntool = ["*"]\ndisposition = "deny"\nwhy = "everything"\n', encoding="utf-8")
            with mock.patch.object(config, "RULES", deny_all):
                self.assertEqual(judge(command)["disposition"], "allow")
        self.assertEqual(pathlib.Path(sj._isolated().path), sj.RULES_PATH)
        self.assertNotEqual(sj.RULES_PATH.name, pathlib.Path(config.RULES).name)

    def test_a_broken_steward_file_opens_nothing(self):
        broken = rules.Rules(path=pathlib.Path(tempfile.gettempdir()) / "no_such_steward_rules.toml")
        with mock.patch.object(sj, "_isolated", return_value=broken):
            verdict = judge(" ".join(sj.render("fetch", {}, REPO)))
        self.assertEqual((verdict["disposition"], verdict["class"]), ("deny", "steward rules"))


class ConfigSurface(unittest.TestCase):
    """The file is sealed like rules.toml: a chair's write to it is judged the same way."""

    def test_the_name_joins_the_sealed_config_list(self):
        self.assertIn("steward_rules.toml", rules.ROOM_CONFIG_NAMES)
        self.assertIn(rules.resolve.real(str(pathlib.Path(config.REPO) / "room" / "steward_rules.toml")), rules._meta_paths())

    def test_a_write_to_it_gets_the_verdict_a_write_to_rules_toml_gets(self):
        engine = rules.Rules()
        for tool, key in (("Write", "file_path"), ("Edit", "file_path")):
            got = {name: engine.evaluate(tool, {key: f"{config.REPO}/room/{name}", "content": "x"}, str(config.REPO), str(config.REPO), chair="eng")
                   for name in ("rules.toml", "steward_rules.toml")}
            with self.subTest(tool=tool):
                self.assertEqual({k: got["rules.toml"][k] for k in ("class", "disposition")},
                                 {k: got["steward_rules.toml"][k] for k in ("class", "disposition")}, got)
        shell = {name: engine.evaluate("PowerShell", {"command": f"Set-Content {config.REPO}/room/{name} x"}, str(config.REPO), str(config.REPO),
                                       chair="eng")["disposition"] for name in ("rules.toml", "steward_rules.toml")}
        self.assertEqual(shell["rules.toml"], shell["steward_rules.toml"])


class Render(unittest.TestCase):
    def test_an_unknown_op_a_missing_or_extra_argument_and_a_bad_name_are_refused_by_name(self):
        for op, args, where in (("log", {}, None), ("fetch", {"x": 1}, None), ("worktree_add", {"name": "n"}, None), ("ff", {"source_ref": "main"}, None),
                                ("ff", {"source_ref": "-x"}, WT), ("ff", {"source_ref": "a b"}, WT), ("ff", {"source_ref": "a..b"}, WT),
                                ("branch_delete", {"branch": "x.lock"}, None), ("worktree_remove", {"name": "../x"}, None),
                                ("worktree_remove", {"name": "a/b"}, None), ("status", {}, "C:\\x"), ("status", {}, "a b"), ("fetch", [], None)):
            with self.subTest(op=op, args=args, where=where), self.assertRaises(sj.ArgError):
                sj.render(op, args, REPO, where)

    def test_no_element_of_a_rendered_argv_holds_a_space_or_shell_metacharacter(self):
        for op, args, where in OPS:
            argv = sj.render(op, args, REPO, where)
            with self.subTest(op=op):
                self.assertTrue(all(" " not in a and not set(a) & set(";&|<>`$\"'\n") for a in argv), argv)


if __name__ == "__main__":
    unittest.main()
