"""Permission-call overrules on temporary room databases; no real call is executed."""
import concurrent.futures
import copy
import hashlib
import json
import threading
import urllib.error
import urllib.request
from unittest import mock

from room import approval_overrule, bridge, codex, config, db, mcp, resolve, roomconfig, rules
from room.approve import Approvals
from room.server import make_server
from room.store import Store
from room.tests.test_slice3 import ARC, FakeTime, LadderRig


class OverruleRig(LadderRig):
    def setUp(self):
        super().setUp()
        self.identities = {"c1": {"occupant_session": "session-c1", "vendor": "claude", "generation": 1},
                           "c2": {"occupant_session": "session-c2", "vendor": "claude", "generation": 1}}
        for chair, proof in self.identities.items():
            proof["launch_sha256"] = hashlib.sha256(f"synthetic launch {chair}".encode()).hexdigest()
        self.ft = FakeTime()
        self.a = self.make_approvals()
        self.payload = {"tool_name": "AskUserQuestion", "tool_input": {"questions": ["permission control"]},
                        "tool_use_id": "first", "session_id": "session-c1", "cwd": str(self.ws),
                        "permission_mode": "dontAsk"}

    def make_approvals(self):
        return Approvals(self.room, rules.Rules(), workspace_of=lambda c: str(self.ws),
                         session_of=lambda c: self.identities.get(c),
                         clock=self.ft.clock, sleep=self.ft.sleep, poll_s=1)

    def decide(self, payload=None, chair="c1", generation=1, **kw):
        return self.a.decide(chair, copy.deepcopy(payload or self.payload), generation=generation, **kw)

    def target(self, pending=False):
        name = "approval_pending" if pending else "approval"
        events = [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == name]
        self.assertTrue(events, f"no {name} record")
        return events[-1]["id"]

    def issue(self, target=None, **extra):
        target = target or self.target()
        preview = self.a.overrules.preview(target)
        return self.a.overrules.issue({"approval": target, "call_sha256": preview["call_sha256"], **extra},
                                     principal="jake")

    def retry(self, **changes):
        return self.decide({**self.payload, "tool_use_id": "retry", **changes})

    def events(self, name):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == name]

    def consumed_rows(self):
        """P36-38: the two rows a consumed overrule writes, the allow `approval` and the `approval_overrule_consumed` notice."""
        allow = [e for e in self.log.since(0) if (e.get("meta") or {}).get("rung") == "Jake overrule"]
        return allow + self.events("approval_overrule_consumed")

    def flag(self, *targets, who="oc"):
        """The OC flags denied calls as needing the owner, through the real note tool."""
        return self.note({"ruling": "needs the owner", "refs": ["room:1"], "jake_needed": list(targets)}, who)

    def deny(self, n):
        """One more denied call; identical n gives an identical call."""
        self.decide({**self.payload, "tool_input": {"questions": [f"call {n}"]}, "tool_use_id": f"t{n}"})
        return self.target()

    def lists(self):
        return self.a.overrules.rows(ARC)

    def counts(self):
        read = self.room.log.approval_read
        return (read("SELECT COUNT(*) FROM approval_calls")[0][0], read("SELECT COUNT(*) FROM approval_overrules")[0][0])

    def note(self, args, who="oc"):
        """The note tool as `who`, with `oc` the only OC holder in the arc (only for this call)."""
        cfg = roomconfig.parse(f'[chairs.oc]\nvendor = "claude"\nroles = ["OC"]\narc = "{ARC}"\n')
        with mock.patch.object(roomconfig, "current", return_value=cfg):
            return self.room.call(who, "note", args)


class PatchMutations(OverruleRig):
    """Complete synthetic patch approvals through the real adapter, ladder and rules; no file mutation runs."""

    def setUp(self):
        super().setUp()
        (self.ws / ".git").mkdir()
        self.held, self.perms = ("ENG",), ()
        self.a.rules = rules.Rules(config.RULES, roles_of=lambda _: self.held,
                                   permissions_of=lambda _: self.perms, bound_of=lambda _: [])
        for patch in (mock.patch.object(config, "PROJECT_DIR", self.ws),
                      mock.patch.object(resolve, "PROJECTS_ROOT", str(self.ws))):
            patch.start()
            self.addCleanup(patch.stop)

    def patch(self, path, kind, extra=()):
        def judge(chair, tool, tool_input, cwd, item, **kw):
            return self.decide(codex.judge_payload(tool, tool_input, cwd, item, "session-c1"), **kw)

        c = codex.CodexChair("c1", self.ws, "http://unused.invalid", "fixture", judge, validate=False, env={})
        c.thread_id, c.turn_id = "session-c1", "turn-1"
        params = {"threadId": c.thread_id, "turnId": c.turn_id, "itemId": "patch-1", "grantRoot": None}
        c._patch_snapshot(params, "patch-1", [*extra, {"path": str(path), "kind": kind, "diff": "-a\n+b\n"}])
        return c._approve("patch", params)

    def test_patch_delete_is_denied_for_every_role_with_or_without_the_delete_tick(self):
        target = self.ws / "ordinary.txt"
        for role in ("ENG", "OC", "DESK"):
            for perms in ((), ("delete",)):
                with self.subTest(role=role, permissions=perms):
                    self.held, self.perms = (role,), perms
                    out = self.patch(target, {"type": "delete"})
                    self.assertEqual(out[0], "decline")
                    self.assertIn("trash", out[3])

    def test_mixed_patch_cannot_hide_delete_behind_same_path_write(self):
        target = str(self.ws / "ordinary.txt")
        added = {"path": target, "kind": {"type": "add"}, "diff": "added\n"}
        out = self.patch(target, {"type": "delete"}, extra=[added])
        self.assertEqual(out[0], "decline")
        self.assertIn("trash", out[3])

    def test_move_requires_delete_source_and_write_destination(self):
        self.held, self.perms = ("OC",), ("delete",)
        safe, moved = self.ws / "ordinary.txt", str(self.ws / "moved.txt")
        self.assertEqual(self.patch(safe, {"type": "update", "move_path": moved})[0], "accept")
        self.assertEqual(self.patch(self.ws, {"type": "update", "move_path": moved})[0], "decline")
        config_destination = str(self.ws / ".claude" / "settings.json")
        self.assertEqual(self.patch(safe, {"type": "update", "move_path": config_destination})[0], "decline")


class Admission(OverruleRig):
    def test_deny_retry_is_one_admission_and_ran_is_separate(self):
        self.assertEqual(self.decide()["decision"], "deny")
        receipt = self.issue()
        self.assertEqual((receipt["state"], receipt["mode"]), ("issued", "retry"))
        accepted = self.retry()
        self.assertEqual((accepted["decision"], accepted["rung"]), ("allow", "Jake overrule"))
        self.assertEqual(len(self.events("approval_overrule_consumed")), 1)
        self.assertEqual(self.events("ran"), [])
        self.assertEqual(self.retry(tool_use_id="third")["decision"], "deny")
        self.a.saw_post("c1", "retry")
        self.assertEqual(len(self.events("ran")), 1)
        self.assertEqual(self.a.report()["allowed_ran"], 1)

    def test_duplicate_click_before_and_after_use_never_refills(self):
        self.decide()
        target = self.target()
        first = self.issue(target)
        self.assertEqual(self.issue(target)["id"], first["id"])
        self.assertEqual(self.retry()["decision"], "allow")
        duplicate = self.issue(target)
        self.assertEqual((duplicate["id"], duplicate["state"]), (first["id"], "consumed"))
        self.assertEqual(self.retry(tool_use_id="third")["decision"], "deny")
        self.assertEqual(len(self.events("approval_overrule")), 1)

    def test_concurrent_identical_retries_have_one_winner(self):
        self.decide()
        self.issue()
        barrier = threading.Barrier(2)

        def run(n):
            barrier.wait(timeout=3)
            return self.retry(tool_use_id=f"race-{n}")["decision"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, range(2)))
        self.assertCountEqual(results, ["allow", "deny"])
        self.assertEqual(len(self.events("approval_overrule_consumed")), 1)

    def test_changed_input_cwd_mode_or_tool_does_not_spend_permission(self):
        self.decide()
        self.issue()
        changes = [{"tool_input": {"questions": ["different"]}}, {"cwd": str(self.ws.parent)},
                   {"permission_mode": "default"}, {"tool_name": "EnterPlanMode"}]
        for changed in changes:
            with self.subTest(changed=changed):
                self.assertNotEqual(self.retry(**changed)["rung"], "Jake overrule")
        self.assertEqual(self.retry()["decision"], "allow")

    def test_another_chair_never_takes_the_grant(self):
        self.decide()
        self.issue()
        other = dict(self.payload, session_id="session-c2", tool_use_id="other")
        self.assertEqual(self.decide(other, chair="c2")["decision"], "deny")
        self.assertEqual(self.retry()["decision"], "allow")

    def test_successor_session_and_generation_expire_old_grant(self):
        self.decide()
        target = self.target()
        self.issue(target)
        self.identities["c1"] = {"occupant_session": "successor", "vendor": "claude", "generation": 2}
        out = self.decide(dict(self.payload, session_id="successor"), generation=2)
        self.assertEqual(out["decision"], "deny")
        self.assertEqual(self.a.overrules.preview(target)["state"], "expired")
        self.assertEqual(len(self.events("approval_overrule_expired")), 1)

    def test_workspace_change_does_not_reuse_grant(self):
        self.decide()
        self.issue()
        self.a.workspace_of = lambda c: str(self.ws.parent)
        self.assertEqual(self.retry()["decision"], "deny")

    def test_same_generation_and_session_with_new_launch_cannot_claim_old_permission(self):
        self.identities["c1"]["vendor"] = "codex"
        self.decide()
        target = self.target()
        self.issue(target)
        self.identities["c1"]["launch_sha256"] = hashlib.sha256(b"resumed Codex instance").hexdigest()
        self.assertEqual(self.retry()["decision"], "deny")
        self.assertEqual(self.a.overrules.preview(target)["state"], "expired")
        self.assertEqual(self.events("approval_overrule_consumed"), [])

    def test_missing_launch_stamp_is_unavailable(self):
        self.identities["c1"].pop("launch_sha256")
        self.decide()
        with self.assertRaises(ValueError):
            self.issue()
        self.assertEqual(self.events("approval_overrule"), [])

    def test_unknown_generation_and_legacy_summary_are_unavailable(self):
        self.decide(generation=None)
        with self.assertRaises(ValueError):
            self.issue()
        legacy = db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc=ARC,
                           body="old short summary", meta={"event": "approval", "chair": "c1", "decision": "deny"})
        with self.assertRaises(ValueError):
            self.a.overrules.preview(legacy["id"])

    def test_builtin_secret_and_config_guards_remain_normal_after_one_override(self):
        from room import config
        calls = [{"tool_name": "Read", "tool_input": {"file_path": str(config.STATE / "room.token")}},
                 {"tool_name": "Write", "tool_input": {"file_path": str(self.ws / "AGENTS.md"), "content": "x"}}]
        for call in calls:
            with self.subTest(tool=call["tool_name"]):
                payload = dict(self.payload, **call)
                self.assertEqual(self.decide(payload)["decision"], "deny")
                self.issue()
                self.assertEqual(self.decide(dict(payload, tool_use_id="permitted"))["rung"], "Jake overrule")
                self.assertEqual(self.decide(dict(payload, tool_use_id="normal"))["decision"], "deny")

    def test_cap_override_admits_one_call_without_uncapping_chair(self):
        with (mock.patch.object(self.a, "past_hard", return_value="hard"),
              mock.patch.object(self.a, "_enforced", return_value="hard"),
              mock.patch.object(self.a, "_tell_capped")):
            self.assertEqual(self.decide()["class"], "cap")
            self.issue()
            self.assertEqual(self.retry()["rung"], "Jake overrule")
            self.assertEqual(self.retry(tool_use_id="still-capped")["class"], "cap")

    def test_only_denies_and_escalations_write_private_history(self):
        before = self.log.head()
        with mock.patch.object(self.log, "transact", wraps=self.log.transact) as writes:
            out = self.decide(dict(self.payload, tool_name="Read", tool_input={"file_path": str(self.ws / "a.txt")}))
        self.assertEqual((out["decision"], out["rung"]), ("allow", "L1"))
        self.assertEqual(self.log.head(), before)
        writes.assert_not_called()

    def test_client_cannot_supply_internal_adapter_binding(self):
        for key in ("action_context", "policy_deny"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                self.decide(dict(self.payload, **{key: {"command": "untrusted"}}))

    def test_full_shell_context_mismatch_cannot_take_exact_command_permission(self):
        action = {"method": "item/commandExecution/requestApproval", "params": {
            "command": 'pwsh -Command "echo same"', "cwd": str(self.ws), "kind": "command",
            "environmentId": "one", "threadId": "session-c1", "turnId": "old", "itemId": "first"}}
        self.decide(action_context=action)
        self.issue()
        for key, value in (("command", 'pwsh -NoProfile -Command "echo same"'),
                           ("environmentId", "two"), ("kind", "writeStdin")):
            different = copy.deepcopy(action)
            different["params"][key] = value
            with self.subTest(key=key):
                self.assertNotEqual(self.decide(action_context=different)["rung"], "Jake overrule")
        retry_action = copy.deepcopy(action)
        retry_action["params"].update(turnId="new", itemId="retry", approvalId="transport-only", startedAtMs=2)
        self.assertEqual(self.decide(action_context=retry_action)["rung"], "Jake overrule")

    def test_one_whole_patch_grant_bypasses_all_policy_checks_once(self):
        src, dst = str(self.ws / "a.txt"), str(self.ws / "b.txt")
        action = {"method": "item/fileChange/requestApproval", "params": {"grantRoot": None},
                  "changes": [{"path": src, "kind": {"type": "update", "move_path": dst}, "diff": "-a\n+b\n"}],
                  "checks": [{"tool_name": "EnterPlanMode", "tool_input": {}},
                             {"tool_name": "AskUserQuestion", "tool_input": {}}]}
        self.decide(action_context=action)
        self.issue()
        changed = copy.deepcopy(action)
        changed["changes"][0]["diff"] = "-a\n+c\n"
        self.assertNotEqual(self.decide(action_context=changed)["rung"], "Jake overrule")
        self.assertEqual(self.decide(action_context=action)["rung"], "Jake overrule")
        self.assertEqual(self.decide(action_context=action)["decision"], "deny")
        self.assertEqual(len(self.events("approval_overrule_consumed")), 1)

    def test_adapter_policy_deny_joins_the_same_one_call_path(self):
        payload = dict(self.payload, tool_name="mcp__chrome-devtools__take_snapshot",
                       tool_input={"verbose": True})
        policy = {"class": "adapter browser policy", "why": "verbose snapshot is outside bounded reads"}
        self.assertEqual(self.decide(payload, policy_deny=policy)["decision"], "deny")
        self.issue()
        self.assertEqual(self.decide(payload, policy_deny=policy)["rung"], "Jake overrule")
        self.assertEqual(self.decide(payload, policy_deny=policy)["decision"], "deny")

    def test_real_whole_patch_checks_destination_before_allowing_the_action(self):
        source = str(self.ws / "ordinary.txt")
        allowed_destination = str(self.ws / "moved.txt")
        from room import config
        denied_destination = str(config.STATE / "synthetic-destination.txt")
        payload = dict(self.payload, tool_name="Write", tool_input={"file_path": source})

        def action(destination):
            return {"method": "item/fileChange/requestApproval", "params": {"grantRoot": None},
                    "changes": [{"path": source, "kind": {"type": "update", "move_path": destination},
                                 "diff": "-source\n+destination\n"}],
                    "checks": [{"tool_name": "Write", "tool_input": {"file_path": path}}
                               for path in (source, destination)]}

        first = self.a.rules.evaluate("Write", {"file_path": source}, str(self.ws), str(self.ws), chair="c1")
        destination = self.a.rules.evaluate("Write", {"file_path": denied_destination},
                                            str(self.ws), str(self.ws), chair="c1")
        self.assertEqual(first["disposition"], "allow")
        self.assertEqual(destination["disposition"], "deny")
        denied = action(denied_destination)
        allowed = action(allowed_destination)
        self.assertEqual(self.decide(payload, action_context=allowed)["decision"], "allow")
        self.assertEqual(self.decide(payload, action_context=denied)["decision"], "deny")
        self.assertEqual(self.events("approval_overrule"), [])
        self.issue()
        self.assertEqual(self.decide(dict(payload, tool_use_id="whole-patch"), action_context=denied)["rung"],
                         "Jake overrule")
        self.assertEqual(self.decide(dict(payload, tool_use_id="second-patch"), action_context=denied)["decision"], "deny")
        self.assertEqual(len(self.events("approval_overrule_consumed")), 1)

    def test_retry_order_is_mail_with_target_and_only_one_reissue_instruction(self):
        self.decide()
        target = self.target()
        issued = self.issue(target)
        mail = [e for e in bridge.unread(self.store, "c1", bridge.NO_CUTOFF, generation=1) if e["id"] == issued["id"]]
        self.assertEqual(len(mail), 1)
        self.assertEqual((mail[0]["from"], mail[0]["kind"], mail[0]["refs"]), ("jake", "order", [target]))
        self.assertIn("once", mail[0]["body"])
        self.assertIn("ORIGINAL call", mail[0]["body"])
        self.assertIn("permission control", mail[0]["body"])        # the redacted preview, so the seat can find its call

    def test_retry_order_preview_is_redacted_before_it_is_clipped(self):
        credential = "synthetic-credential-value"
        payload = dict(self.payload, tool_input={"questions": ["plain words " * 400],"authorization": f"Bearer {credential}"})
        self.decide(payload)
        issued = self.issue()
        body = [e for e in bridge.unread(self.store, "c1", bridge.NO_CUTOFF, generation=1) if e["id"] == issued["id"]][0]["body"]
        self.assertNotIn(credential, body)
        self.assertIn("[redacted]", body)
        self.assertIn("redacted and clipped", body)
        self.assertLess(len(body.encode("utf-8")), 2000)
        self.assertIn(self.a.overrules.preview(self.target())["call_sha256"][:12], body)

    def test_structured_secret_keys_are_redacted_in_the_preview_and_the_order_but_not_the_raw_call(self):
        values = {"client_secret": "csval-one", "GITHUB_TOKEN": "ghval-two", "accessToken": "atval-three"}
        payload = dict(self.payload, tool_input={"questions": ["permission control"], **values})
        self.decide(payload)
        preview = self.a.overrules.preview(self.target())
        issued = self.issue()
        body = [e for e in bridge.unread(self.store, "c1", bridge.NO_CUTOFF, generation=1) if e["id"] == issued["id"]][0]["body"]
        for key, value in values.items():
            with self.subTest(key=key):
                self.assertNotIn(value, json.dumps(preview))
                self.assertNotIn(value, body)
                self.assertNotIn(value, json.dumps(self.log.since(0)))
        self.assertIn("permission control", body)
        self.assertEqual(self.decide(dict(payload, tool_use_id="retry"))["rung"], "Jake overrule")      # the raw call still matches

    def test_a_short_url_password_is_redacted_in_the_preview_and_the_order_but_not_the_raw_call(self):
        """P36-3: `https://user:pass@host` has no keyword and is under the 32-character mask, so it passed both redactors."""
        password = "hunter2xyz"
        payload = dict(self.payload, tool_input={"questions": [f"git push https://user:{password}@example.invalid/x.git HEAD"]})
        self.decide(payload)
        preview = self.a.overrules.preview(self.target())
        issued = self.issue()
        body = [e for e in bridge.unread(self.store, "c1", bridge.NO_CUTOFF, generation=1) if e["id"] == issued["id"]][0]["body"]
        for text in (json.dumps(preview), body, json.dumps(self.log.since(0))):
            self.assertNotIn(password, text)
        self.assertIn("https://user:[redacted]@example.invalid/x.git", body)
        self.assertEqual(self.decide(dict(payload, tool_use_id="retry"))["rung"], "Jake overrule")      # the raw call still matches

    def test_url_userinfo_is_masked_wherever_redacted_runs_and_plain_urls_are_left(self):
        from room.approval_overrule import redacted
        masked = "git push https://user:[redacted]@example.invalid/x.git"
        self.assertEqual(redacted("git push https://user:hunter2xyz@example.invalid/x.git"), masked)
        self.assertEqual(redacted({"tool_input": {"command": "git push https://user:hunter2xyz@example.invalid/x.git"}}),
                         {"tool_input": {"command": masked}})
        self.assertEqual(redacted(redacted("git push https://user:hunter2xyz@example.invalid/x.git")), masked)
        for plain in ("curl http://host:8080/path", "mail a@b.example", "https://example.invalid/x.git", "https://user@example.invalid/x"):
            with self.subTest(plain=plain):
                self.assertEqual(redacted(plain), plain)

    def test_issue_refuses_peer_principal_and_bad_safe_word(self):
        self.decide()
        preview = self.a.overrules.preview(self.target())
        payload = {"approval": self.target(), "call_sha256": preview["call_sha256"]}
        for principal in ("c1", "oc", "guest"):
            with self.subTest(principal=principal), self.assertRaises(ValueError):
                self.a.overrules.issue(payload, principal=principal)
        for word in ("please chimichanga", "chimichanga please", "'chimichanga'", ""):
            with self.subTest(word=word), self.assertRaises(ValueError):
                self.issue(body=word)
        self.assertEqual(self.issue(body="  CHIMICHANGA\n")["state"], "issued")

    def test_raw_input_is_private_and_authenticated_preview_redacts_credentials(self):
        marker = "private-patch-canary"
        credential = "synthetic-credential-value"
        payload = dict(self.payload, tool_input={"questions": [marker], "authorization": f"Bearer {credential}"})
        self.decide(payload)
        preview = self.a.overrules.preview(self.target())
        self.assertIn(marker, json.dumps(preview))
        self.assertNotIn(credential, json.dumps(preview))
        self.assertNotIn(marker, json.dumps(self.log.since(0)))
        self.assertNotIn(credential, json.dumps(self.log.since(0)))
        self.assertNotIn(marker, json.dumps(self.a.overrules.rows(ARC)))
        changed = copy.deepcopy(payload)
        changed["tool_input"]["authorization"] = "Bearer different-credential"
        self.issue()
        self.assertNotEqual(self.decide(changed)["rung"], "Jake overrule")
        self.assertEqual(self.decide(dict(payload, tool_use_id="same-raw"))["rung"], "Jake overrule")

    def test_spent_permission_stays_spent_after_database_reopen(self):
        self.decide()
        target = self.target()
        issued = self.issue(target)
        self.assertEqual(self.retry()["decision"], "allow")
        self.log.close()
        self.log = db.Log(self.ws.parent / "room.db")
        self.room.log = self.log
        self.room.store = self.store = Store()
        db.replay(self.log, self.store)
        self.a = self.make_approvals()
        self.assertEqual(self.a.overrules.preview(target)["state"], "consumed")
        self.assertEqual(self.issue(target)["id"], issued["id"])
        self.assertEqual(self.retry()["decision"], "deny")

    def test_bare_credential_content_and_diff_are_redacted_without_clipping_or_rehashing(self):
        key = "syntheticBareCredentialCanary0123456789abcdef"
        prefix, suffix = "visible prefix " * 30, " visible suffix" * 30
        for field in ("content", "new_string", "diff"):
            with self.subTest(field=field):
                raw = prefix + " " + key + " " + suffix
                payload = dict(self.payload, tool_input={field: raw})
                context = {"method": "item/fileChange/requestApproval", "params": {"grantRoot": None},
                           "changes": [{"path": str(self.ws / "a.txt"), "kind": {"type": "add"}, "diff": raw}]}
                self.decide(payload, action_context=context)
                target = self.target()
                preview = self.a.overrules.preview(target)
                rendered = json.dumps(preview["call"])
                self.assertNotIn(key, rendered)
                self.assertIn("[redacted]", rendered)
                self.assertIn(prefix, rendered)
                self.assertIn(suffix, rendered)
                self.assertEqual(self.a.overrules.preview(target)["call_sha256"], preview["call_sha256"])
                self.issue(target)
                changed = copy.deepcopy(payload)
                changed["tool_input"][field] = raw.replace(key, "differentBareCredentialCanary0123456789abcdef")
                self.assertNotEqual(self.decide(changed, action_context=context)["rung"], "Jake overrule")
                self.assertEqual(self.decide(payload, action_context=context)["rung"], "Jake overrule")

    def test_an_authorization_scheme_does_not_shield_its_credential(self):
        """P36-3 (2-c2cc-F2, 2-c2cx-F1): short values, so the generic 32-character mask cannot hide a broken fix."""
        from room.approval_overrule import redacted
        for scheme in ("Basic", "basic", "Bearer", "Digest", "Negotiate", "Token"):
            got = redacted(f'curl -H "Authorization: {scheme} dXNlcjpwdw==" https://h/x')
            self.assertNotIn("dXNlcjpwdw", got, scheme)
            self.assertIn("[redacted]", got)
        self.assertEqual(redacted("Authorization: Bearer abc123"), "Authorization: Bearer [redacted]")
        self.assertEqual(redacted("token=abc123"), "token=[redacted]")
        self.assertEqual(redacted("plain words only"), "plain words only")
        self.assertEqual(redacted(redacted("Authorization: Basic Zm9v")), "Authorization: Basic [redacted]")

    def test_a_quoted_password_or_secret_value_is_masked_with_its_quotes_kept(self):
        """P29-6 (qc_a3 F7): a quote after the key or the separator no longer hides the value. Short canaries with no token,
        authorization or api key word and under 32 characters, so SECRET_SHAPED cannot mask a broken fix."""
        from room.approval_overrule import redacted
        for raw, masked in (('password="pw9z"', 'password="[redacted]"'), ("secret='q7z'", "secret='[redacted]'"),
                            ('{"secret": "sh0rt"}', '{"secret": "[redacted]"}'), ('"password": pw9z', '"password": [redacted]'),
                            ("password=pw9z", "password=[redacted]"), ("secret: pw9z", "secret: [redacted]")):
            with self.subTest(raw=raw):
                self.assertEqual(redacted(raw), masked)
                self.assertEqual(redacted(masked), masked)

    def test_a_quoted_value_with_spaces_and_a_serialized_quote_are_masked_whole(self):
        """P29-6 delta (revw 1155465, revw4 1156615): a quoted value runs to its closing quote, spaces included; a serialized
        call (\\" around key and value) reads like a plain one; secret_key is a key. Canaries carry no token, authorization
        or api key word, so SECRET_SHAPED cannot mask a broken fix."""
        from room.approval_overrule import redacted
        for raw, masked in (('password="pw9 z8"', 'password="[redacted]"'), ("secret='q7 z6 y5'", "secret='[redacted]'"),
                            ('\\"password\\": \\"pw9 z8\\"', '\\"password\\": \\"[redacted]\\"'),
                            ('{"password":"pw9 z8","user":"bob c"}', '{"password":"[redacted]","user":"bob c"}'),
                            ('secret_key="zz9"', 'secret_key="[redacted]"'), ("secret_key='zz9 yy8'", "secret_key='[redacted]'")):
            with self.subTest(raw=raw):
                self.assertEqual(redacted(raw), masked)
                self.assertEqual(redacted(masked), masked)
        for raw, masked in (('curl -d "{\\"secret\\": \\"p7 q8\\"}" http://h/x', 'curl -d "{\\"secret\\": \\"[redacted]\\"}" http://h/x'),
                            ("secret-key: zz9", "secret-key: [redacted]")):
            with self.subTest(raw=raw):
                self.assertEqual(redacted(raw), masked)
        for raw, masked in (('password=" pw9 z8"', 'password="[redacted]"'), ("password=' pw9 z8'", "password='[redacted]'"),
                            ('\\"password\\": \\" pw9 z8\\"', '\\"password\\": \\"[redacted]\\"'),
                            ('{"secret": " pw9 z8", "user": "bob c"}', '{"secret": "[redacted]", "user": "bob c"}'),
                            ('secret= "pw9 z8"', 'secret= "[redacted]"')):      # the separator must not eat a leading space inside the quote
            with self.subTest(raw=raw):
                self.assertEqual(redacted(raw), masked)
                self.assertEqual(redacted(masked), masked)
        for plain in ('C:\\x\\canon\\secret\\file.txt', 'password=""', '\\"password\\": \\"\\"', "secrets are kept in a vault"):
            with self.subTest(plain=plain):
                self.assertEqual(redacted(plain), plain)

    def test_unused_retry_permission_survives_reopen_for_same_occupant(self):
        self.decide()
        self.issue()
        self.log.close()
        self.log = db.Log(self.ws.parent / "room.db")
        self.room.log = self.log
        self.room.store = self.store = Store()
        db.replay(self.log, self.store)
        self.a = self.make_approvals()
        self.assertEqual(self.retry()["decision"], "allow")
        self.assertEqual(self.retry(tool_use_id="second")["decision"], "deny")

    def test_failed_mint_transaction_creates_no_permission_or_notice(self):
        self.decide()
        before = self.log.head()
        with mock.patch.object(self.log, "transact", side_effect=OSError("synthetic transaction failure")):
            with self.assertRaises(OSError):
                self.issue()
        self.assertEqual(self.log.head(), before)
        self.assertEqual(self.retry()["decision"], "deny")

    def test_publication_failure_never_refills_committed_permission(self):
        self.decide()
        target = self.target()
        with mock.patch.object(self.store, "upsert_event", side_effect=RuntimeError("synthetic publish failure")):
            issued = self.issue(target)
        db.catch_up(self.log, self.store)
        self.assertIn(issued["id"], self.store.events)
        self.assertEqual(self.retry()["decision"], "allow")
        self.assertEqual(self.issue(target)["state"], "consumed")
        self.assertEqual(self.retry(tool_use_id="second")["decision"], "deny")

    def test_failed_claim_never_returns_allow_and_keeps_grant_unspent(self):
        self.decide()
        target = self.target()
        self.issue(target)
        with mock.patch.object(self.log, "transact", side_effect=OSError("synthetic claim failure")):
            with self.assertRaises(OSError):
                self.retry()
        self.assertEqual(self.a.overrules.preview(target)["state"], "issued")
        self.assertEqual(self.retry()["decision"], "allow")


class HeldAdmission(OverruleRig):
    def setUp(self):
        super().setUp()
        self.payload.update(tool_name="Write", tool_input={"file_path": self.outside, "content": "pending"})
        self.a._target = lambda chair, verdict: "oc"

    def test_held_call_consumes_in_place_and_never_sends_retry_order(self):
        issued = []

        def click():
            issued.append(self.issue(self.target(pending=True)))
            notice = self.log.get(int(issued[0]["id"].split(":")[1]))
            self.assertIn("permission issued", notice["body"].lower())
            self.assertIn("do not retry", notice["body"].lower())
            self.assertNotIn("released", notice["body"].lower())

        self.ft.actions = [click]
        out = self.decide()
        self.assertEqual((out["decision"], out["rung"]), ("allow", "Jake overrule"))
        self.assertEqual(issued[0]["mode"], "held")
        self.assertEqual(len(self.events("approval_overrule_consumed")), 1)
        self.assertEqual(self.retry()["decision"], "deny")

    def test_the_steward_never_overrules_a_held_call(self):
        seen = []

        def click():
            target = self.target(pending=True)
            sha = self.a.overrules.preview(target)["call_sha256"]
            judged = {"disposition": "allow", "class": "default", "why": "synthetic", "rule": "synthetic"}   # reach the gate's own check
            with mock.patch.object(self.a.rules, "evaluate", return_value=judged), self.assertRaisesRegex(ValueError, "held call stays the owner"):
                self.a.overrules.issue({"approval": target, "call_sha256": sha, "finding": "x"}, principal="steward")
            seen.append(self.room.log.approval_read("SELECT COUNT(*) FROM approval_overrules")[0][0])
            self.issue(target)                                  # The owner's click still releases it

        self.ft.actions = [click]
        self.assertEqual(self.decide()["rung"], "Jake overrule")
        self.assertEqual(seen, [0])

    def test_a_consumed_the_owner_held_call_is_attributed_to_the_owner_with_no_by(self):
        self.ft.actions = [lambda: self.issue(self.target(pending=True))]
        self.assertEqual(self.decide()["rung"], "Jake overrule")
        rows = self.consumed_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["body"].startswith("The owner overruled the held original"), rows[0]["body"])
        self.assertTrue(all("by" not in e["meta"] for e in rows))

    def test_a_held_call_is_open_without_a_flag(self):
        seen = []
        self.ft.actions = [lambda: (seen.append(self.a.overrules.rows(ARC)), self.issue(self.target(pending=True)))]
        self.decide()
        self.assertEqual(([r["state"] for r in seen[0]["approvals"]], seen[0]["due"]), (["pending"], 1))

    def test_timed_out_call_gets_one_retry_instead_of_an_original_release(self):
        self.assertEqual(self.decide()["rung"], "L4")
        self.assertEqual(self.issue()["mode"], "retry")
        self.assertEqual(self.retry()["rung"], "Jake overrule")
        self.assertEqual(self.retry(tool_use_id="again")["decision"], "deny")

    def test_normal_answer_and_overrule_have_one_admission_not_a_leftover_grant(self):
        targets = []

        def answer_and_click():
            targets.append(self.target(pending=True))
            self.room.call("oc", "answer", {"ref": [e for e in self.log.since(0) if e["kind"] == "ask"][-1]["id"],
                                            "disposition": "approve"})
            self.issue(targets[0])

        self.ft.actions = [answer_and_click]
        self.assertEqual(self.decide()["decision"], "allow")
        self.assertIn(self.a.overrules.preview(targets[0])["state"], ("consumed", "expired"))
        self.assertEqual(self.retry()["decision"], "deny")

    def test_normal_allow_finished_before_click_cannot_mint_retry(self):
        self.ft.actions = [lambda: self.room.call("oc", "answer", {
            "ref": [e for e in self.log.since(0) if e["kind"] == "ask"][-1]["id"], "disposition": "approve"})]
        self.assertEqual(self.decide()["decision"], "allow")
        with self.assertRaises(ValueError):
            self.issue(self.target(pending=True))

    def test_interrupted_original_never_becomes_an_automatic_retry_on_reopen(self):
        target = []

        def interrupted():
            target.append(self.target(pending=True))
            self.issue(target[0])
            raise OSError("synthetic daemon interruption before admission")

        self.ft.actions = [interrupted]
        with self.assertRaises(OSError):
            self.decide()
        self.log.close()
        self.log = db.Log(self.ws.parent / "room.db")
        self.room.log = self.log
        self.room.store = self.store = Store()
        db.replay(self.log, self.store)
        self.a = self.make_approvals()
        self.assertEqual(self.a.overrules.preview(target[0])["state"], "expired")
        self.assertEqual(self.retry()["decision"], "deny")


class Listing(OverruleRig):
    def test_every_actionable_deny_lists_and_is_due_past_the_history_cap(self):
        targets = [self.deny(n) for n in range(105)]
        self.flag(*targets)
        out = self.lists()
        self.assertEqual(out["due"], 105)
        self.assertEqual([r["approval"] for r in out["approvals"]], targets[::-1])
        self.assertEqual(out["answered"], [])

    def test_identical_repeat_denies_collapse_to_the_newest(self):
        first = self.deny(1)
        second = self.deny(1)
        self.flag(second)
        out = self.lists()
        self.assertEqual([r["approval"] for r in out["approvals"]], [second])
        self.assertEqual([(r["approval"], r["state"]) for r in out["answered"]], [(first, "superseded")])

    def test_an_issued_newer_duplicate_keeps_the_older_identical_deny_out_of_open(self):
        first = self.deny(1)
        second = self.deny(1)
        self.issue(second)
        out = self.lists()
        self.assertEqual((out["approvals"], out["due"]), ([], 0))
        self.assertCountEqual([(r["approval"], r["state"]) for r in out["answered"]], [(first, "superseded"), (second, "issued")])

    def test_a_later_allowed_identical_call_overtakes_the_deny(self):
        target = self.deny(1)
        other = self.deny(2)
        self.flag(target, other)
        read = self.room.log.approval_read
        identity_json, sha = read("SELECT identity_json, call_sha256 FROM approval_calls WHERE final_event_id=? OR id=?", (target, target))[0]
        def work(tx):
            tx.run("INSERT INTO approval_calls(id,room_id,arc,chair,generation,session,vendor,workspace,identity_json,"
                   "call_sha256,call_json,state) VALUES ('synthetic','r',?,'c1',1,'session-c1','claude','w',?,?,'{}','allowed')",
                   (ARC, identity_json, sha))
        self.room.log.transact(work)
        out = self.lists()
        self.assertEqual([r["approval"] for r in out["approvals"]], [other])
        self.assertEqual([(r["approval"], r["state"]) for r in out["answered"]], [(target, "superseded")])

    def test_an_issued_consumed_or_foreign_occupant_row_is_history_not_due(self):
        issued = self.deny(1)
        self.issue(issued)
        self.assertEqual(self.lists()["due"], 0)
        self.assertEqual(self.lists()["answered"][0]["state"], "issued")
        self.identities["c1"]["generation"] = 2
        self.assertEqual(self.lists()["due"], 0)

    def test_a_deny_from_a_handed_off_seat_says_so_and_still_cannot_be_overruled(self):
        """P44-2: only a LATER generation is named a handoff; every other lost occupant keeps the old words, and nothing rebinds."""
        target = self.deny(1)
        self.flag(target)
        self.assertEqual(self.lists()["due"], 1)
        old = "current verified occupant unavailable"
        self.identities["c1"]["launch_sha256"] = hashlib.sha256(b"resumed instance").hexdigest()        # same generation, new launch
        row = self.lists()["answered"][0]
        self.assertEqual((row["available"], row["reason"]), (False, old))
        with self.assertRaisesRegex(ValueError, "missing or changed"):
            self.a.overrules.preview(target)
        self.identities["c1"] = {"occupant_session": "session-c1", "vendor": "claude", "generation": None}      # unknown generation
        self.assertEqual(self.lists()["answered"][0]["reason"], old)
        self.identities["c1"] = {"occupant_session": "successor", "vendor": "claude", "generation": 2,
                                 "launch_sha256": hashlib.sha256(b"successor").hexdigest()}
        out = self.lists()
        self.assertEqual((out["due"], out["approvals"]), (0, []))
        row = out["answered"][0]
        self.assertEqual(row["available"], False)
        for words in ("g1", "g2", "handed off", "normal room judgment"):
            self.assertIn(words, row["reason"])
        for promise in ("retry", "overrulable", "again"):
            self.assertNotIn(promise, row["reason"])
        with self.assertRaisesRegex(ValueError, "approval unavailable: the seat that asked \\(g1\\) has handed off to g2"):
            self.a.overrules.preview(target)
        with self.assertRaises(ValueError):                                                              # no rebind: nothing issues
            self.issue(target)
        self.assertEqual(self.events("approval_overrule"), [])

    def test_dismiss_hides_one_deny_and_changes_no_authority_table(self):
        target = self.deny(1)
        keep = self.deny(2)
        self.flag(target, keep)
        before = self.counts()
        sha = self.a.overrules.preview(target)["call_sha256"]
        receipt = self.a.overrules.dismiss({"approval": target, "call_sha256": sha}, principal="jake")
        self.assertEqual((receipt["approval"], receipt["call_sha256"], receipt["state"]), (target, sha, "dismissed"))
        self.assertRegex(receipt["id"], r"^room:\d+$")
        self.assertEqual(self.counts(), before)
        out = self.lists()
        self.assertEqual([r["approval"] for r in out["approvals"]], [keep])
        self.assertEqual([(r["approval"], r["state"]) for r in out["answered"]], [(target, "dismissed")])
        self.assertEqual(self.a.overrules.dismiss({"approval": target, "call_sha256": sha}, principal="jake")["id"], receipt["id"])
        self.assertEqual(len(self.events("approval_dismissed")), 1)
        self.assertEqual(self.a.overrules.issue({"approval": target, "call_sha256": sha}, principal="jake")["state"], "issued")

    def test_dismiss_refuses_by_name(self):
        target = self.deny(1)
        sha = self.a.overrules.preview(target)["call_sha256"]
        for principal in ("c1", "oc", "guest"):
            with self.subTest(principal=principal), self.assertRaisesRegex(ValueError, "only the authenticated owner"):
                self.a.overrules.dismiss({"approval": target, "call_sha256": sha}, principal=principal)
        for body in ({"approval": target}, {"approval": target, "call_sha256": sha, "chair": "c2"}, {"call_sha256": sha}):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "exactly approval and call_sha256"):
                self.a.overrules.dismiss(body, principal="jake")
        with self.assertRaisesRegex(ValueError, "call hash changed"):
            self.a.overrules.dismiss({"approval": target, "call_sha256": "wrong"}, principal="jake")
        self.issue(target)
        with self.assertRaisesRegex(ValueError, "only a denied call"):
            self.a.overrules.dismiss({"approval": target, "call_sha256": sha}, principal="jake")
        self.assertEqual(self.events("approval_dismissed"), [])

    def test_an_unflagged_deny_is_history_and_still_overrulable(self):
        target = self.deny(1)
        out = self.lists()
        self.assertEqual((out["approvals"], out["due"]), ([], 0))
        self.assertEqual([(r["approval"], r["state"], r["reason"]) for r in out["answered"]],
                         [(target, "denied", "not flagged as needing the owner")])
        self.assertEqual(self.issue(target)["state"], "issued")

    def test_a_flag_is_this_approval_and_hash_only_and_an_unflagged_repeat_hides_it(self):
        first = self.deny(1)
        self.flag(first)
        self.assertEqual([r["approval"] for r in self.lists()["approvals"]], [first])
        second = self.deny(1)                                  # identical call, new approval id: no flag moves to it
        out = self.lists()
        self.assertEqual((out["approvals"], out["due"]), ([], 0))
        self.assertCountEqual([(r["approval"], r["state"]) for r in out["answered"]], [(first, "superseded"), (second, "denied")])
        self.flag(second)
        self.assertEqual([r["approval"] for r in self.lists()["approvals"]], [second])

    def synthetic(self, name, state="denied", **identity):
        identity = {"room_id": config.PROJECT, "arc": ARC, "chair": "c1", "generation": 1, "session": "session-c1", **identity}
        def work(tx):
            tx.run("INSERT INTO approval_calls(id,room_id,arc,chair,generation,session,vendor,workspace,identity_json,"
                   "call_sha256,call_json,state) VALUES (?,?,?,'c1',1,'session-c1','claude','w',?,?,'{}',?)",
                   (name, identity["room_id"], identity["arc"], json.dumps(identity), "f" * 64, state))
        self.room.log.transact(work)
        return name

    def test_the_owner_needed_refuses_by_name_and_records_nothing_partial(self):
        good = self.deny(1)
        cross = self.synthetic("cross-arc", arc="other_arc")
        elsewhere = self.synthetic("cross-room", room_id="other-room")
        allowed = self.synthetic("allowed-call", state="allowed")
        for ids, said in (([good, "nope"], "not a recorded permission call"), ([good, cross], "another room or arc"),
                          ([good, elsewhere], "another room or arc"), ([good, allowed], "not denied"),
                          ([], "non-empty list"), ("room:1", "non-empty list"), ([7], "non-empty list")):
            with self.subTest(ids=ids), self.assertRaisesRegex(mcp.ToolError, said):
                self.note({"ruling": "x", "refs": ["room:1"], "jake_needed": ids})
        with self.assertRaisesRegex(mcp.ToolError, "OC chair"):
            self.flag(good, who="c1")
        for stand_alone in ({"none": True}, {"retire": ["room:1"]}):
            with self.subTest(stand_alone=stand_alone), self.assertRaisesRegex(mcp.ToolError, "note"):
                self.note({**stand_alone, "jake_needed": [good]})
        self.assertEqual([e for e in self.events("note") if "jake_needed" in e["meta"]], [])
        self.assertEqual(self.lists()["due"], 0)

    def test_a_flag_note_carries_the_approval_and_hash_and_no_call(self):
        target = self.deny(1)
        sha = self.a.overrules.preview(target)["call_sha256"]
        out = self.flag(target, target)
        meta = self.store.events[out["id"]]["meta"]
        self.assertEqual(meta["jake_needed"], [{"approval": target, "call_sha256": sha}])
        self.assertNotIn("permission control", json.dumps(meta))


class StewardRail(OverruleRig):
    """P36-20 r4: Stew issues the owner's same one-time overrule, only on a denied call the OC flagged, and every eligibility
    check is a transaction read at the INSERT (interleaving controls inject the change between preview and issue)."""

    def steward(self, target, **extra):
        sha = self.a.overrules.preview(target)["call_sha256"]
        return self.a.overrules.issue({"approval": target, "call_sha256": sha, "finding": "false deny", **extra}, principal="steward")

    def refused(self, target, said, **extra):
        before = self.counts()
        with self.assertRaisesRegex(ValueError, said):
            self.steward(target, **extra)
        self.assertEqual(self.counts(), before)

    def test_a_flagged_deny_is_overruled_once_and_the_event_says_who_and_why(self):
        target = self.deny(1)
        self.flag(target)
        receipt = self.steward(target, finding="false deny on a read of a doc")
        self.assertEqual((receipt["state"], receipt["mode"], receipt["by"], receipt["approval"]), ("issued", "retry", "steward", target))
        meta = self.store.events[receipt["id"]]["meta"]
        self.assertEqual((meta["by"], meta["finding"], meta["call_sha256"]), ("steward", "false deny on a read of a doc", receipt["call_sha256"]))
        self.assertEqual(self.steward(target)["id"], receipt["id"])         # the duplicate gets the first receipt
        self.assertEqual(self.counts()[1], 1)

    def test_the_finding_is_one_redacted_line_cut_to_200(self):
        target = self.deny(1)
        self.flag(target)
        meta = self.store.events[self.steward(target, finding="line one\nline two password: hunter2 " + "x" * 300)["id"]]["meta"]
        self.assertNotIn("\n", meta["finding"])
        self.assertNotIn("hunter2", meta["finding"])
        self.assertLessEqual(len(meta["finding"]), 200)

    def test_unflagged_and_other_hash_flags_refuse(self):
        target = self.deny(1)
        self.refused(target, "not flagged")
        other = self.deny(2)
        self.flag(other)
        self.refused(target, "not flagged")

    def sneaked(self, target, action, said):
        """`action` lands AFTER issue() read the row and before its transaction: only a check made inside the transaction can
        refuse it (revw2's placement condition). Nothing may be written."""
        sha = self.a.overrules.preview(target)["call_sha256"]
        real, ran = self.a.overrules._read, []

        def read(name):
            row = real(name)
            if not ran:
                ran.append(1)
                action()
            return row
        with mock.patch.object(self.a.overrules, "_read", read), self.assertRaisesRegex(ValueError, said):
            self.a.overrules.issue({"approval": target, "call_sha256": sha, "finding": "x"}, principal="steward")
        self.assertEqual((ran, self.counts()[1]), ([1], 0))         # the injected action may add a call row; no overrule row

    def test_a_dismissal_landing_before_the_transaction_refuses(self):
        target = self.deny(1)
        self.flag(target)
        sha = self.a.overrules.preview(target)["call_sha256"]
        self.sneaked(target, lambda: self.a.overrules.dismiss({"approval": target, "call_sha256": sha}, principal="jake"), "dismissed")

    def test_a_newer_identical_deny_landing_before_the_transaction_refuses(self):
        target = self.deny(1)
        self.flag(target)
        self.sneaked(target, lambda: self.deny(1), "later identical call")

    def test_a_later_allow_landing_before_the_transaction_refuses(self):
        target = self.deny(1)
        self.flag(target)
        identity_json, sha = self.room.log.approval_read(
            "SELECT identity_json, call_sha256 FROM approval_calls WHERE final_event_id=? OR id=?", (target, target))[0]

        def allow():
            def work(tx):
                tx.run("INSERT INTO approval_calls(id,room_id,arc,chair,generation,session,vendor,workspace,identity_json,"
                       "call_sha256,call_json,state) VALUES ('synthetic','r',?,'c1',1,'session-c1','claude','w',?,?,'{}','allowed')",
                       (ARC, identity_json, sha))
            self.room.log.transact(work)
        self.sneaked(target, allow, "later identical call")

    def test_a_changed_occupant_is_refused_by_the_transaction_recheck(self):
        target = self.deny(1)
        self.flag(target)
        real, calls = self.a.overrules.identity, []

        def identity(chair, generation=None):
            calls.append(1)
            found = real(chair, generation)
            return found if len(calls) == 1 else dict(found, generation=9)      # the pre-check passes, the transaction sees a successor
        sha = self.a.overrules.preview(target)["call_sha256"]
        before = self.counts()
        with mock.patch.object(self.a.overrules, "identity", identity), self.assertRaisesRegex(ValueError, "occupant changed before"):
            self.a.overrules.issue({"approval": target, "call_sha256": sha, "finding": "x"}, principal="steward")
        self.assertEqual(self.counts(), before)

    def verdict(self, cls="default", **extra):
        return {"disposition": "allow", "class": cls, "why": "synthetic", "rule": "synthetic", **extra}

    def test_a_stored_call_that_reaches_a_secret_class_is_refused_even_when_its_deny_was_a_cap(self):
        """F1: a cap or adapter-policy deny never reached the rules, so the deny's class proves nothing; the call is re-judged."""
        target = self.deny(1)
        self.flag(target)
        with mock.patch.object(self.a.rules, "evaluate", return_value=self.verdict("secret")):
            self.refused(target, "secret or config surface")
        with mock.patch.object(self.a.rules, "evaluate", return_value=self.verdict("config surface")):
            self.refused(target, "secret or config surface")
        self.assertEqual(self.steward(target)["state"], "issued")

    def test_every_stored_adapter_check_is_judged_with_the_original_chair_cwd_and_workspace(self):
        calls = []

        def evaluate(tool, tool_input, cwd, workspace, **kw):
            calls.append((tool, tool_input, cwd, workspace, kw["chair"], kw["context"]["session_id"]))
            return self.verdict("secret" if tool == "Write" and tool_input.get("file_path") == "third" else "default")
        checks = [{"tool_name": "Read", "tool_input": {"file_path": "one"}}, {"tool_name": "Edit", "tool_input": {"file_path": "two"}},
                  {"tool_name": "Write", "tool_input": {"file_path": "third"}}]
        call = {"tool_name": "apply_patch", "tool_input": {"path": "one"}, "cwd": "cwd-x", "action_context": {"checks": checks}}
        row = (None, json.dumps({"chair": "c1", "session": "session-c1"}), json.dumps(call))
        with mock.patch.object(self.a.rules, "evaluate", evaluate), self.assertRaisesRegex(ValueError, "secret or config surface"):
            self.a.overrules._rejudge(row, json.loads(row[1]))
        self.assertEqual([c[:2] for c in calls], [(k["tool_name"], k["tool_input"]) for k in checks])       # all three, in order
        self.assertEqual({c[2:] for c in calls}, {("cwd-x", str(self.ws), "c1", "session-c1")})

    def test_a_stored_call_that_cannot_be_judged_goes_to_the_owner(self):
        identity = json.dumps({"chair": "c1", "session": "session-c1"})
        good = {"tool_name": "Read", "tool_input": {"file_path": "x"}}
        for name, call in (("no checks", {"action_context": {"checks": []}}), ("not a list", {"action_context": {"checks": {}}}),
                           ("bad check", {"action_context": {"checks": [{"tool_name": 1, "tool_input": {}}]}}),
                           ("no input", {"tool_name": "Read"}), ("not json", None)):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "cannot be re-judged"):
                self.a.overrules._rejudge((None, identity, "not json" if call is None else json.dumps(call)), json.loads(identity))
        for name, effect in (("raises", {"side_effect": RuntimeError("boom")}), ("no class", {"return_value": {"disposition": "allow"}}),
                             ("empty class", {"return_value": self.verdict("")}), ("unjudged", {"return_value": self.verdict("unjudged", disposition="escalate")}),
                             ("an unknown class", {"return_value": self.verdict("brand new")}),
                             ("git push, broker-only", {"return_value": self.verdict("git push", disposition="deny")})):
            with self.subTest(name), mock.patch.object(self.a.rules, "evaluate", **effect), self.assertRaisesRegex(ValueError, "cannot be re-judged"):
                self.a.overrules._rejudge((None, identity, json.dumps(good)), json.loads(identity))

    def test_a_patch_context_needs_its_checks_and_only_a_shell_context_is_a_single_tool(self):
        identity = json.dumps({"chair": "c1", "session": "session-c1"})
        tool = {"tool_name": "Write", "tool_input": {"file_path": "first"}, "cwd": "c"}
        patch = "item/fileChange/requestApproval"
        shell = "item/commandExecution/requestApproval"
        for name, action in (("patch, no checks", {"method": patch}), ("patch, null checks", {"method": patch, "checks": None}),
                             ("shell, null checks", {"method": shell, "checks": None}), ("unknown method", {"method": "other"}),
                             ("not a dict", "x"), ("no method", {})):
            with self.subTest(name), mock.patch.object(self.a.rules, "evaluate", return_value=self.verdict()), \
                    self.assertRaisesRegex(ValueError, "cannot be re-judged"):
                self.a.overrules._rejudge((None, identity, json.dumps({**tool, "action_context": action})), json.loads(identity))
        for name, call in (("no context", tool), ("shell context", {**tool, "action_context": {"method": shell}})):
            with self.subTest(name), mock.patch.object(self.a.rules, "evaluate", return_value=self.verdict()) as evaluate:
                self.a.overrules._rejudge((None, identity, json.dumps(call)), json.loads(identity))
                self.assertEqual(evaluate.call_count, 1)

    def test_a_call_changed_after_it_was_judged_is_refused_inside_the_transaction(self):
        target = self.deny(1)
        self.flag(target)
        real = self.a.overrules._rejudge

        def judge_then_change(row, identity):
            real(row, identity)
            self.room.log.transact(lambda tx: tx.run("UPDATE approval_calls SET call_json=? WHERE id=?", ("{}", row[0])))
        with mock.patch.object(self.a.overrules, "_rejudge", judge_then_change):
            self.refused(target, "changed after it was judged")

    def test_a_withdrawn_flag_no_longer_flags_and_another_live_flag_still_does(self):
        """F2: the OC withdraws a flag the way it withdraws any note: supersedes or retire."""
        target = self.deny(1)
        first = self.flag(target)["id"]
        self.assertEqual(self.lists()["due"], 1)
        self.note({"retire": [first]})
        self.assertEqual((self.lists()["due"], self.lists()["approvals"]), (0, []))
        self.refused(target, "not flagged")
        second = self.flag(target)["id"]
        self.assertEqual(self.lists()["due"], 1)
        third = self.flag(target)["id"]
        self.note({"retire": [second]})
        self.assertEqual(self.steward(target)["state"], "issued")          # the third, independent flag still counts
        self.assertNotEqual(third, second)

    def test_the_event_keys_the_normalized_approval_and_the_receipt_echoes_the_callers_target(self):
        """F3: either accepted target form binds the same row; the event joins on row[5] or row[0], the echo is truthful."""
        target = self.deny(1)
        self.flag(target)
        call_id = self.target(pending=True)
        self.assertNotEqual(call_id, target)
        receipt = self.steward(call_id)
        self.assertEqual(receipt["approval"], call_id)
        self.assertEqual(self.store.events[receipt["id"]]["meta"]["approval"], target)

    def test_the_retry_order_names_the_steward(self):
        target = self.deny(1)
        self.flag(target)
        body = self.log.get(int(self.steward(target)["id"].split(":")[1]))["body"]
        self.assertIn("The Steward, on the owner's delegated authority, overruled deny", body)
        self.assertNotIn("The owner overruled", body)

    def test_a_consumed_the_owner_retry_is_attributed_to_the_owner_with_no_by(self):
        target = self.deny(1)
        self.issue(target)
        self.assertEqual(self.decide({**self.payload, "tool_input": {"questions": ["call 1"]}, "tool_use_id": "again"})["rung"], "Jake overrule")
        rows = self.consumed_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["body"].startswith("The owner overruled the recorded"), rows[0]["body"])
        self.assertTrue(all("by" not in e["meta"] for e in rows))

    def test_a_consumed_steward_retry_is_attributed_to_the_steward(self):
        target = self.deny(1)
        self.flag(target)
        self.steward(target)
        accepted = self.decide({**self.payload, "tool_input": {"questions": ["call 1"]}, "tool_use_id": "again"})
        self.assertEqual(accepted["rung"], "Jake overrule")                       # the pinned label stays
        self.assertTrue(accepted["reason"].startswith("The Steward, on the owner's delegated authority, overruled"), accepted["reason"])
        rows = self.consumed_rows()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(e["meta"].get("by") == "steward" for e in rows))
        self.assertTrue(all("The owner overruled" not in e["body"] for e in rows))

    def test_an_unreadable_issue_event_never_defaults_the_issuer_to_the_owner(self):
        target = self.deny(1)
        self.flag(target)
        self.steward(target)
        again = {**self.payload, "tool_input": {"questions": ["call 1"]}, "tool_use_id": "again"}
        for unknown in (None, ({"by": "other"}, "")):       # no event at all, then an issuer this room does not know
            with self.subTest(event=unknown), mock.patch.object(approval_overrule.Overrules, "_event_row", return_value=unknown):
                with self.assertRaisesRegex(ValueError, "issue event cannot be read|issuer this room does not know"):
                    self.decide(again)
                self.assertEqual(self.consumed_rows(), [])

    def test_an_owner_issued_overrule_is_never_reported_as_the_stewards(self):
        target = self.deny(1)
        self.flag(target)
        self.issue(target)                                                  # The owner's click, still open
        self.refused(target, "issued by the owner")
        self.assertNotIn("steward", json.dumps(self.events("approval_overrule")))

    def test_two_threads_issuing_one_pair_make_one_overrule_and_one_receipt(self):
        target = self.deny(1)
        self.flag(target)
        sha = self.a.overrules.preview(target)["call_sha256"]
        barrier = threading.Barrier(2)

        def run(_):
            barrier.wait(timeout=3)
            return self.a.overrules.issue({"approval": target, "call_sha256": sha, "finding": "x"}, principal="steward")["id"]

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(run, range(2)))
        self.assertEqual((len(set(ids)), self.counts()[1], len(self.events("approval_overrule"))), (1, 1, 1))

    def test_a_consumed_overrule_is_not_issued_twice(self):
        target = self.deny(1)
        self.flag(target)
        self.steward(target)
        accepted = self.decide({**self.payload, "tool_input": {"questions": ["call 1"]}, "tool_use_id": "again"})
        self.assertEqual(accepted["rung"], "Jake overrule")
        self.refused(target, "only a denied call")

    def test_a_secret_or_config_class_deny_goes_to_the_owner(self):
        target = self.deny(1)
        self.flag(target)
        denied_class = self.store.events[target]["meta"]["class"]
        with mock.patch.object(approval_overrule, "STEWARD_REFUSED_CLASSES", frozenset({denied_class})):
            self.refused(target, "goes to the owner")
        self.assertEqual(self.steward(target)["state"], "issued")

    def test_keys_and_principals_refuse_by_name(self):
        target = self.deny(1)
        self.flag(target)
        sha = self.a.overrules.preview(target)["call_sha256"]
        base = {"approval": target, "call_sha256": sha, "finding": "x"}
        for body in ({**base, "body": "chimichanga"}, {**base, "chair": "c2"}, {"approval": target, "call_sha256": sha},
                     {**base, "finding": " "}, {**base, "finding": 7}):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "exactly approval, call_sha256 and finding|finding must"):
                self.a.overrules.issue(body, principal="steward")
        with self.assertRaisesRegex(ValueError, "only the authenticated owner"):
            self.a.overrules.issue(base, principal="oc")
        with self.assertRaisesRegex(ValueError, "accepts only approval"):
            self.a.overrules.issue(base, principal="jake")
        self.assertEqual(self.counts()[1], 0)


class BrowserRoutes(OverruleRig):
    def setUp(self):
        super().setUp()
        self.srv = make_server(self.store, "fixture-browser", port=0, room=self.room,
                               chairs=self.chairs, approvals=self.a)
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.worker = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.worker.start()
        self.decide()
        self.flag(self.target())

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.worker.join(timeout=3)
        super().tearDown()

    def request(self, path, body, headers=None, method="POST"):
        headers = headers if headers is not None else {"X-Room-Token": "fixture-browser", "Origin": self.srv.origin}
        req = urllib.request.Request(self.srv.origin + path, data=json.dumps(body).encode() if body is not None else None,
                                     method=method, headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=3) as out:
                return out.status, json.loads(out.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_preview_and_overrule_echo_the_exact_target_hash_and_identity(self):
        target = self.target()
        status, preview = self.request("/api/approvals/preview", {"approval": target})
        self.assertEqual(status, 200)
        self.assertEqual(preview["approval"], target)
        status, issued = self.request("/api/approvals/overrule", {"approval": target,
                                         "call_sha256": preview["call_sha256"], "body": "CHIMICHANGA"})
        self.assertEqual(status, 200)
        self.assertEqual((issued["approval"], issued["call_sha256"]), (target, preview["call_sha256"]))
        self.assertEqual(issued["chair"], "c1")
        self.assertEqual(self.retry()["decision"], "allow")

    def test_mutation_and_private_preview_require_browser_token_and_own_origin(self):
        for route in ("/api/approvals/preview", "/api/approvals/overrule"):
            for headers in ({}, {"X-Room-Token": "fixture-browser"},
                            {"X-Room-Token": "fixture-browser", "Origin": "http://foreign.invalid"},
                            {"X-Room-Chair": "c1", "Authorization": "Bearer fixture-chair", "Origin": self.srv.origin}):
                with self.subTest(route=route, headers=headers):
                    self.assertEqual(self.request(route, {"approval": self.target()}, headers)[0], 403)
        self.assertEqual(self.events("approval_overrule"), [])

    def test_unknown_keys_bad_hash_and_unbound_word_are_refused(self):
        target = self.target()
        preview = self.a.overrules.preview(target)
        for body in ({"body": "chimichanga"}, {"approval": target, "call_sha256": "wrong"},
                     {"approval": target, "call_sha256": preview["call_sha256"], "chair": "c2"},
                     {"approval": target, "call_sha256": preview["call_sha256"], "body": "say chimichanga"}):
            with self.subTest(body=body):
                self.assertIn(self.request("/api/approvals/overrule", body)[0], (400, 409))
        self.assertEqual(self.events("approval_overrule"), [])

    def test_desk_list_has_status_and_digest_but_no_raw_private_call(self):
        status, out = self.request(f"/api/approvals/overrules?arc={ARC}", None, method="GET")
        self.assertEqual(status, 200)
        self.assertTrue(any(row["approval"] == self.target() for row in out["approvals"]))
        self.assertNotIn("permission control", json.dumps(out))
        # The list is private: the page must send the room token (room.js privateGet), so a read without it is refused.
        self.assertEqual(self.request(f"/api/approvals/overrules?arc={ARC}", None, {}, method="GET")[0], 403)
        self.assertEqual((out["due"], sorted(out)), (1, ["answered", "approvals", "due"]))

    def test_dismiss_route_echoes_the_target_and_hash_and_needs_the_browser_token(self):
        target = self.target()
        sha = self.a.overrules.preview(target)["call_sha256"]
        body = {"approval": target, "call_sha256": sha}
        for headers in ({}, {"X-Room-Token": "fixture-browser"}, {"X-Room-Token": "fixture-browser", "Origin": "http://foreign.invalid"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/api/approvals/dismiss", body, headers)[0], 403)
        self.assertEqual(self.events("approval_dismissed"), [])
        for bad in ({"approval": target}, dict(body, chair="c2"), dict(body, call_sha256="wrong")):
            with self.subTest(bad=bad):
                self.assertEqual(self.request("/api/approvals/dismiss", bad)[0], 400)
        status, receipt = self.request("/api/approvals/dismiss", body)
        self.assertEqual(status, 200)
        self.assertEqual((receipt["approval"], receipt["call_sha256"], receipt["state"]), (target, sha, "dismissed"))
        status, out = self.request(f"/api/approvals/overrules?arc={ARC}", None, method="GET")
        self.assertEqual((out["due"], out["approvals"], [r["state"] for r in out["answered"]]), (0, [], ["dismissed"]))
