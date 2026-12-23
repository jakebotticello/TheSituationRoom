"""Real local bundle/ref imports and durable Steward-to-MCP fetch replay, without network."""
import copy
import json
import pathlib
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from pushbroker import fetch, ipc, policy
from room import config, db, mcp, roomconfig, steward, steward_fetch as sf, steward_gitops as sg, steward_link as link
from room.store import Store
from room.tests import test_steward_gitops as fixtures

RID = fixtures.RID


class Local(fixtures.Repo):
    def setUp(self):
        super().setUp()
        self.remote = self.repo / "_scratch" / "remote"
        self.remote.mkdir(parents=True)
        fixtures.git(self.remote, "init", "-q", "-b", "main")
        (self.remote / "remote.txt").write_text("first\n")
        fixtures.git(self.remote, "add", "remote.txt")
        fixtures.git(self.remote, "commit", "-qm", "first")
        self.first = fixtures.git(self.remote, "rev-parse", "HEAD")
        fixtures.git(self.remote, "branch", "feature")
        (self.remote / "remote.txt").write_text("second\n")
        fixtures.git(self.remote, "commit", "-qam", "second")
        self.tip = fixtures.git(self.remote, "rev-parse", "HEAD")
        self.client = Mock()
        self.bundle = self.repo / "_scratch" / "fixture.bundle"
        self.prepare_bundle()

    def prepare_bundle(self):
        rows = fetch.advertised(fixtures.git(self.remote, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/"))
        fixtures.git(self.remote, "bundle", "create", "--version=2", str(self.bundle), *[row["ref"] for row in rows])
        def receive(output, workspace_id, receipt_id, deadline):
            output.write_bytes(self.bundle.read_bytes())
            return {"destination": "owner/repo", "workspace_id": workspace_id, "scope": "a" * 64}, rows
        self.client.fetch.side_effect = receive
        return rows

    def importing(self):
        with patch.object(ipc, "directory_identity", return_value=(1, 2)):
            return sf.import_bundle(self.client, self.repo, RID, time.monotonic() + 30)

    def test_import_multihead_and_rewind_only_remote_tracking_refs_and_ignore_hostile_git_env(self):
        with patch.dict(sf.os.environ, {"GIT_SSH_COMMAND": "hostile", "GIT_DIR": "hostile", "SSH_AUTH_SOCK": "agent"}), \
             patch.object(sf.subprocess, "run", wraps=subprocess.run) as run:
            out = self.importing()
            for call in run.call_args_list:
                self.assertNotIn("SSH_AUTH_SOCK", call.kwargs["env"])
                self.assertNotIn("GIT_DIR", call.kwargs["env"])
                self.assertNotIn("GIT_SSH_COMMAND", call.kwargs["env"])
                self.assertIn("protocol.allow=never", call.args[0])
        self.assertEqual(out, {"destination": "owner/repo", "ref_count": 2, "import_status": "verified", "exit": 0})
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/remotes/origin/main"), self.tip)
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/remotes/origin/feature"), self.first)
        self.assertFalse((self.repo / "remote.txt").exists())
        self.assertEqual(fixtures.git(self.repo, "tag", "--list"), "")
        fixtures.git(self.remote, "update-ref", "refs/heads/main", self.first)
        self.prepare_bundle()
        self.importing()
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/remotes/origin/main"), self.first)
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)

    def test_symbolic_destination_and_a_symbolic_race_cannot_move_a_local_branch(self):
        ref = "refs/remotes/origin/feature"
        fixtures.git(self.repo, "symbolic-ref", ref, "refs/heads/main")
        with self.assertRaisesRegex(policy.Refused, "symbolic"):
            self.importing()
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(fixtures.git(self.repo, "symbolic-ref", ref), "refs/heads/main")
        fixtures.git(self.repo, "symbolic-ref", "--delete", ref)
        original = sf.command
        def racing(repo, home, args, deadline, **kw):
            if args[0] == "update-ref":
                fixtures.git(self.repo, "symbolic-ref", ref, "refs/heads/main")
            return original(repo, home, args, deadline, **kw)
        with patch.object(sf, "command", side_effect=racing):
            try:
                self.importing()
            except sf.Ambiguous:
                pass
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)

    def test_cas_race_refuses_the_transaction_and_lost_commit_ack_is_ambiguous(self):
        original = sf.command
        def racing(repo, home, args, deadline, **kw):
            if args[0] == "update-ref":
                fixtures.git(self.repo, "update-ref", "refs/remotes/origin/feature", self.base)
            return original(repo, home, args, deadline, **kw)
        with patch.object(sf, "command", side_effect=racing), self.assertRaises(sf.Ambiguous):
            self.importing()
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/remotes/origin/feature"), self.base)
        missing = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"], capture_output=True)
        self.assertNotEqual(missing.returncode, 0)
        def lost(repo, home, args, deadline, **kw):
            value = original(repo, home, args, deadline, **kw)
            if args[0] == "update-ref":
                raise policy.Refused("ack lost")
            return value
        with patch.object(sf, "command", side_effect=lost), self.assertRaises(sf.Ambiguous) as caught:
            self.importing()
        self.assertEqual(caught.exception.summary["import_status"], "unconfirmed")
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/remotes/origin/main"), self.tip)
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)

    def test_second_update_symref_race_with_matching_old_oid_never_moves_local_main(self):
        ref = "refs/remotes/origin/main"
        fixtures.git(self.repo, "update-ref", ref, self.base)
        original, raced = sf.command, []
        def racing(repo, home, args, deadline, **kw):
            if args[0] == "update-ref":
                updates = [line.split()[1] for line in kw["feed"].splitlines() if line.startswith("update ")]
                self.assertEqual(updates[1], ref)
                fixtures.git(self.repo, "symbolic-ref", ref, "refs/heads/main")
                raced.append(ref)
            return original(repo, home, args, deadline, **kw)
        with patch.object(sf, "command", side_effect=racing):
            try:
                self.importing()
            except sf.Ambiguous:
                pass
        self.assertEqual(raced, [ref])
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/heads/main"), self.base)

    @unittest.skipUnless(sf.os.name == "nt", "Windows sharing violation regression")
    def test_held_bundle_cleanup_after_commit_keeps_verified_import_result(self):
        receive = self.client.fetch.side_effect
        held = []
        def holding(output, *args):
            result = receive(output, *args)
            held.append((output, output.open("rb")))
            return result
        self.client.fetch.side_effect = holding
        try:
            self.assertEqual(self.importing()["import_status"], "verified")
            self.assertTrue(held[0][0].exists())
            self.assertEqual(fixtures.git(self.repo, "rev-parse", "refs/remotes/origin/main"), self.tip)
        finally:
            for _, handle in held:
                handle.close()

    @unittest.skipUnless(sf.os.name == "nt", "Windows sharing violation regression")
    def test_held_bundle_cleanup_does_not_mask_the_original_import_refusal(self):
        receive = self.client.fetch.side_effect
        held = []
        def holding(output, *args):
            result = receive(output, *args)
            held.append(output.open("rb"))
            return result
        self.client.fetch.side_effect = holding
        self.client.fetch_check.side_effect = policy.Refused("fixture scope changed")
        try:
            with self.assertRaisesRegex(policy.Refused, "^fixture scope changed$"):
                self.importing()
            self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)
        finally:
            for handle in held:
                handle.close()

    def test_changed_scope_or_bundle_manifest_moves_no_refs_and_empty_import_is_explicit(self):
        self.client.fetch_check.side_effect = policy.Refused("scope changed")
        with self.assertRaisesRegex(policy.Refused, "scope changed"):
            self.importing()
        self.client.fetch_check.side_effect = None
        def mismatch(out, ids, *args):
            out.write_bytes(self.bundle.read_bytes())
            return {"destination": "owner/repo", "workspace_id": ids, "scope": "a" * 64}, [{"ref": "refs/heads/main", "oid": self.tip}]
        self.client.fetch.side_effect = mismatch
        with self.assertRaisesRegex(policy.Refused, "bundle manifest mismatch"):
            self.importing()
        self.client.fetch.side_effect = lambda out, ids, *a: ({"destination": "owner/repo", "workspace_id": ids, "scope": "a" * 64}, [])
        self.assertEqual(self.importing()["ref_count"], 0)
        self.assertEqual(fixtures.git(self.repo, "for-each-ref", "--format=%(refname)", "refs/remotes/"), "")
        self.assertEqual(fixtures.git(self.repo, "rev-parse", "HEAD"), self.base)


class Replay(fixtures.Repo):
    def setUp(self):
        super().setUp()
        self.store = Store()
        self.log = db.Log(self.repo / "_scratch" / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(self.store, self.log, "T_arc")
        was = roomconfig.freeze(roomconfig.parse('[chairs.oc]\nvendor="claude"\nroles=["OC"]\narc="T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)
        self.held = {"destination": "a" * 100 + "/" + "b" * 100, "ref_count": 2, "import_status": "verified", "exit": 0}
        self.importer = Mock(return_value=self.held)
        self.rows_by_id = {}

    def emit(self, phase, meta):
        self.rows.append((phase, meta))
        event = self.log.append(frm="room", to=["room"], kind="system", arc="T_arc", body="fixture",
                                meta={"event": sg.EVENT, "phase": phase, **meta})
        self.rows_by_id[event["id"]] = event
        return event["id"]

    def operate(self, rid=RID, emitter=None, summary_get=None):
        get = summary_get or (lambda event: self.log.get(int(event.split(":")[1])))
        with patch.object(config, "ROOM_ARC", "T_arc"), patch.object(sf, "import_bundle", self.importer):
            return sg.run(self.repo, self.ledger.once, self.ledger.record, emitter or self.emit, rid,
                          {"op": "fetch", "args": {}, "expect": {}}, view=self.view, client=Mock(), summary_get=get)

    def caller(self, answer, rid=RID):
        with patch.object(steward, "is_steward_room", return_value=True), patch.object(link, "call", return_value=(200, answer, rid)):
            return self.room.call("oc", "room_git", {"room": "alpha", "op": "fetch", "receipt_id": rid})

    def test_longest_destination_replays_exact_summary_through_real_mcp_without_reexecution(self):
        first = self.operate()
        self.assertEqual(self.caller(first)["answer"]["fetch"], self.held)
        recorded = self.ledger.rows[RID]["done"]["detail"]
        self.assertLessEqual(len(recorded), link.DETAIL_MAX)
        self.assertIn("summary", json.loads(recorded))
        again = self.operate()
        self.assertTrue(again["repeat"])
        self.assertEqual(self.caller(again)["answer"]["fetch"], self.held)
        self.importer.assert_called_once()
        self.assertEqual([phase for phase, _ in self.rows], ["intent", "outcome"])

    def test_missing_conflicting_and_malformed_summary_echo_unknown_and_never_import_again(self):
        self.operate()
        stored = copy.deepcopy(list(self.rows_by_id.values())[-1])
        variants = [None, dict(stored, arc="other")]
        for key, value in (("receipt_id", "f" * 32), ("op", "status"), ("phase", "intent"), ("fetch", dict(self.held, ref_count=True))):
            row = copy.deepcopy(stored)
            row["meta"][key] = value
            variants.append(row)
        for row in variants:
            answer = self.operate(summary_get=lambda event, row=row: row)
            self.assertEqual(answer["outcome"], "unknown")
            self.assertEqual(self.caller(answer)["answer"]["outcome"], "unknown")
        self.importer.assert_called_once()

    def test_first_reply_does_not_claim_success_without_durable_summary_and_bad_mcp_success_is_rejected(self):
        answer = self.operate(emitter=lambda phase, meta: self.emit(phase, meta) if phase == "intent" else False)
        self.assertEqual(self.caller(answer)["answer"]["outcome"], "unknown")
        again = self.operate()
        self.assertEqual(again["outcome"], "unknown")
        self.importer.assert_called_once()
        for fields in ({}, {"fetch": dict(self.held, exit=True)}, {"fetch": dict(self.held, import_status="unconfirmed", exit=None)}):
            with self.assertRaises(mcp.ToolError):
                self.caller({"receipt": {"id": RID}, "op": "fetch", "outcome": "ran", "exit": 0, **fields})

    def test_ambiguous_import_summary_replays_but_pending_receipt_and_missing_client_never_import(self):
        self.importer.side_effect = sf.Ambiguous("ack lost", self.held)
        first = self.operate()
        self.assertEqual(self.caller(first)["answer"]["fetch"]["import_status"], "unconfirmed")
        again = self.operate()
        self.assertEqual(self.caller(again)["answer"]["outcome"], "ambiguous")
        self.importer.assert_called_once()
        pending = "f" * 32
        self.ledger.rows[pending] = {"sha": link.action_sha(sg.ACTION, self.repo_s, {"op": "fetch", "args": {}, "expect": {}}), "done": None}
        with self.assertRaisesRegex(sg.GitOpError, "pending"):
            self.operate(rid=pending)
        with self.assertRaisesRegex(sg.GitOpError, "no protected push client"):
            self.run_op("fetch", rid="e" * 32)

    def test_a_broker_refusal_of_the_fetch_is_a_named_409_with_nothing_run_and_no_direct_git_fallback(self):
        reason = "fetch repo owner/repo has no enrolled credential"
        self.importer.side_effect = policy.Refused(reason)
        spy = Mock(return_value=(0, ""))
        with patch.object(config, "ROOM_ARC", "T_arc"), patch.object(sf, "import_bundle", self.importer):
            with self.assertRaises(sg.GitOpError) as caught:
                sg.run(self.repo, self.ledger.once, self.ledger.record, self.emit, RID, {"op": "fetch", "args": {}, "expect": {}},
                       view=self.view, client=Mock(), execute=spy)
        self.assertEqual(caught.exception.status, 409)
        self.assertIn(reason, caught.exception.detail)
        self.assertEqual(self.ledger.rows[RID]["done"]["outcome"], "refused")
        self.importer.assert_called_once()
        spy.assert_not_called()
