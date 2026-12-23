"""oc#53 (owner room:14492; oc room:14561, taking cxc2's D1 room:14534): an approval ask carries the COMPLETE canonical
command, never a summary or an ellipsis, and its subject is only a label. If the exact text cannot fit the ask, the room
saves the whole call to a file under its home and the ask names it (P54-17, owner 1512856); only when that file cannot be
written and read back does it deny before any ask exists (no split route). Secrets still deny first and are never shown.
The cap is not raised.

    python -m unittest room.tests.test_asks
"""
import hashlib
import json
import pathlib
import re
import unittest
from unittest import mock

from room import approve, config, files, mcp, overcap, rules
from room.tests.test_slice3 import ARC, FakeTime, LadderRig

# The fallback deny's guidance, verbatim (P23-13, orch 1156835): a script, released by an OC note after REV inspects it (§2.14); no split route.
OVER_CAP_ROUTE = ("too long to approve: put it in a script under _scratch and ask @OC for a §2.14 release citing this deny; "
                  "OC releases it only by a note after REV inspects the whole script, and you do not run it until OC "
                  "instructs you")


class ExactAsks(LadderRig):
    def setUp(self):
        super().setUp()
        self.home = self.ws.parent / "room_home"
        patcher = mock.patch.object(config, "ROOM_HOME", self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def saved(self, body):
        """The file an ask names -> (path, text); its name is the hash of its bytes."""
        (path,) = re.findall(r"read ALL of (\S+\.txt) before you answer", body)
        data = pathlib.Path(path).read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), pathlib.Path(path).stem)
        self.assertEqual(pathlib.Path(path).parent, self.home / overcap.FOLDER)
        return path, data.decode("utf-8")

    def field(self, text, name):
        """One field of a saved call, put back together."""
        lines = text.split(f"== {name} ==\n", 1)[1].split("\n== ", 1)[0].rstrip("\n").split("\n")
        out = lines[0][2:]
        for line in lines[1:]:
            out += ("\n" if line.startswith("| ") else "") + line[2:]
        return out

    def local_approvals(self, ft, tool):
        path = self.ws / "ask_policy.toml"
        path.write_text(f'[[rule]]\nclass = "rendering fixture"\ntool = ["{tool}"]\n'
                        'disposition = "escalate"\nwhy = "test exact ask rendering"\n', encoding="utf-8")
        return approve.Approvals(self.room, rules.Rules(path), workspace_of=lambda c: str(self.ws),
                                 clock=ft.clock, sleep=ft.sleep, poll_s=1)

    def bash(self, ft, command, tu="b1"):
        a = self.approvals(ft)
        return a.decide("c1", {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": tu,
                               "cwd": str(self.ws)})

    def asks(self):
        return sorted(p for p in (self.root / ARC / "inbox").iterdir() if p.name.startswith("from_c1_to_oc_"))

    def ask_events(self):
        with self.store.lock:
            return [e for e in self.store.events.values() if e.get("kind") == "ask" and e.get("from") == "c1"]

    def test_a_long_command_reaches_oc_whole(self):
        cmd = "curl -X POST http://example.com/" + "x" * 600               # past the old 300-char summary
        out = self.bash(FakeTime(on_sleep=lambda: self.answer("approve")), cmd)
        self.assertEqual(out["decision"], "allow", out)
        body = self.ask_events()[0]["body"]
        self.assertIn(json.dumps(cmd), body)
        self.assertNotIn("…", body)

    def test_the_command_is_exact_spacing_and_newlines_kept(self):
        cmd = 'curl -X POST  "http://example.com/a  b"\nmore'
        self.bash(FakeTime(on_sleep=lambda: self.answer("approve")), cmd)
        body = self.ask_events()[0]["body"]
        self.assertIn(json.dumps(cmd), body)                              # two spaces and the newline, as written
        self.assertEqual(body.count("\n"), 0)                              # still one item line

    def test_a_call_too_long_for_its_ask_is_saved_whole_and_asked(self):
        cmd = "curl -X POST http://user:hunter2xyz@example.com/" + "x" * (2 * overcap.LINE) + "\n== reason ==\nbell\x07"
        a = self.local_approvals(FakeTime(on_sleep=lambda: self.answer("approve")), "Bash")
        out = a.decide("c1", {"tool_name": "Bash", "tool_input": {"command": cmd}, "tool_use_id": "big1", "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "allow", out)
        (ask,) = self.ask_events()
        self.assertLessEqual(len(("- " + ask["body"]).encode("utf-8")), mcp.BODY_CAP)
        _, text = self.saved(ask["body"])
        self.assertEqual(self.field(text, "call.command"),
                         cmd.replace("hunter2xyz", "[redacted]").replace("\x07", "\\x07"))   # whole, masked, nothing invisible
        self.assertEqual(self.field(text, "reason"), "test exact ask rendering")
        self.assertIn("\n| == reason ==\n", text)                          # a line of the call cannot pass for a header
        self.assertNotIn("hunter2xyz", text + ask["body"])

    def test_a_saved_call_ends_with_its_marker_and_the_ask_says_to_read_through_it(self):
        cmd = "curl -X POST http://example.com/" + "x" * mcp.BODY_CAP + "\n== end =="
        self.bash(FakeTime(on_sleep=lambda: self.answer("approve")), cmd)
        body = self.ask_events()[0]["body"]
        _, text = self.saved(body)
        self.assertTrue(text.endswith("\n== end ==\n"), text[-80:])
        self.assertEqual(text.split("\n").count("== end =="), 1)           # the call's own copy is a "| " line
        self.assertIn('through its last line "== end =="', body)

    def test_oc_can_deny_a_saved_call_like_any_ask(self):
        cmd = "curl -X POST http://example.com/" + "x" * mcp.BODY_CAP
        out = self.bash(FakeTime(on_sleep=lambda: self.answer("deny")), cmd)
        self.assertEqual(out["decision"], "deny", out)
        self.assertIn("denied ask", out["reason"])
        self.assertEqual(len(self.ask_events()), 1)

    def test_the_saved_call_is_read_without_an_ask_and_never_written_without_one(self):
        """The folder's real place: any chair and the owner read it, a Codex seat by shell too; no chair writes there unasked."""
        path = (pathlib.Path.home() / "AppData/Local/tsar/rooms/tsar" / overcap.FOLDER / ("0" * 64 + ".txt")).as_posix()
        policy = rules.Rules(config.RULES)

        def verdict(tool, **tool_input):
            return policy.evaluate(tool, tool_input, str(self.ws), str(self.ws), chair="c1")["disposition"]

        self.assertEqual([verdict("Read", file_path=path),
                          verdict("PowerShell", command=f"Get-Content -Raw {path}"),
                          verdict("PowerShell", command=f"Get-Content -LiteralPath '{path}'")], ["allow"] * 3)
        self.assertNotIn("allow", [verdict("Write", file_path=path, content="x"),
                                   verdict("PowerShell", command=f"Set-Content {path} x")])
        files.check_path(path)                                             # the owner's cockpit opens it: no refusal by name

    def test_a_call_that_cannot_be_saved_and_read_back_is_denied_before_any_ask(self):
        cmd = "curl -X POST http://example.com/" + "x" * mcp.BODY_CAP
        with mock.patch.object(overcap.jsonstore, "file_sha256", return_value=None):
            out = self.bash(FakeTime(), cmd)
        self.assertEqual(out["decision"], "deny", out)
        self.assertIn(OVER_CAP_ROUTE, out["reason"])
        self.assertEqual((self.ask_events(), self.asks()), ([], []))      # no ask exists, not even a cut one

    def test_an_over_cap_deny_names_its_approval_and_tells_oversight_once_without_the_call(self):
        """P23-13: no ask exists, so the room tells OC which approval to flag for the owner's overrule; the call text stays out."""
        cmd = "curl -X POST http://example.com/" + "z" * mcp.BODY_CAP
        self.home.write_text("a file where the room's home should be", encoding="utf-8")       # nothing can be saved under it
        a = self.approvals(FakeTime())
        out = a.decide("c1", {"tool_name": "Bash", "tool_input": {"command": cmd}, "tool_use_id": "oc1", "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "deny", out)
        with self.store.lock:
            said = [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "approval_over_cap"]
        (ev,) = said
        (approval,) = ev["refs"]
        self.assertIn(f"(approval {approval})", out["reason"])
        self.assertIn(f"Approval {approval}, call hash {a.overrules.call_sha(approval)[:12]}", ev["body"])
        self.assertNotIn("zzzz", ev["body"])
        self.assertIn(f"The complete call is recorded privately. To put an eligible live deny on the owner's Desk Open list, flag it with note jake_needed=[{approval}].",
                      ev["body"])                                                    # the flag is what lists it; the old "is on the Desk permission card" claim was false until then
        self.assertNotIn("permission card", ev["body"])
        self.assertEqual((self.ask_events(), self.asks()), ([], []))

    def test_a_short_url_password_is_masked_in_the_ask_and_the_log_but_the_private_call_stays_whole(self):
        """P36-3: the ask and the approval row are DISPLAY; a commit sha beside the URL survives the mask, and the call
        the hash binds is the raw one."""
        sha = "0123456789abcdef0123456789abcdef01234567"
        cmd = f"curl -X POST https://user:hunter2xyz@example.invalid/x?rev={sha}"
        out = self.bash(FakeTime(on_sleep=lambda: self.answer("approve")), cmd)
        self.assertEqual(out["decision"], "allow", out)
        body = self.ask_events()[0]["body"]
        self.assertNotIn("hunter2xyz", body)
        self.assertIn("https://user:[redacted]@example.invalid/x?rev=" + sha, body)
        with self.store.lock:
            rows = [e for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "approval"]
        self.assertTrue(rows)
        self.assertNotIn("hunter2xyz", json.dumps(rows))
        with self.store.lock:
            pending = [e["id"] for e in self.store.events.values() if (e.get("meta") or {}).get("event") == "approval_pending"]
        raw = self.room.log.approval_read("SELECT call_json FROM approval_calls WHERE id=?", (pending[-1],))[0][0]
        self.assertIn("hunter2xyz", raw)                                   # private, whole: the overrule hash is of this
        self.assertEqual(approve.exact("Bash", {"command": cmd}), f'Bash "{cmd}"')       # exact() itself is unmasked
        self.assertNotIn("hunter2xyz", approve.summarize("Bash", {"command": cmd}))

    def test_the_subject_is_only_a_label(self):
        cmd = "curl -X POST http://example.com/" + "y" * 400
        self.bash(FakeTime(on_sleep=lambda: self.answer("approve")), cmd)
        subject = self.ask_events()[0]["subject"]
        self.assertNotIn("curl", subject)
        self.assertIn("approval ask", subject)
        self.assertIn("Bash", subject)
        self.assertIn("secrets redacted", subject)                         # P36-3: the body masks a URL password, so the label says so
        self.assertNotIn("the exact call", subject)

    def test_a_secret_is_denied_first_and_never_shown(self):
        out = self.bash(FakeTime(), "cat state/room.token")
        self.assertEqual((out["decision"], out["rung"]), ("deny", "L1"))
        self.assertEqual(self.ask_events(), [])

    def test_a_multi_line_upload_command_is_rendered_exactly_on_one_line(self):
        cmd = 'curl -X POST http://example.com/\npython -c "\nimport json\nprint($defs)\n"'
        out = self.bash(FakeTime(on_sleep=lambda: self.answer("approve")), cmd)
        self.assertEqual(out["decision"], "allow", out)
        body = self.ask_events()[0]["body"]
        self.assertEqual(body.count("\n"), 0)                              # one item line, the reason included
        self.assertIn(json.dumps(cmd), body)

    def test_shipped_policy_allows_get_echo_and_unmatched_python_without_an_ask(self):
        for cmd in ('curl http://example.com/', 'echo safe', 'python -c "\nimport json\nprint(1)\n"'):
            with self.subTest(cmd=cmd):
                out = self.bash(FakeTime(), cmd)
                self.assertEqual((out["decision"], out["rung"]), ("allow", "L1"), out)
                self.assertEqual((self.ask_events(), self.asks()), ([], []))

    def test_an_unlocatable_shell_variable_asks_even_for_unmatched_python(self):
        """P37-18 r2 (ea0bd0d3): the resolver strips quotes and reads `$defs` as an unknown variable, so the call is no longer
        allowed by default; it escalates to OC (here unanswered, so denied at L4). The row above has no `$` for that reason."""
        out = self.bash(FakeTime(), 'python -c "\nimport json\nprint($defs)\n"')
        self.assertEqual((out["decision"], out["rung"], out["class"]), ("deny", "L4", "unjudged"), out)
        self.assertEqual(len(self.ask_events()), 1)

    def test_an_agent_ask_names_what_is_spawned_not_the_prompt(self):
        """oc#53b (oc room:17644): an Agent ask rendered as `allow Agent ""`, so OC approved spend blind."""
        ti = {"description": "Fable review oc#53", "subagent_type": "general-purpose", "model": "fable",
              "isolation": "worktree", "run_in_background": True, "name": "reviewer",     # cxqc#1: what changes what runs
              "prompt": "SECRET-PROMPT " + "p" * 3000}
        control = self.approvals(FakeTime()).decide("c1", {"tool_name": "Agent", "tool_input": ti,
                                                         "tool_use_id": "ag0", "cwd": str(self.ws)})
        self.assertEqual((control["decision"], control["rung"]), ("allow", "L1"), control)
        self.assertEqual((self.ask_events(), self.asks()), ([], []))
        a = self.local_approvals(FakeTime(on_sleep=lambda: self.answer("approve")), "Agent")
        out = a.decide("c1", {"tool_name": "Agent", "tool_input": ti, "tool_use_id": "ag1", "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "allow", out)
        body = self.ask_events()[0]["body"]
        for part in ('description="Fable review oc#53"', 'subagent_type="general-purpose"', 'model="fable"',
                     'isolation="worktree"', 'run_in_background=true', 'name="reviewer"'):
            self.assertIn(part, body)
        self.assertNotIn("SECRET-PROMPT", body)
        self.assertEqual(approve.exact("Agent", {"description": "d"}), 'Agent description="d"')

    def test_exact_is_the_canonical_form(self):
        self.assertEqual(approve.exact("Bash", {"command": "a  b\nc"}), 'Bash "a  b\\nc"')
        self.assertEqual(approve.exact("Write", {"file_path": "C:/x y/z.md"}), 'Write "C:/x y/z.md"')

    def test_mutation_asks_show_the_change(self):
        for tool, change, shown in (
                ("Edit", {"old_string": "before", "new_string": "after"}, ("before", "after")),
                ("Write", {"content": "new § contents"}, ("new § contents",)),
                ("MultiEdit", {"edits": [{"old_string": "before", "new_string": "after"}]}, ("before", "after")),
                ("NotebookEdit", {"new_source": "new § source"}, ("new § source",))):
            with self.subTest(tool=tool):
                self.tearDown(); self.setUp()
                ti = {"notebook_path" if tool == "NotebookEdit" else "file_path": self.outside, **change}
                a = self.approvals(FakeTime(on_sleep=lambda: self.answer("approve")))
                out = a.decide("c1", {"tool_name": tool, "tool_input": ti, "tool_use_id": tool,
                                       "cwd": str(self.ws)})
                self.assertEqual(out["decision"], "allow", out)
                body = self.ask_events()[0]["body"]
                self.assertIn(json.dumps(self.outside), body)
                for value in shown:
                    self.assertIn(json.dumps(value, ensure_ascii=False), body)

    def test_the_ask_names_sandbox_bypass_without_changing_the_command(self):
        a = self.approvals(FakeTime(on_sleep=lambda: self.answer("approve")))
        tool_input = {"command": "curl -X POST http://example.com/", "dangerouslyDisableSandbox": True}
        out = a.decide("c1", {"tool_name": "Bash", "tool_input": tool_input, "tool_use_id": "sb1",
                               "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "allow", out)
        self.assertIn('Bash "curl -X POST http://example.com/" dangerouslyDisableSandbox=true',
                      self.ask_events()[0]["body"])

    def test_the_ask_without_sandbox_bypass_is_unchanged(self):
        a = self.approvals(FakeTime(on_sleep=lambda: self.answer("approve")))
        tool_input = {"command": "curl -X POST http://example.com/", "dangerouslyDisableSandbox": False}
        out = a.decide("c1", {"tool_name": "Bash", "tool_input": tool_input, "tool_use_id": "sb2",
                               "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "allow", out)
        body = self.ask_events()[0]["body"]
        self.assertIn('Bash "curl -X POST http://example.com/"?', body)
        self.assertNotIn("dangerouslyDisableSandbox", body)

    def test_a_skill_ask_names_the_skill_and_its_args(self):
        """oc#64 (room:23060, the live sample: changelog-note): a Skill ask rendered as `allow Skill ""`."""
        ti = {"skill": "changelog-note", "args": "oc#64 a note"}
        control = self.approvals(FakeTime()).decide("c1", {"tool_name": "Skill", "tool_input": ti,
                                                         "tool_use_id": "sk0", "cwd": str(self.ws)})
        self.assertEqual((control["decision"], control["rung"]), ("allow", "L1"), control)
        self.assertEqual((self.ask_events(), self.asks()), ([], []))
        a = self.local_approvals(FakeTime(on_sleep=lambda: self.answer("approve")), "Skill")
        out = a.decide("c1", {"tool_name": "Skill", "tool_input": ti, "tool_use_id": "sk1", "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "allow", out)
        body = self.ask_events()[0]["body"]
        self.assertIn(approve.exact("Skill", ti), body)
        self.assertNotIn('allow Skill ""', body)
        self.assertEqual(body.count("\n"), 0)                              # one item line

    def test_a_tool_with_no_known_field_shows_its_whole_input(self):
        """oc#64: the class, not only Skill. A `query`, another server's MCP tool, an empty input: sorted-key JSON,
        quoted by rules.quote, so it is exact and injective. The known fields and Agent keep their own forms."""
        self.assertEqual(approve.exact("Skill", {"skill": "s", "args": "a"}),
                         'Skill "{\\"args\\": \\"a\\", \\"skill\\": \\"s\\"}"')
        self.assertEqual(approve.exact("WebSearch", {"query": "q"}), 'WebSearch "{\\"query\\": \\"q\\"}"')
        self.assertEqual(approve.exact("mcp__x__y", {"b": 1, "a": [2]}), 'mcp__x__y "{\\"a\\": [2], \\"b\\": 1}"')
        self.assertEqual(approve.exact("Skill", {}), 'Skill "{}"')
        self.assertNotEqual(approve.exact("Skill", {"skill": "a"}), approve.exact("Skill", {"skill": "b"}))
        self.assertEqual(approve.summarize("Skill", {"skill": "s"}), 'Skill {"skill": "s"}')
        self.assertEqual(approve.exact("Bash", {"command": "ls", "description": "d"}), 'Bash "ls"')

    def test_a_skill_input_too_long_to_show_whole_is_asked_with_its_file(self):
        ti = {"skill": "changelog-note", "args": "x" * mcp.BODY_CAP}
        control = self.approvals(FakeTime()).decide("c1", {"tool_name": "Skill", "tool_input": ti,
                                                         "tool_use_id": "sk-long0", "cwd": str(self.ws)})
        self.assertEqual((control["decision"], control["rung"]), ("allow", "L1"), control)
        self.assertEqual((self.ask_events(), self.asks()), ([], []))
        a = self.local_approvals(FakeTime(on_sleep=lambda: self.answer("approve")), "Skill")
        out = a.decide("c1", {"tool_name": "Skill", "tool_input": ti, "tool_use_id": "sk2", "cwd": str(self.ws)})
        self.assertEqual(out["decision"], "allow", out)
        (ask,) = self.ask_events()
        self.assertEqual(self.field(self.saved(ask["body"])[1], "call.args"), ti["args"])


if __name__ == "__main__":
    unittest.main()
