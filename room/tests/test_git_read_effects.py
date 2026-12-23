"""Whole-call policy regressions: commands are strings, never executed."""
import _winapi
import contextlib
from unittest import mock

from room import config, rules
from room.tests.outside_topology import outside_topology
from room.tests.test_config_reads import QueryFixture


class GitReadEffects(QueryFixture):
    def test_format_value_relief_never_erases_neighboring_effects(self):
        read = f"{self.prefix} log --format=%h%x20%<(90,trunc)%s"
        commands = [read + tail for tail in (">out.txt", ";echo x", " --textconv", " --ext-diff")]
        commands += [f"{self.prefix} log -- --format=%h%x20%<(90,trunc)%s>out.txt",
                     f"{self.prefix} log --grep='--output' --output=out.txt",
                     f"{self.prefix} log --format=--output=%h --output=out.txt"]
        for tool in ("Bash", "PowerShell"):
            for command in commands:
                with self.subTest(tool=tool, command=command):
                    self.refused(command, tool)

    def test_every_allow_exit_is_guarded_after_refinement(self):
        command = f"{self.prefix} log --output=out.txt"
        ask = rules._verdict("destructive", "escalate", "fixture")
        for branch in ("routine", "_desk_repo_git", "_desk_worktree_git"):
            with self.subTest(branch=branch), \
                 mock.patch.object(self.policy, "_evaluate", return_value=(ask, True)), \
                 mock.patch.object(rules, "routine", return_value="fixture" if branch == "routine" else None), \
                 mock.patch.object(rules, "_desk_repo_git", return_value="fixture" if branch == "_desk_repo_git" else None), \
                 mock.patch.object(rules, "_desk_worktree_git", return_value="fixture" if branch == "_desk_worktree_git" else None):
                self.assertEqual(self.baseline(command, "Bash")["disposition"], "allow")
                self.assertEqual(self.ev(command, "Bash")["class"], "git read effects")
                self.refused(command, "Bash")

    def test_prior_denies_asks_and_unlocated_results_keep_their_entire_verdict(self):
        commands = [f"{self.prefix} log {tail}" for tail in (
            "--output=out.txt; git reset --hard", "--output=out.txt; git push origin HEAD",
            "--output=$unknown", "-- " + (self.repo / "room/rules.py").as_posix(),
            "-- " + (self.private / "room.token").as_posix())]
        for role in ("ENG", "VAL", "DESK", "OC"):
            self.held = (role,)
            for tool in ("Bash", "PowerShell"):
                for command in commands:
                    before = self.baseline(command, tool)
                    with self.subTest(role=role, tool=tool, command=command):
                        self.assertNotEqual(before["disposition"], "allow", before)
                        self.assertEqual(self.ev(command, tool), before)

    def test_only_the_complete_existing_read_composition_is_exempt(self):
        source = f"git -C {self.repo.as_posix()} show HEAD:room/rules.py"
        certified = source + " | wc -l"
        for tool in ("Bash", "PowerShell"):
            for command in (certified, certified + "; " + source + " | head -3"):
                with self.subTest(tool=tool, command=command):
                    self.assertIsNotNone(rules._read_pipeline_operands(command))
                    self.assertEqual(self.ev(command, tool), self.baseline(command, tool))
            for tail in (" | cat", "; echo x", " && echo x", " || echo x", " > out.txt",
                         " | wc -l extra.txt", " | tee out.txt", "; " + certified + " > out.txt"):
                command = certified + tail
                with self.subTest(tool=tool, command=command):
                    self.assertIsNone(rules._read_pipeline_operands(command))
                    self.refused(command, tool)

    def test_a_base_blob_piped_to_the_qc_ruff_is_one_exempt_composition_and_only_that(self):
        """P23-274 G7: VAL and QCA lint a commit's blob on stdin. The pipe is exempt only as `git show <switches> <hex>:<path> | <project's
        QC ruff> check --no-fix --no-cache --isolated --stdin-filename <name> -`; each variation below is not."""
        repo = self.repo.as_posix()
        ruff = f"{repo}/_scratch/qc/.venv/Scripts/ruff.exe"
        lint = f"{ruff} check --no-fix --no-cache --isolated --stdin-filename room/guests.py -"
        show = f"git -C {repo} show --no-textconv --no-ext-diff f117c2bc:room/guests.py"
        certified = f"{show} | {lint}"
        operands = rules._read_pipeline_operands(certified)
        self.assertEqual(operands[0], {"f117c2bc:room/guests.py", "room/guests.py"})
        self.assertEqual(rules._read_pipeline_operands(certified.replace("git -C", "git --no-pager -C"))[0], operands[0])
        self.assertIsNotNone(rules._read_pipeline_operands(f"{show} | {lint} | head -20"))
        self.assertIsNotNone(rules._read_pipeline_operands(f"cat {repo}/room/rules.py | {lint}"))        # control: cat sources a stdin read
        for tool in ("Bash", "PowerShell"):
            with self.subTest(tool=tool):
                self.assertEqual(self.ev(certified, tool), self.baseline(certified, tool))
        variations = [
            show.replace(" --no-textconv --no-ext-diff", "") + " | " + lint,                    # no driver switches
            show.replace(" --no-ext-diff", "") + " | " + lint, show.replace(" --no-textconv", "") + " | " + lint,
            show.replace("f117c2bc", "main") + " | " + lint, show.replace("f117c2bc", "F117C2BC") + " | " + lint,
            show.replace("f117c2bc:", "f117c2bc..HEAD:") + " | " + lint, show.replace("room/guests.py", "../x.py") + " | " + lint,
            show.replace("show", "-c core.pager=x show") + " | " + lint,
            f"{show} | {lint.replace('--no-fix', '--fix')}", f"{show} | {lint.replace(' --no-fix', '')}",
            f"{show} | {lint.replace(' --isolated', '')}", f"{show} | {lint.replace(' --no-cache', '')}",
            f"{show} | {lint} --output-file out.txt", f"{show} | {lint.replace('check', 'format')}",
            f"{show} | {lint.replace('room/guests.py', '../guests.py')}", f"{show} | {lint} extra",
            f"{show} | {ruff.replace('qc', 'other')} check --no-fix --no-cache --isolated --stdin-filename room/guests.py -",
            f"{show} | {ruff.replace('_scratch/qc', '_scratch/x/../qc')} check --no-fix --no-cache --isolated --stdin-filename a.py -",
            f"{show} | C:/elsewhere/ruff.exe check --no-fix --no-cache --isolated --stdin-filename room/guests.py -",
            f"{certified} > out.txt", f"{certified}; echo x", f"{certified} | cat"]
        for command in variations:
            with self.subTest(command=command):
                self.assertIsNone(rules._read_pipeline_operands(command))
                for tool in ("Bash", "PowerShell"):
                    self.refused(command, tool)                  # each carries a git show, so the guard holds what the pipe no longer excuses
        for command in (lint, f"echo x | {lint}", f"{lint} > out.txt"):                 # a ruff with no git show is not a pipeline source
            with self.subTest(command=command):
                self.assertIsNone(rules._read_pipeline_operands(command))

    def test_ordinary_reads_and_data_keep_exact_baseline_verdicts(self):
        controls = [f"{self.prefix} {tail}" for tail in (
            "log --oneline -3", "show --no-textconv --no-ext-diff HEAD", "diff --stat",
            "log --format=%h%x20%<(90,trunc)%s", "show --pretty=tformat:%h%x20%<(5)%s HEAD",
            "log --format=--output=%h", "log -- --output=out.txt", "show -- --textconv",
            "log --grep='--output --textconv ; >'", 'log --format="== %h%n%B"')]
        controls += ["echo 'git log --output=out.txt; echo x'", "git status --short",
                     "git -c core.pager=driver diff --stat", "rg 'git log' room/",
                     "git -c k='a log --oneline -3"]
        for role in ("ENG", "VAL", "DESK", "OC"):
            self.held = (role,)
            for tool in ("Bash", "PowerShell"):
                for command in controls:
                    with self.subTest(role=role, tool=tool, command=command):
                        self.assertEqual(self.ev(command, tool), self.baseline(command, tool))

    # P23-273: `git show <hex>[:<path>] > <file>` into the project's _scratch (an ENG holder) or a chair's work/ (the Desk) ----------
    def show_targets(self):
        scratch = (self.repo / "_scratch").as_posix()
        work = (config.CHAIRS_ROOT / "cxc2" / "work" / "review").as_posix()
        return scratch + "/x.diff", work + "/x.diff"

    def sev(self, command, tool, baseline=False):
        """The verdict with the repo as workspace and cwd, as a live chair has it. Needs outside_topology(self) first: the fixture's
        state and chairs roots lie inside the repo, and a workspace that holds a secret root is dropped (every write asks, #55)."""
        guard = mock.patch.object(rules, "_git_read_effect", return_value=None) if baseline else contextlib.nullcontext()
        with guard:
            return self.policy.evaluate(tool, {"command": command}, str(self.repo), str(self.repo), chair="reader")

    def test_a_show_into_scratch_or_chair_work_is_the_only_redirect_that_lifts(self):
        outside_topology(self)
        scratch, work = self.show_targets()
        blob = "--no-textconv --no-ext-diff abc1234:room/rules.py"
        for held, command in ((("ENG",), f"git show abc1234 > {scratch}"),
                              (("ENG",), f"git --no-pager show {blob} > {scratch}"),
                              (("ENG",), f"git.exe --no-pager -C {self.repo.as_posix()} show {blob} > {scratch}"),
                              (("ENG",), f"git show --no-textconv --no-ext-diff abc1234 > {scratch}"),
                              (("ENG", "DESK"), f"git show abc1234 > {scratch}"),
                              (("ENG", "DESK"), f"git show abc1234 > {work}"),
                              (("DESK",), f"git show abc1234 > {work}"),
                              (("DESK",), f"git --no-pager show {blob} > {work}")):
            self.held = held
            for tool in ("Bash", "PowerShell"):
                with self.subTest(held=held, tool=tool, command=command):
                    got = self.sev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)
                    self.assertEqual(got, self.sev(command, tool, baseline=True))        # only the guard moved

    def test_every_other_show_redirect_still_asks_or_is_refused(self):
        outside_topology(self)
        scratch, work = self.show_targets()
        repo = self.repo.as_posix()
        sw = "--no-textconv --no-ext-diff"
        commands = [f"git show abc1234 >> {scratch}", f"git show abc1234 2> {scratch}", f"git show abc1234 &> {scratch}",
                    f"git show abc1234 >{scratch}", f"git show abc1234  > {scratch}",
                    f"git show HEAD > {scratch}", f"git show main > {scratch}", f"git show ABC1234 > {scratch}",
                    f"git show abc1234^ > {scratch}", f"git show abc1234~1 > {scratch}", f"git show abc1234..def5678 > {scratch}",
                    f"git show abc12 > {scratch}", f"git show abc1234:room/rules.py > {scratch}",
                    f"git show --no-textconv abc1234:room/rules.py > {scratch}",
                    f"git show --no-ext-diff --no-textconv abc1234:room/rules.py > {scratch}",
                    f"git show {sw} abc1234:../x > {scratch}", f"git show {sw} abc1234:-x > {scratch}",
                    f"git show --stat abc1234 > {scratch}", f"git show --format=%h abc1234 > {scratch}",
                    f"git show --output=x abc1234 > {scratch}", f"git show --textconv abc1234 > {scratch}",
                    f"git show --ext-diff abc1234 > {scratch}", f"git -c core.pager=x show abc1234 > {scratch}",
                    f"git show abc1234 -- room/rules.py > {scratch}",
                    f"git show abc1234 > {scratch}; echo x", f"git show abc1234 > {scratch} && echo x",
                    f"git show abc1234 > {scratch} | cat", f"git show abc1234 | cat > {scratch}",
                    f"git show abc1234 > {scratch}\necho x", f"echo x; git show abc1234 > {scratch}",
                    f"git show abc1234 > {scratch} 2>&1", f"git show abc1234 > '{scratch}'",
                    f"git show abc1234 > {scratch}/$x", f"git show abc1234 > {repo}/_scratch/*.diff",
                    "git show abc1234 > out.txt", "git show abc1234 > _scratch/x.diff", "git show abc1234 > C:/outside/x.diff",
                    f"git show abc1234 > {repo}/room/x.diff", f"git show abc1234 > {repo}/_scratch/../room/x.diff",
                    f"git show abc1234 > {repo}/_scratch", f"git show abc1234 > {repo}/_scratch/.git",
                    f"git show abc1234 > {repo}/.git/config", f"git -C {self.repo.parent.as_posix()} show abc1234 > {scratch}",
                    # revw3 1432847: a wildcard in -C, and any .git component in the output (index and HEAD are repository data)
                    f"git -C {repo}/_scr?tch show abc1234 > {scratch}", f"git -C {repo}/_scratch/* show abc1234 > {scratch}",
                    f"git -C {repo}/[_]scratch show abc1234 > {scratch}",
                    f"git show abc1234 > {repo}/_scratch/clone/.git/index", f"git show abc1234 > {repo}/_scratch/clone/.git/HEAD",
                    f"git show abc1234 > {repo}/_scratch/clone/.GIT/index", f"git show abc1234 > {work.rsplit('/', 1)[0]}/.git/index",
                    f"git -C {repo}/../repo show abc1234 > {scratch}", f"git -C room show abc1234 > {scratch}",
                    f"git show abc1234 > {work}/../settings.json", f"git show abc1234 > {work}/.claude/settings.json",
                    f"git show abc1234 > {config.CHAIRS_ROOT.as_posix()}/cxc2/settings.json",
                    f"git show abc1234 > {config.STATE.as_posix()}/x.diff"]
        for held in (("ENG",), ("ENG", "DESK")):
            self.held = held
            for tool in ("Bash", "PowerShell"):
                guarded = 0
                for command in commands:
                    with self.subTest(held=held, tool=tool, command=command):
                        guarded += self.show_refused(command, tool)
                # not vacuous: a good share of these are allows before the guard, so the guard is what holds them
                self.assertGreaterEqual(guarded, 10, (held, tool))

    def test_the_exceptions_need_their_role(self):
        outside_topology(self)
        scratch, work = self.show_targets()
        for held, target in (((), scratch), ((), work), (("ENG",), work), (("DESK",), scratch), (("VAL",), scratch),
                             (("OC",), scratch), (("REV",), work), (("QCA",), scratch)):
            self.held = held
            for tool in ("Bash", "PowerShell"):
                command = f"git show abc1234 > {target}"
                with self.subTest(held=held, tool=tool, command=command):
                    self.show_refused(command, tool)

    def test_a_qca_export_lifts_only_into_scratch_qc(self):
        """P23-275: the auditor's base-file export is the P23-273 form, and only into <project>/_scratch/qc, strictly below it."""
        outside_topology(self)
        repo, sw = self.repo.as_posix(), "--no-textconv --no-ext-diff"
        qc = f"{repo}/_scratch/qc"
        self.held = ("QCA",)
        for command in (f"git show abc1234 > {qc}/x.diff", f"git show {sw} abc1234 > {qc}/x.diff",
                        f"git --no-pager -C {repo} show {sw} abc1234:room/rules.py > {qc}/base/rules.py"):
            for tool in ("Bash", "PowerShell"):
                with self.subTest(tool=tool, command=command):
                    got = self.sev(command, tool)
                    self.assertEqual((got["disposition"], got["class"]), ("allow", "default"), got)
                    self.assertEqual(got, self.sev(command, tool, baseline=True))            # only the guard moved
        refused = [f"git show abc1234 > {repo}/_scratch/x.diff", f"git show abc1234 > {qc}", f"git show abc1234 > {qc}/../x.diff",
                   f"git show abc1234 > {repo}/_scratch/qcx/x.diff", f"git show abc1234 > {repo}/room/x.diff",
                   f"git show abc1234 > {qc}/.git/x", f"git show abc1234:room/rules.py > {qc}/x.diff",
                   f"git show --no-textconv abc1234:room/rules.py > {qc}/x.diff", f"git show abc1234 >> {qc}/x.diff",
                   f"git show abc1234 > {qc}/x.diff; echo x", f"git -c core.pager=x show abc1234 > {qc}/x.diff",
                   f"git show --textconv abc1234 > {qc}/x.diff", f"git show abc1234 > {config.STATE.as_posix()}/x.diff"]
        guarded = 0
        for command in refused:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(tool=tool, command=command):
                    guarded += self.show_refused(command, tool)
        self.assertGreaterEqual(guarded, 8)                          # not vacuous: the guard is what holds most of these
        for held in (("VAL",), ("REV",), ("OC",), (), ("DESK",), ("STEW",)):          # no other role gains the folder
            self.held = held
            with self.subTest(held=held):
                self.show_refused(f"git show abc1234 > {qc}/x.diff", "Bash")
        self.held = ("ENG",)                                         # ENG is unchanged: all of _scratch, not only qc
        self.assertEqual(self.sev(f"git show abc1234 > {repo}/_scratch/x.diff", "Bash")["disposition"], "allow")

    def test_an_export_never_lands_on_or_under_the_qc_venv(self):
        """qc_a4 f-r F2: _is_qc_ruff trusts <project>/_scratch/qc/.venv/Scripts/ruff.exe by location, so no export may plant it."""
        outside_topology(self)
        repo, sw = self.repo.as_posix(), "--no-textconv --no-ext-diff"
        qc = f"{repo}/_scratch/qc"
        refused = [f"git show abc1234 > {qc}/.venv/Scripts/ruff.exe", f"git show abc1234 > {qc}/.venv/x.diff",
                   f"git show abc1234 > {qc}/.VENV/Scripts/ruff.exe", f"git show {sw} abc1234:room/rules.py > {qc}/.venv/Scripts/ruff.exe"]
        for held in (("QCA",), ("ENG",)):
            self.held = held
            guarded = 0
            for command in refused:
                for tool in ("Bash", "PowerShell"):
                    with self.subTest(held=held, tool=tool, command=command):
                        guarded += self.show_refused(command, tool)
            self.assertGreaterEqual(guarded, len(refused))           # not vacuous: the new clause is what escalates each of them
            for command in (f"git show abc1234 > {qc}/base/x.diff", f"git show abc1234 > {qc}/venv-notes.diff"):      # control: the neighbours still lift
                with self.subTest(held=held, command=command):
                    self.assertEqual(self.sev(command, "Bash")["disposition"], "allow")

    def test_a_link_on_scratch_qc_is_not_lifted_for_qca(self):
        outside_topology(self)
        scratch = self.repo / "_scratch"
        (scratch / "elsewhere").mkdir(parents=True)
        try:
            _winapi.CreateJunction(str(scratch / "elsewhere"), str(scratch / "qc"))
        except OSError:
            self.skipTest("this account cannot make a junction")
        command = f"git show abc1234 > {scratch.as_posix()}/qc/x.diff"
        self.held = ("QCA",)
        self.show_refused(command, "Bash")
        self.held = ("ENG",)
        self.assertEqual(self.sev(command, "Bash")["disposition"], "allow")      # control: the same bytes lift for ENG, so the link is the reason

    def show_refused(self, command, tool):
        """Not an allow; 1 when the call was an allow before the guard and the guard escalated it to @OC, else 0."""
        got = self.sev(command, tool)
        self.assertNotEqual(got["disposition"], "allow", got)
        if self.sev(command, tool, baseline=True)["disposition"] != "allow":
            return 0
        self.assertEqual((got["class"], got["disposition"], got["to"]), ("git read effects", "escalate", "@OC"), got)
        return 1

    def baseline(self, command, tool):
        with mock.patch.object(rules, "_git_read_effect", return_value=None):
            return self.ev(command, tool)

    def refused(self, command, tool):
        got = self.ev(command, tool)
        self.assertNotEqual(got["disposition"], "allow", got)
        if got["class"] == "git read effects":
            self.assertEqual((got["disposition"], got["to"]), ("escalate", "@OC"))

    def test_located_effects_cannot_fall_through_to_default_allow(self):
        for role in ("ENG", "VAL", "DESK", "OC"):
            self.held = (role,)
            for tool in ("Bash", "PowerShell"):
                for verb in ("log", "show"):
                    for fmt in ("%h%x20%s", "%h%x20%<(90,trunc)%s"):
                        read = f"{self.prefix} {verb} --format={fmt} -3"
                        self.assertEqual(self.baseline(read, tool)["disposition"], "allow")
                        for option in ("--output=out.txt", "--output out.txt", "--textconv", "--ext-diff",
                                       "--exec-path=driver", "--exec-path driver",
                                       "--output=C:/outside/output.txt", "--output ../outside.txt"):
                            command = read + " " + option
                            with self.subTest(role=role, tool=tool, command=command):
                                self.assertEqual(self.baseline(command, tool)["disposition"], "allow")
                                self.assertEqual(self.ev(command, tool)["class"], "git read effects")
                                self.refused(command, tool)

                        for global_option in ("-c core.pager=driver", "-ccore.pager=driver",
                                              '-c core.pager="driver args"', "-c core.pager='driver args'",
                                              "--exec-path=driver", "--exec-path driver"):
                            command = "git " + global_option + " " + read[4:]
                            with self.subTest(role=role, tool=tool, command=command):
                                self.refused(command, tool)

    def test_whole_call_chains_and_redirects_do_not_become_reads(self):
        for tool in ("Bash", "PowerShell"):
            for verb in ("log", "show"):
                read = f"{self.prefix} {verb} --format=%h%x20%<(90,trunc)%s"
                commands = [read + tail for tail in (
                    "; echo done", " && echo done", " || echo done", " | cat", "\necho done",
                    " > out.txt", ">out.txt", " 2>>out.txt", " > C:/outside/output.txt")]
                commands += ["echo start; " + read, ">out.txt " + read,
                             read.replace(verb + " ", verb + ">out.txt ", 1)]
                for role in ("ENG", "VAL", "DESK", "OC"):
                    self.held = (role,)
                    for command in commands:
                        with self.subTest(role=role, tool=tool, command=command):
                            self.refused(command, tool)
