"""orch#18/P21-41: a Claude chair copying its OWN tool-results spill into its OWN _scratch is not a config-surface ask; since
orch#91 any role may. Its session transcript is not a source (rules f-r F1). Only the verified source operand leaves the
config verdict; every other form, session or destination keeps asking (an OC's is a deny).

    python -m unittest room.tests.test_spill_copy
"""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, rules, transcript

ROLES = {"eng": ("ENG",), "qc": ("QCA",), "rev": ("REV",), "oc": ("OC",), "val": ("VAL",), "desk": ("DESK",)}
SESSION, OTHER = "58e95a3d-349d-4b6a-ad10-4b2d94874ced", "11111111-2222-3333-4444-555555555555"
SPILL = "mcp-room-phase-1792170048038.txt"
SHORT_SLUG = "C--w"


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "work"
        (self.repo / "_scratch").mkdir(parents=True)
        self.projects = self.tmp / "home" / ".claude" / "projects"
        # P23-274 G2: the slug repeats this fixture's long temp dir, so projects/<slug>/<session>/tool-results passed Windows' directory
        # limit (2T+78 chars). This fixture's own workspace gets a short slug; every other path keeps the real mapping.
        real, workspace = transcript.slug, os.path.normpath(str(self.repo))
        patch = mock.patch.object(transcript, "slug", lambda cwd: SHORT_SLUG if cwd == workspace else real(cwd))
        patch.start()
        self.addCleanup(patch.stop)
        self.slug = transcript.slug(workspace)
        self.results = self.projects / self.slug / SESSION / "tool-results"
        self.results.mkdir(parents=True)
        (self.results / SPILL).write_text("{}\n", encoding="utf-8")
        p = self.tmp / "rules.toml"
        p.write_text('profile = "present"\nhold_s = 120\n', encoding="utf-8")
        self.r = rules.Rules(p, roles_of=lambda c: ROLES.get(c, ()))
        for patch in (mock.patch.object(config, "REPO", self.repo), mock.patch.object(config, "PROJECT_DIR", self.repo),
                      mock.patch.object(config, "PROJECTS_DIR", self.projects)):
            patch.start()
            self.addCleanup(patch.stop)
        self.ctx = {"session_id": SESSION, "occupant_session": SESSION, "vendor": "claude"}

    def run_cmd(self, command, tool="PowerShell", chair="eng", ctx=None, cwd=None):
        return self.r.evaluate(tool, {"command": command}, str(cwd or self.repo), str(self.repo), chair=chair,
                               context=self.ctx if ctx is None else ctx)

    def spill(self, session=SESSION, slug=None, name=SPILL):
        return (self.projects / (slug or self.slug) / session / "tool-results" / name).as_posix()

    def assertAllowed(self, v):
        self.assertEqual(v["disposition"], "allow", v)

    def assertAsks(self, v):
        self.assertEqual(v["disposition"], "escalate", v)
        self.assertEqual(v["class"], "config surface", v)

    def assertOcDenied(self, v):
        self.assertEqual(v["disposition"], "deny", v)
        self.assertEqual(v["class"], "config surface", v)


class SpillCopy(Base):
    def copy(self, src=None, dst="_scratch/phase_show.json", verb="Copy-Item", **kw):
        return self.run_cmd(f"{verb} {src or self.spill()} {dst}", **kw)

    def assertNotLifted(self, src, ctx=None, dst="_scratch/phase_show.json", tool="PowerShell"):
        """The helper refuses the source (it returns None). That is not the same as the call asking: where the source
        resolves outside any config surface (a link out of the folder) the call is judged where it lands and
        default-allowed as any outside read, so a link case proves the refusal by the helper's None."""
        cmd = f"{'Copy-Item' if tool == 'PowerShell' else 'cp'} {src} {dst}"
        self.assertIsNone(rules._spill_copy(tool, cmd, str(self.repo), str(self.repo), ctx or self.ctx))

    # ---- the positive: engi's actual form, room:448475 ---------------------------------------------------------------
    def test_engis_copy_form_passes_in_powershell_and_bash(self):
        self.assertAllowed(self.copy())
        self.assertAllowed(self.copy(verb="cp", tool="Bash"))
        self.assertAllowed(self.copy(dst=(self.repo / "_scratch" / "abs.json").as_posix()))
        (self.repo / "_scratch" / "phase_show.json").write_text("old\n", encoding="utf-8")
        self.assertAllowed(self.copy())                                          # an existing file is overwritten

    # ---- the backslash spelling Claude Code's spill notice prints (PowerShell only) ----------------------------------------
    @staticmethod
    def bs(path):
        return str(path).replace("/", "\\")

    def test_the_backslash_spelling_passes_in_powershell_only(self):
        spill = self.bs(self.spill())
        self.assertAllowed(self.copy(src=spill, dst="_scratch\\phase_show.json"))
        self.assertAllowed(self.copy(src=spill, dst=self.bs(self.repo / "_scratch" / "abs.json")))
        self.assertAllowed(self.copy(src=self.spill(), dst="_scratch\\mixed.json"))               # mixed spellings
        self.assertAllowed(self.copy(src=self.results.as_posix() + "\\" + SPILL, dst="_scratch/phase_show.json"))
        self.assertAsks(self.copy(src=spill, dst="_scratch\\phase_show.json", verb="cp", tool="Bash"))     # an escape in Bash

    def test_backslash_reds_ask(self):
        (self.results / "sub").mkdir()
        (self.results / "sub" / SPILL).write_text("{}\n", encoding="utf-8")
        results = self.bs(self.results)
        for name, src, dst in (("source traversal", f"{results}\\sub\\..\\{SPILL}", "_scratch\\x.json"),
                               ("nested", f"{results}\\sub\\{SPILL}", "_scratch\\x.json"),
                               ("alternate stream", f"{results}\\{SPILL}:hidden", "_scratch\\x.json"),
                               ("destination traversal", f"{results}\\{SPILL}", "_scratch\\..\\x.json"),
                               ("outside the tree", f"{results}\\{SPILL}", "..\\x.json"),
                               ("scratch root", f"{results}\\{SPILL}", "_scratch"),
                               ("config leaf", f"{results}\\{SPILL}", "_scratch\\CLAUDE.md"),
                               ("drive relative destination", f"{results}\\{SPILL}", "C:x.json")):
            with self.subTest(name):
                self.assertAsks(self.copy(src=src, dst=dst))
        self.assertAsks(self.copy(src=self.bs(self.spill(session=OTHER))))                       # another session
        for name, src, dst in (("UNC source", "\\\\host\\share\\x.txt", "_scratch\\x.json"),
                               ("device source", "\\\\?\\" + self.bs(self.results) + "\\" + SPILL, "_scratch\\x.json"),
                               ("UNC destination", f"{results}\\{SPILL}", "\\\\host\\share\\x.json"),
                               ("device destination", f"{results}\\{SPILL}", "\\\\?\\" + self.bs(self.repo / "_scratch" / "x.json")),
                               ("slash UNC destination", f"{results}\\{SPILL}", "//host/share/x.json")):
            with self.subTest(name):
                self.assertNotLifted(src, dst=dst)

    def test_backslash_with_other_dangerous_syntax_stays_refused(self):
        spill = self.bs(self.spill())
        for name, src, dst in (("quote", f"'{spill}'", "_scratch\\x.json"), ("comma", f"{spill},{spill}", "_scratch\\x.json"),
                               ("brace", f"{spill}{{a}}", "_scratch\\x.json"), ("switch", f"-Force", spill),
                               ("splat", "@args", "_scratch\\x.json"), ("tilde", "~\\x", "_scratch\\x.json")):
            with self.subTest(name):
                self.assertNotLifted(src, dst=dst)

    # ---- who ---------------------------------------------------------------------------------------------------------
    def test_every_role_on_its_current_claude_session_passes(self):
        for chair in ROLES:                                                      # orch#91: not only ENG
            with self.subTest(chair):
                self.assertAllowed(self.copy(chair=chair))
                self.assertAllowed(self.copy(chair=chair, verb="cp", tool="Bash"))

    def test_only_a_claude_chair_on_its_current_session(self):
        bad = (("no context", {}), ("codex", dict(self.ctx, vendor="codex")),
               ("stale payload", dict(self.ctx, session_id=OTHER)),
               ("no occupant", {"session_id": SESSION, "vendor": "claude"}))
        for chair in ROLES:
            for name, ctx in bad:
                with self.subTest(chair=chair, case=name):
                    v = self.copy(chair=chair, ctx=ctx)
                    if chair == "oc":
                        self.assertOcDenied(v)                                   # ordinary judgment, unchanged
                    else:
                        self.assertAsks(v)

    def test_another_session_even_on_the_same_slug_asks(self):
        (self.projects / self.slug / OTHER / "tool-results").mkdir(parents=True)
        (self.projects / self.slug / OTHER / "tool-results" / SPILL).write_text("{}\n", encoding="utf-8")
        self.assertAsks(self.copy(src=self.spill(session=OTHER)))
        self.assertAsks(self.copy(ctx=dict(self.ctx, occupant_session=OTHER, session_id=OTHER)))   # mine is no longer current
        self.assertOcDenied(self.copy(src=self.spill(session=OTHER), chair="oc"))

    def test_another_slug_asks(self):
        other = self.projects / "C--projects-sample-tsar-room-chairs-other-work" / SESSION / "tool-results"
        other.mkdir(parents=True)
        (other / SPILL).write_text("{}\n", encoding="utf-8")
        self.assertAsks(self.copy(src=(other / SPILL).as_posix()))

    # ---- the source --------------------------------------------------------------------------------------------------
    def test_a_source_that_is_not_one_regular_tool_results_file_asks(self):
        (self.results / "sub").mkdir()
        (self.results / "sub" / SPILL).write_text("{}\n", encoding="utf-8")
        (self.projects / self.slug / SESSION / "other.txt").write_text("x\n", encoding="utf-8")
        for name, src in (("missing", self.spill(name="gone.txt")),
                          ("directory", self.results.as_posix()),
                          ("nested", (self.results / "sub" / SPILL).as_posix()),
                          ("not tool-results", (self.projects / self.slug / SESSION / "other.txt").as_posix()),
                          ("traversal", self.results.as_posix() + "/sub/../" + SPILL),
                          ("alternate stream", self.spill() + ":hidden")):
            with self.subTest(name):
                self.assertAsks(self.copy(src=src))
        for name, src in (("wildcard", self.spill(name="*.txt")), ("question", self.spill(name="mcp-room-phase-?.txt"))):
            with self.subTest(name):                                   # the resolver denies a wildcard outright
                self.assertEqual(self.copy(src=src)["disposition"], "deny")
                self.assertNotLifted(src)

    def test_a_linked_source_or_folder_is_not_lifted(self):
        from room.tests.test_routine import junction
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / SPILL).write_text("{}\n", encoding="utf-8")
        if not junction(outside, self.results / "esc"):
            self.skipTest("no junction or symlink here")
        self.assertNotLifted((self.results / "esc" / SPILL).as_posix())
        linked = self.projects / self.slug / OTHER
        if not junction(self.projects / self.slug / SESSION, linked):
            self.skipTest("no junction or symlink here")
        self.assertNotLifted(self.spill(session=OTHER), dict(self.ctx, occupant_session=OTHER, session_id=OTHER))

    # ---- the session transcript is not a source (rules f-r F1 on orch#91) ---------------------------------------------
    def test_the_own_transcript_gets_ordinary_judgment(self):
        path = self.projects / self.slug / f"{SESSION}.jsonl"
        path.write_text("{}\n", encoding="utf-8")
        src = path.as_posix()
        for chair in ROLES:
            with self.subTest(chair):
                self.assertNotLifted(src)
                v = self.copy(src=src, chair=chair)
                if chair == "oc":
                    self.assertOcDenied(v)
                else:
                    self.assertAsks(v)

    # ---- the destination ---------------------------------------------------------------------------------------------
    def test_a_destination_that_is_not_one_scratch_file_asks(self):
        (self.repo / "_scratch" / "dir").mkdir()
        for name, dst in (("directory", "_scratch/dir"), ("scratch root", "_scratch"),
                          ("traversal", "_scratch/../x.json"), ("outside", "../x.json"),
                          ("wildcard", "_scratch/*.json"), ("alternate stream", "_scratch/x.json:s"),
                          ("elsewhere in the tree", "x.json"),
                          ("a config leaf", "_scratch/CLAUDE.md"),
                          ("a sibling tree", (self.tmp / "other" / "_scratch" / "x.json").as_posix())):
            with self.subTest(name):
                self.assertAsks(self.copy(dst=dst))

    def test_a_linked_scratch_asks(self):
        from room.tests.test_routine import junction
        outside = self.tmp / "outside"
        outside.mkdir()
        if not junction(outside, self.repo / "_scratch" / "esc"):
            self.skipTest("no junction or symlink here")
        self.assertAsks(self.copy(dst="_scratch/esc/x.json"))

    def test_a_relative_destination_is_taken_from_the_cwd(self):
        (self.repo / "room").mkdir()
        self.assertAsks(self.copy(dst="_scratch/x.json", cwd=self.repo / "room"))     # that is room/_scratch/x.json

    # ---- the whole command -------------------------------------------------------------------------------------------
    def test_chained_flagged_or_other_forms_ask(self):
        s, d = self.spill(), "_scratch/phase_show.json"
        for name, cmd, tool in (("chain", f"Copy-Item {s} {d}; Get-Date", "PowerShell"),
                                ("and", f"cp {s} {d} && echo x", "Bash"),
                                ("pipe", f"cp {s} {d} | cat", "Bash"),
                                ("redirect", f"cp {s} {d} > x", "Bash"),
                                ("flag", f"Copy-Item -Force {s} {d}", "PowerShell"),
                                ("flag last", f"cp {s} {d} -r", "Bash"),
                                ("recurse", f"cp -r {s} {d}", "Bash"),
                                ("extra source", f"cp {s} {s} {d}", "Bash"),
                                ("move", f"Move-Item {s} {d}", "PowerShell"),
                                ("alias", f"copy {s} {d}", "PowerShell"),
                                ("wrong shell verb", f"cp {s} {d}", "PowerShell"),
                                ("wrong shell verb 2", f"Copy-Item {s} {d}", "Bash"),
                                ("variable", f"Copy-Item {s} $env:TEMP/x.json", "PowerShell"),
                                ("substitution", f"cp {s} $(echo {d})", "Bash"),
                                ("quoted", f"Copy-Item '{s}' {d}", "PowerShell"),
                                ("backslash in bash", f"cp {s.replace('/', chr(92))} {d}", "Bash"),
                                ("subshell", f"(Copy-Item {s} {d})", "PowerShell")):
            with self.subTest(name):
                self.assertAsks(self.run_cmd(cmd, tool=tool))

    def test_only_the_source_leaves_the_config_verdict(self):
        """A second config operand in the same call is still judged: the lift is not a blanket ~/.claude exemption."""
        cfg = (self.tmp / "home" / ".claude" / "settings.json").as_posix()
        self.assertAsks(self.copy(dst=cfg))
        self.assertAsks(self.copy(src=cfg))


STUCK = "your shell cwd is its tool-results folder"


class StuckCwd(Base):
    """orch#84: a shell left in the caller's OWN tool-results folder. Only resolve's synthetic cwd entry leaves the config
    verdict, so a command whose paths are all absolute is judged where they point (the cd out passes); a relative word still
    resolves into the folder and asks, and only then does the reason name the way out."""

    def at(self, command, tool="Bash", cwd=None, **kw):
        return self.run_cmd(command, tool=tool, cwd=cwd or self.results, **kw)

    def test_the_cd_out_passes_in_both_shells(self):
        for tool in ("Bash", "PowerShell"):
            with self.subTest(tool):
                self.assertAllowed(self.at(f"cd {self.repo.as_posix()}", tool=tool))

    def test_a_relative_word_still_asks_and_names_the_way_out(self):
        for command in (f"git -C {self.repo.as_posix()} log --oneline -1", "cat notes.txt"):     # 544995: `log` is relative
            with self.subTest(command):
                v = self.at(command)
                self.assertAsks(v)
                self.assertIn(STUCK, v["why"])

    def test_writes_interpreters_and_git_from_the_folder_stay_non_allow(self):
        for command, tool in (("echo x > out.txt", "Bash"), ("tee out.txt", "Bash"), ("cp a.txt b.txt", "Bash"),
                              ("touch out.txt", "Bash"), ("python -I - <<EOF\nopen('x','w')\nEOF", "Bash"),
                              ("git config core.x y", "Bash"), ("git checkout -- f.txt", "Bash"),
                              ("Set-Content out.txt x", "PowerShell")):
            with self.subTest(command):
                self.assertNotEqual(self.at(command, tool=tool)["disposition"], "allow")

    def test_an_absolute_config_path_still_asks_from_the_folder(self):
        cfg = (self.tmp / "home" / ".claude" / "settings.json").as_posix()
        self.assertAsks(self.at(f"cat {cfg}"))

    def test_any_other_folder_or_caller_keeps_the_cwd_hit(self):
        other_session = self.projects / self.slug / OTHER / "tool-results"
        other_slug = self.projects / "C--projects-sample-tsar-room-chairs-other-work" / SESSION / "tool-results"
        for folder in (other_session, other_slug):
            folder.mkdir(parents=True)
        cd = f"cd {self.repo.as_posix()}"
        for name, cwd, kw in (("another session's folder", other_session, {}),
                              ("another slug's folder", other_slug, {}),
                              ("the session folder above", self.results.parent, {}),
                              ("the slug folder", self.projects / self.slug, {}),
                              ("a Codex chair", self.results, dict(ctx=dict(self.ctx, vendor="codex"))),
                              ("a stale payload", self.results, dict(ctx=dict(self.ctx, session_id=OTHER))),
                              ("no session proof", self.results, dict(ctx={}))):
            with self.subTest(name):
                v = self.at(cd, cwd=cwd, **kw)
                self.assertAsks(v)
                self.assertNotIn(STUCK, v["why"])
        for name, cwd, kw in (("another session's folder", other_session, {}),
                              ("the transcript's folder", self.projects / self.slug, {}),
                              ("a stale payload", self.results, dict(ctx=dict(self.ctx, session_id=OTHER)))):
            with self.subTest(f"oc, {name}"):
                v = self.at(cd, cwd=cwd, chair="oc", **kw)
                self.assertOcDenied(v)                                           # ordinary judgment: an OC's is a deny
                self.assertNotIn(STUCK, v["why"])

    def test_every_role_in_its_own_folder_gets_the_cd_out(self):
        for chair in ROLES:                                                      # orch#91: not only ENG
            with self.subTest(chair):
                self.assertAllowed(self.at(f"cd {self.repo.as_posix()}", chair=chair))

    def test_a_linked_cwd_is_not_the_folder(self):
        from room.tests.test_routine import junction
        alias = self.tmp / "alias"
        if not junction(self.results, alias):
            self.skipTest("no junction or symlink here")
        v = self.at(f"cd {self.repo.as_posix()}", cwd=alias)
        self.assertAsks(v)
        self.assertNotIn(STUCK, v["why"])

    def test_the_hint_needs_the_cwd_itself(self):
        v = self.run_cmd(f"cat {self.spill()}", tool="Bash")              # the cwd is the repo: a spill path alone is no diagnosis
        self.assertAsks(v)
        self.assertNotIn(STUCK, v["why"])


if __name__ == "__main__":
    unittest.main()
