"""Room authority and mirror idempotence, with no protected runtime connection."""
import contextlib
import io
import json
import os
import pathlib
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

from room import db, mcp, occupancy, push_client, roles
from room.store import Store, StoreError


OID = "a" * 40
REQUEST = {"owner": "o", "repo": "r", "commit_oid": OID}
CREDENTIAL = {"room_id": "room1", "credential": "isolated"}


_BUILD = patch.object(mcp.push_bundle, "build")      # no test here makes a real bundle; the bundle tests live in test_push_bundle


def setUpModule():
    _BUILD.start()


def tearDownModule():
    _BUILD.stop()


class RoomGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.room = mcp.Room(Store(), self.log, "arc")
        self.principal = occupancy.Principal("desk", 2)
        self.ref = types.SimpleNamespace(generation=2, session_id="session", stopping=False, booting=None)
        self.room.occupancy = types.SimpleNamespace(ref=lambda c: self.ref, chair_lock=lambda c: threading.RLock())
        self.room.push_client = Mock()
        self.room.push_client.submit.return_value = {"status": "pending", "attempt_id": "a" * 32, "completed": False}
        self.room.push_client.receipt.side_effect = lambda result, **kw: result
        self.cfg = types.SimpleNamespace(roles_of=lambda c: ("DESK",), permissions_of=lambda c: ("git_push",))

    def test_current_desk_and_permission_forward_only_fixed_body(self):
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            self.room._push(self.principal, dict(REQUEST, owner="O"))
        args = self.room.push_client.submit.call_args.args
        self.assertEqual(args[0], REQUEST)  # the destination is lowercased, nothing else is added
        self.assertEqual(args[1]["generation"], 2)

    def test_a_branch_push_forwards_its_ref_and_expectation_and_nothing_else(self):
        for extra in ({"ref": "refs/heads/osprey", "expect": {"head": "b" * 40}}, {"ref": "refs/heads/osprey", "expect": {"absent": True}},
                      {"ref": "refs/heads/main"}, {"expect": {"head": "b" * 40}}):
            with self.subTest(extra=extra), patch.object(mcp.roomconfig, "current", return_value=self.cfg):
                self.room._push(self.principal, dict(REQUEST, **extra))
                self.assertEqual(self.room.push_client.submit.call_args.args[0], dict(REQUEST, **extra))

    def test_a_malformed_branch_request_is_refused_before_any_bundle_or_transport(self):
        gone = {"absent": True}
        for extra in ({"ref": "refs/heads/osprey"}, {"ref": "refs/tags/v1", "expect": gone}, {"ref": "+refs/heads/a", "expect": gone},
                      {"ref": "refs/heads/a", "expect": {"head": "x"}}, {"ref": "refs/heads/a", "expect": "absent"},
                      {"ref": "refs/heads/a", "expect": gone, "force": True}):
            with self.subTest(extra=extra), patch.object(mcp.roomconfig, "current", return_value=self.cfg):
                mcp.push_bundle.build.reset_mock()
                with self.assertRaises(mcp.ToolError):
                    self.room._push(self.principal, dict(REQUEST, **extra))
                mcp.push_bundle.build.assert_not_called()
        self.room.push_client.submit.assert_not_called()

    def test_stale_stopping_bare_and_missing_permission_refuse_before_transport(self):
        cases = ["desk", occupancy.Principal("desk", 1), occupancy.Principal("desk", 2, "prev")]
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            for principal in cases:
                with self.assertRaises(mcp.ToolError):
                    self.room._push(principal, REQUEST)
            self.ref.stopping = True
            with self.assertRaises(mcp.ToolError):
                self.room._push(self.principal, REQUEST)
            self.ref.stopping = False
            self.cfg.permissions_of = lambda c: ()
            with self.assertRaises(mcp.ToolError):
                self.room._push(self.principal, REQUEST)
        self.room.push_client.submit.assert_not_called()

    def test_a_remote_read_forwards_only_owner_repo_ref_for_a_current_git_push_desk(self):
        self.room.push_client.read_head.return_value = {"status": "absent"}
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            self.assertEqual(self.room._remote(self.principal, {"owner": "o", "repo": "r", "op": "head", "ref": "refs/heads/osprey"}),
                             {"status": "absent"})
        args = self.room.push_client.read_head.call_args.args
        self.assertEqual(args[0], {"owner": "o", "repo": "r", "ref": "refs/heads/osprey"})     # op is the tool's, not the broker's
        self.assertEqual(args[1], {"chair": "desk", "generation": 2, "session": "session"})

    def test_a_remote_read_needs_the_push_authority_a_push_needs(self):
        cases = ["desk", occupancy.Principal("desk", 1), occupancy.Principal("desk", 2, "prev")]
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            for principal in cases:
                with self.assertRaises(mcp.ToolError):
                    self.room._remote(principal, {"owner": "o", "repo": "r", "op": "head"})
            self.ref.stopping = True
            with self.assertRaises(mcp.ToolError):
                self.room._remote(self.principal, {"owner": "o", "repo": "r", "op": "head"})
            self.ref.stopping = False
            self.cfg.permissions_of = lambda c: ()
            with self.assertRaisesRegex(mcp.ToolError, "Git Push permission"):
                self.room._remote(self.principal, {"owner": "o", "repo": "r", "op": "head"})
        self.room.push_client.read_head.assert_not_called()

    def test_remote_status_is_the_desks_own_cache_and_store_read_and_head_still_needs_its_target(self):
        sent = []
        self.room.push_client = push_client.Client(self.log, self.room.store, "arc", "r1", pathlib.Path(self.tmp.name) / "cfg", sent.append)
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            view = self.room._remote(self.principal, {"op": "status"})
            self.assertEqual((view["state"], view["room_id"], view["attempts"]), ("unavailable", "r1", []))
            for bad in ({"op": "status", "owner": "o", "repo": "r"}, {"op": "status", "ref": "refs/heads/main"}, {"op": "head"},
                        {"op": "head", "repo": "r"}, {}, {"op": "other"}):
                with self.subTest(bad=bad), self.assertRaises(mcp.ToolError):
                    self.room._remote(self.principal, bad)
        self.assertEqual(sent, [])                                                       # no broker call from any of them
        self.assertEqual(mcp.Room.TOOLS["remote"]["required"], ["op"])

    def test_remote_status_is_any_current_seated_chairs_read_and_head_and_push_keep_the_push_authority(self):
        """P38-22 (owner 1240921): any current occupant reads the grant status with no commits behavior or Git Push; a bare, previous-generation,
        stale or stopping caller still refuses; head and push still need the push authority."""
        self.room.push_client = push_client.Client(self.log, self.room.store, "arc", "r1", pathlib.Path(self.tmp.name) / "cfg", lambda m: 1 / 0)
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            for principal in ("desk", occupancy.Principal("desk", 1), occupancy.Principal("desk", 2, "prev")):
                with self.assertRaises(mcp.ToolError):
                    self.room._remote(principal, {"op": "status"})
            self.ref.stopping = True
            with self.assertRaises(mcp.ToolError):
                self.room._remote(self.principal, {"op": "status"})
            self.ref.stopping = False
            self.cfg.permissions_of = lambda c: ()
            self.cfg.roles_of = lambda c: ()                                        # no Git Push and no commits behavior: a plain seat
            self.assertIn("attempts", self.room._remote(self.principal, {"op": "status"}))
            with self.assertRaisesRegex(mcp.ToolError, "Git Push permission"):
                self.room._remote(self.principal, {"owner": "o", "repo": "r", "op": "head"})
            with self.assertRaisesRegex(mcp.ToolError, "Git Push permission"):
                self.room._push(self.principal, REQUEST)
            self.cfg.permissions_of = lambda c: ("git_push",)
            self.assertIn("attempts", self.room._remote(self.principal, {"op": "status"}))
            with patch.object(Store, "bucket", side_effect=StoreError("evicted")):
                with self.assertRaisesRegex(mcp.ToolError, "remote status: push status unavailable"):
                    self.room._remote(self.principal, {"op": "status"})

    def test_mirror_replay_returns_same_stored_event(self):
        client = push_client.Client(self.log, self.room.store, "arc", "room1", pathlib.Path(self.tmp.name) / "cfg")
        result = {"attempt_id": "b" * 32, "room_id": "room1", "status": "refused", "reason": "expired"}
        first = client.record(result)
        self.assertEqual(first, client.record(result))
        self.assertEqual(len(self.log.since(0)), 1)

    def tap_client(self, desk):
        client = push_client.Client(self.log, self.room.store, "arc", "room1", pathlib.Path(self.tmp.name) / "cfg")
        client.desk_of = lambda: desk
        return client

    TAP = {"attempt_id": "c" * 32, "room_id": "room1", "status": "approved", "destination": "o/r", "commit_oid": OID}

    def test_a_broker_tap_is_one_say_to_the_seated_desk_and_a_replay_adds_nothing(self):
        client = self.tap_client(["desk1"])
        first = client.record(self.TAP)
        self.assertEqual(client.record(self.TAP), first)
        (event,) = self.log.since(0)
        self.assertEqual((event["from"], event["to"], event["kind"]), ("room", ["desk1"], "say"))
        for part in ("APPROVED", "[decision " + "c" * 32 + "]", "room room1", "repo o/r", "first commit " + "a" * 12,
                     "grant, not a finished push", "If a Create Room owns this push, only Resume in that flow; no seat resubmits it.",
                     "Otherwise the chair that filed it rechecks current intent and scope",
                     "resubmits the refused request once, with the ref and expect its mirrored request records", "Never replay an ambiguous or pending push"):
            self.assertIn(part, event["body"])
        self.assertNotIn("Chair request:", event["body"])          # P46-25: no sentence a Desk can read as its own instruction when a Create owns the push
        self.assertNotIn("No Desk seated", event["body"])
        client.record({"attempt_id": "d" * 32, "room_id": "room1", "status": "refused", "reason": "expired"})
        self.assertEqual(self.log.since(0)[-1]["kind"], "system")                          # an ordinary push result is unchanged

    def test_a_denied_tap_with_no_seated_desk_is_a_room_record_that_says_so(self):
        client = self.tap_client([])
        client.record(dict(self.TAP, status="denied"))
        (event,) = self.log.since(0)
        self.assertEqual((event["to"], event["kind"]), (["room"], "say"))
        for part in ("DENIED", "the owner denied this push. Resubmit only if the owner asks.", "No Desk seated"):
            self.assertIn(part, event["body"])

    def test_a_callback_refusal_reaches_the_desk_once_with_its_request_and_recovery(self):
        client = self.tap_client(["desk1"])
        result = dict(self.TAP, status="approval_refused", request_id="e" * 32, reason_code="expired",
                      reason="Approval expired: the Desk must resubmit for a new ask.")
        first = client.record(result)
        self.assertEqual(client.record(result), first)
        (event,) = self.log.since(0)
        self.assertEqual((event["to"], event["kind"]), (["desk1"], "say"))
        for part in ("REFUSED", "e" * 32, "Approval expired", "resubmit for a new ask", "no push was submitted"):
            self.assertIn(part, event["body"])
        self.room.push_client.submit.assert_not_called()

    def test_a_tap_that_cannot_be_published_is_not_acked_and_mails_once_on_the_retry(self):
        client = self.tap_client(["desk1"])
        row = {"id": "c" * 32 + ":room", "body": json.dumps(self.TAP)}
        client.path.write_text(json.dumps(CREDENTIAL))
        client.call = Mock(return_value={"events": [row], "phone_error": None})
        with patch.object(db, "publish", return_value=False):
            with self.assertRaisesRegex(push_client.policy.Refused, "mirror unavailable"):
                client.pass_()
        self.assertEqual([c.args[0] for c in client.call.call_args_list], ["poll"])        # the decision was not acked before its say
        client.call = Mock(side_effect=[{"events": [row], "phone_error": None}, {"acked": row["id"]}])
        with patch.object(db, "publish", return_value=True), patch.object(self.log, "pending", set()):
            client.pass_()
        self.assertEqual([c.args[0] for c in client.call.call_args_list], ["poll", "ack"])
        self.assertEqual(len([e for e in self.log.since(0) if e["kind"] == "say"]), 1)      # the retry found the one say, it sent no second

    def test_local_refusals_attribute_only_authenticated_actor_and_validated_request(self):
        client = self.room.push_client
        self.cfg.chairs = {"desk": None}
        self.cfg.arc_of = lambda chair: "source_arc"
        self.room.occupancy.ref = lambda chair: self.ref if chair == "desk" else None
        cases = (
            ("malformed_owner", self.principal, dict(REQUEST, owner="untrusted/value"),
             "invalid GitHub destination", None, None, None),
            ("malformed_oid", self.principal, dict(REQUEST, commit_oid="untrusted/value"),
             "commit_oid must be full", None, None, None),
            ("disabled", self.principal, REQUEST, "verified current occupant", "o", "r", OID),
            ("stale", occupancy.Principal("desk", 1), REQUEST, "occupant stale", "o", "r", OID),
            ("bare", "desk", REQUEST, "verified current occupant", "o", "r", OID),
            ("absent", None, REQUEST, "verified current occupant", "o", "r", OID),
            ("unregistered", occupancy.Principal("unknown", 2), REQUEST, "occupant stale", "o", "r", OID),
        )
        for case, principal, body, error, owner, repo, commit in cases:
            with self.subTest(case=case):
                client.reset_mock()
                self.room.push_client = None if case == "disabled" else client
                with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
                    with self.assertRaisesRegex(mcp.ToolError, error):
                        self.room._push(principal, body)
                event = self.log.since(0)[-1]
                attributed = case not in ("bare", "absent", "unregistered")
                self.assertEqual(event["arc"], "source_arc" if attributed else "arc")
                self.assertEqual(event["meta"], {"event": "push_refused",
                                                "chair": "desk" if attributed else None,
                                                "generation": getattr(principal, "generation", None) if attributed else None,
                                                "owner": owner, "repo": repo, "commit_oid": commit})
                self.assertTrue(event["body"].startswith("push refused: "))
                self.assertNotIn("untrusted/value", event["body"])
                client.submit.assert_not_called()
                client.receipt.assert_not_called()

    def test_expired_broker_receipt_is_a_named_tool_error(self):
        self.room.push_client.submit.return_value = {"status": "refused", "reason": "grant expired; fresh ask on next push",
                                                     "attempt_id": "c" * 32}
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            with self.assertRaisesRegex(mcp.ToolError, "expired"):
                self.room._push(self.principal, REQUEST)

    def test_a_broker_refusal_tells_the_steward_and_a_wait_for_the_tap_does_not(self):
        for reason, told in (("grant expired; fresh ask on next push", True), ("approval pending; resubmit after the tap", False)):
            with self.subTest(reason=reason):
                self.room.push_client.submit.return_value = {"status": "refused", "reason": reason, "attempt_id": "c" * 32}
                with patch.object(mcp.roomconfig, "current", return_value=self.cfg), patch.object(mcp.steward_emit, "emit") as emit:
                    with self.assertRaises(mcp.ToolError):
                        self.room._push(self.principal, REQUEST)
                if not told:
                    emit.assert_not_called()
                    continue
                row = self.log.since(0)[-1]
                emit.assert_called_once()
                self.assertEqual(emit.call_args.args[3:], ("push_refused", {"event_ref": row["id"], "chair": row["meta"]["chair"],
                                                                            "owner": "o", "repo": "r", "reason": row["body"][len("push refused: "):][:300]}))

    def test_a_push_that_named_no_repo_tells_the_steward_nothing(self):
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg), patch.object(mcp.steward_emit, "emit") as emit:
            with self.assertRaises(mcp.ToolError):
                self.room._push(self.principal, dict(REQUEST, owner="untrusted/value"))
        emit.assert_not_called()

    def test_moved_commits_flag_grants_owner_with_permission_and_removes_old_role(self):
        table = {key: dict(row) for key, row in roles.ROLE_TABLE.items()}
        for key, row in table.items():
            row["behaviors"] = tuple(flag for flag in row["behaviors"] if flag != "commits")
        table["ENG"]["behaviors"] += ("commits",)
        with patch.object(roles, "ROLE_TABLE", table), patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            with self.assertRaises(mcp.ToolError):
                self.room._push(self.principal, REQUEST)
            self.cfg.roles_of = lambda c: ("ENG",)
            self.assertEqual(self.room._push(self.principal, REQUEST)["status"], "pending")
            self.cfg.permissions_of = lambda c: ()
            with self.assertRaises(mcp.ToolError):
                self.room._push(self.principal, REQUEST)

    def test_submit_is_fenced_but_receipt_processing_is_outside_lifecycle_lock(self):
        held = [False]
        class Lock:
            def __enter__(self):
                held[0] = True

            def __exit__(self, *a):
                held[0] = False
        self.room.occupancy.chair_lock = lambda c: Lock()
        def submit(*a):
            self.assertTrue(held[0])
            return {"status": "pending", "completed": False, "attempt_id": "d" * 32}
        def receipt(result, **kw):
            self.assertFalse(held[0])
            self.assertEqual(kw, {"request": REQUEST,
                                  "actor": {"chair": "desk", "generation": 2, "session": "session"}})
            # A handoff after accepted submission does not retroactively erase it.
            self.ref.generation = 3
            return result
        self.room.push_client.submit.side_effect = submit
        self.room.push_client.receipt.side_effect = receipt
        with patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            result = self.room._push(self.principal, REQUEST)
        self.assertEqual(result["status"], "pending")
        self.assertFalse(result["completed"])

    def test_bundle_is_made_for_the_room_workspace_between_two_authority_checks(self):
        order = []
        class Lock:
            def __enter__(self):
                order.append("lock")

            def __exit__(self, *a):
                order.append("unlock")
        self.room.occupancy.chair_lock = lambda c: Lock()
        self.room.push_client.submit.side_effect = lambda *a: order.append("submit") or {
            "status": "pending", "completed": False, "attempt_id": "d" * 32}
        with patch.object(mcp.push_bundle, "build", side_effect=lambda *a: order.append("build")) as build, \
             patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            self.room._push(self.principal, REQUEST)
        build.assert_called_once_with(mcp.config.PROJECT_DIR, "r", OID)
        self.assertEqual(order, ["lock", "unlock", "build", "lock", "submit", "unlock"])

    def test_occupant_stopped_or_revoked_during_production_never_submits(self):
        def stop(*a):
            self.ref.stopping = True

        def revoke(*a):
            self.cfg.permissions_of = lambda c: ()
        for case, change, error in (("stopping", stop, "stopping or booting"), ("revoked", revoke, "Git Push permission")):
            with self.subTest(case=case):
                self.ref.stopping = False
                self.cfg.permissions_of = lambda c: ("git_push",)
                with patch.object(mcp.push_bundle, "build", side_effect=change), \
                     patch.object(mcp.roomconfig, "current", return_value=self.cfg):
                    with self.assertRaisesRegex(mcp.ToolError, error):
                        self.room._push(self.principal, REQUEST)
                self.room.push_client.submit.assert_not_called()

    def test_a_failed_bundle_is_named_logged_and_never_submitted(self):
        failure = push_client.policy.Refused("push bundle not produced: producer failed")
        with patch.object(mcp.push_bundle, "build", side_effect=failure), \
             patch.object(mcp.roomconfig, "current", return_value=self.cfg):
            with self.assertRaisesRegex(mcp.ToolError, "^push bundle not produced: producer failed$"):
                self.room._push(self.principal, REQUEST)
        self.assertEqual(self.log.since(0)[-1]["body"], "push refused: push bundle not produced: producer failed")
        self.room.push_client.submit.assert_not_called()

    def registered(self, transport):
        path = pathlib.Path(self.tmp.name) / "cfg"
        path.write_text(json.dumps(CREDENTIAL))
        return push_client.Client(self.log, self.room.store, "arc", "room1", path, transport=transport)

    def test_pending_and_terminal_mirrors_are_separate_and_ack_loss_never_retries(self):
        transport = Mock(side_effect=push_client.policy.Refused("ack unavailable"))
        client = self.registered(transport)
        with self.assertRaisesRegex(push_client.policy.Refused, "ambiguous"):
            client.submit(REQUEST, {})
        self.assertEqual(transport.call_count, 1)
        pending = {"status": "pending", "completed": False, "attempt_id": "e" * 32, "room_id": "room1"}
        terminal = dict(pending, status="accepted", completed=True)
        first = client.record(pending)
        final = client.record(terminal)
        self.assertNotEqual(first, final)
        self.assertEqual(client.record(terminal), final)
        self.assertEqual(len(self.log.since(0)), 2)

    def test_submit_connect_send_ack_share_deadline_and_late_ack_is_ambiguous(self):
        clock = [0.0]
        bounds = []
        def connect(*a, deadline):
            bounds.append(deadline)
            clock[0] += 2
            return Mock()
        def send(handle, message, deadline):
            bounds.append(deadline)
            self.assertEqual(message["deadline"], deadline)
            clock[0] += 3
        def receive(handle, deadline):
            bounds.append(deadline)
            clock[0] += 6
            return {"result": {"status": "pending", "durable": True, "completed": False, "destination": "o/r",
                               "commit_oid": OID, "room_id": "room1", "attempt_id": "f" * 32}}
        client = self.registered(None)
        with patch.object(push_client.time, "monotonic", side_effect=lambda: clock[0]), \
             patch.object(push_client.ipc, "sid", return_value="sid"), \
             patch.object(push_client.ipc, "connect", side_effect=connect), \
             patch.object(push_client.ipc, "send", side_effect=send), \
             patch.object(push_client.ipc, "receive", side_effect=receive):
            with self.assertRaisesRegex(push_client.policy.Refused, "ambiguous"):
                client.submit(REQUEST, {})
        self.assertEqual(bounds, [10, 10, 10])

    def test_an_unregistered_room_refuses_before_any_transport_and_is_not_ambiguous(self):
        transport = Mock()
        client = push_client.Client(self.log, self.room.store, "arc", "room1", pathlib.Path(self.tmp.name) / "none", transport)
        for op in ("push", "poll", "ack"):
            with self.subTest(op=op), self.assertRaisesRegex(push_client.policy.Refused,
                                                            "^push room not registered with the broker yet$"):
                client.call(op, {})
        transport.assert_not_called()

    def test_the_push_ask_is_bounded_so_the_caller_never_waits_on_a_long_poll(self):
        transport = Mock(return_value={"room_id": "room1", "destination": "o/r", "commit_oid": OID, "attempt_id": "f" * 32,
                                       "status": "refused", "reason": "approval pending; resubmit after the tap"})
        client = self.registered(transport)
        with patch.object(push_client.time, "monotonic", return_value=50.0):
            client.submit(REQUEST, {})
        self.assertEqual(transport.call_args.args[0]["deadline"], 60.0)


class SubmissionEffects(unittest.TestCase):
    """Real isolated room transactions and publication; no native broker or SCM."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "client.json"
        self.config = dict(CREDENTIAL)
        self.path.write_text(json.dumps(self.config))
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.request = dict(REQUEST)
        self.actor = {"chair": "desk", "generation": 2, "session": "session"}
        self.result = dict(room_id="room1", destination="o/r", commit_oid=OID, attempt_id="a" * 32,
                           status="pending", durable=True, completed=False)
        self.transport = Mock(return_value=self.result)
        self.client = push_client.Client(self.log, self.store, "arc", "room1", self.path, self.transport)

    def project(self, result=None):
        return self.client.receipt(result or self.result, request=self.request, actor=self.actor)

    def test_bad_config_is_known_before_transport(self):
        cases = (None, {}, dict(self.config, room_id="other"), dict(self.config, extra=1), dict(self.config, repos={}, extra=1),
                 *(dict(self.config, credential=value) for value in (None, 42, "")))
        for cfg in cases:
            with self.subTest(config=cfg):
                self.path.write_text(json.dumps(cfg))
                with self.assertRaises(push_client.policy.Refused) as caught:
                    self.client.submit(self.request, self.actor)
                self.assertNotIn("ambiguous", str(caught.exception))
                self.transport.assert_not_called()
        self.path.unlink()
        with self.assertRaisesRegex(push_client.policy.Refused, "not registered"):
            self.client.submit(self.request, self.actor)
        self.transport.assert_not_called()

    def test_a_legacy_enrollment_with_repos_still_sends_its_credential_and_the_request(self):
        self.path.write_text(json.dumps(dict(self.config, repos={"o/r": {"anything": 1}})))
        before = self.path.read_bytes()
        body = {"owner": "o", "repo": "r", "commit_oid": OID}
        self.client.call("push", body, self.actor)
        sent = self.transport.call_args.args[0]
        self.assertEqual({k: v for k, v in sent.items() if k != "deadline"},
                         {"room_id": "room1", "credential": "isolated", "op": "push", "body": body, "actor": self.actor})
        self.assertNotIn("repos", json.dumps(sent))               # it selects nothing and never travels
        self.assertEqual(self.path.read_bytes(), before)          # the file is never rewritten

    def test_bad_body_never_reads_config_or_sends(self):
        with patch.object(self.client, "config") as config:
            for body in (None, {}, dict(self.request, extra=True), dict(self.request, commit_oid="bad"),
                         {"repo_id": "r", "commit_oid": OID}):
                with self.subTest(body=body), self.assertRaises(push_client.policy.Refused):
                    self.client.submit(body, self.actor)
            config.assert_not_called()
        self.transport.assert_not_called()

    def test_config_read_once_and_fixed_request_sent(self):
        with patch.object(self.client, "config", wraps=self.client.config) as config:
            self.assertEqual(self.client.submit(self.request, self.actor), self.result)
        config.assert_called_once()
        self.transport.assert_called_once()
        sent = self.transport.call_args.args[0]
        self.assertEqual(sent["body"], self.request)
        self.assertIsNot(sent["body"], self.request)
        self.assertEqual((sent["op"], sent["credential"]), ("push", "isolated"))

    def test_transport_failures_are_ambiguous_once_and_do_not_echo(self):
        denied = push_client.ipc.ConnectStageError("open", type("error", (Exception,), {"winerror": 5})("private detail"))
        for error, expected in ((push_client.policy.Refused("private detail"), push_client.AMBIGUOUS),
                                (OSError("private detail"), push_client.AMBIGUOUS),
                                (push_client.PipeConnectError(denied),            # a failed connect sent nothing: named, not ambiguous
                                 "push not submitted: protected push client unreachable (connect stage open, winerror 5); "
                                 "nothing was sent; report before resubmit")):
            with self.subTest(error=type(error).__name__):
                self.transport.reset_mock()
                self.transport.side_effect = error
                with self.assertRaises(push_client.policy.Refused) as caught:
                    self.client.submit(self.request, self.actor)
                self.assertEqual(str(caught.exception), expected)
                self.assertFalse(hasattr(caught.exception, "detail"))
                self.transport.assert_called_once()
        self.assertEqual(self.log.since(0), [])

    def pipe(self, connect=None, send=None, receive=None, clock=None):
        """The real _pipe under the room's own call(), with only the native ipc calls replaced."""
        client = push_client.Client(self.log, self.store, "arc", "room1", self.path)
        handle = Mock()
        mocks = {"connect": Mock(side_effect=connect, return_value=handle), "send": Mock(side_effect=send),
                 "receive": Mock(side_effect=receive, return_value={"result": self.result})}
        patches = [patch.object(push_client.ipc, "sid", return_value="sid")]
        patches += [patch.object(push_client.ipc, name, mock) for name, mock in mocks.items()]
        if clock is not None:
            patches.append(patch.object(push_client.time, "monotonic", side_effect=clock))
        stack = contextlib.ExitStack()
        for p in patches:
            stack.enter_context(p)
        self.addCleanup(stack.close)
        return client, handle, mocks

    def test_a_push_that_fails_before_its_first_write_is_named_not_submitted_and_never_retried(self):
        def stage(name, winerror):
            return push_client.ipc.ConnectStageError(name, type("error", (Exception,), {"winerror": winerror})("private detail"))
        tail = "; nothing was sent; report before resubmit"
        cases = ((stage("wait", 231), "push not submitted: protected push client unreachable (connect stage wait, winerror 231)" + tail),
                 (stage("wait", 2), "push not submitted: protected push client unreachable (connect stage wait, winerror 2)" + tail),
                 (stage("owner", 5), "push not submitted: protected push client unreachable (connect stage owner, winerror 5)" + tail),
                 (push_client.policy.Refused("push pipe server identity mismatch"),
                  "push not submitted: push pipe server identity mismatch" + tail),
                 (push_client.policy.Refused("private detail"), "push not submitted: push connect refused" + tail))
        for error, expected in cases:
            with self.subTest(expected=expected):
                client, _, mocks = self.pipe(connect=error)
                with self.assertRaises(push_client.policy.Refused) as caught:
                    client.submit(self.request, self.actor)
                self.assertEqual(str(caught.exception), expected)
                mocks["connect"].assert_called_once()               # single try: no connect loop (orch 564516)
                mocks["send"].assert_not_called()

    def test_an_elapsed_deadline_before_the_connect_sends_nothing_and_is_named(self):
        reads = []
        def clock():                                        # submit's deadline and call's check at 0, then _pipe's check: expired
            reads.append(None)
            return 0.0 if len(reads) <= 2 else 11.0
        client, _, mocks = self.pipe(clock=clock)
        with self.assertRaises(push_client.policy.Refused) as caught:
            client.submit(self.request, self.actor)
        self.assertEqual(str(caught.exception),
                         "push not submitted: push submit deadline expired; nothing was sent; report before resubmit")
        mocks["connect"].assert_not_called()
        mocks["send"].assert_not_called()

    def test_a_push_that_fails_once_its_request_is_being_written_stays_ambiguous_with_one_send(self):
        for case in ({"send": OSError("private detail")},
                     {"receive": push_client.policy.Refused("push IPC bounded timeout or service stopped")},
                     {"receive": lambda *a, **k: {"error": "room authentication refused"}},     # reply text never classifies a push
                     {"receive": lambda *a, **k: {}}):
            with self.subTest(case=sorted(case)):
                client, handle, mocks = self.pipe(**case)
                with self.assertRaises(push_client.policy.Refused) as caught:
                    client.submit(self.request, self.actor)
                self.assertEqual(str(caught.exception), push_client.AMBIGUOUS)
                mocks["send"].assert_called_once()
                handle.Close.assert_called_once()

    def test_a_service_refusal_marked_unforwarded_with_a_listed_reason_is_definite_and_sent_once(self):
        for reason in sorted(push_client.PRE_FORWARD):
            with self.subTest(reason=reason):
                client, handle, mocks = self.pipe(receive=lambda *a, **k: {"error": reason, "unforwarded": True})
                with self.assertRaises(push_client.policy.Refused) as caught:
                    client.submit(self.request, self.actor)
                self.assertEqual(str(caught.exception), f"push refused before forwarding: {reason}; the broker never saw it; "
                                                        "fix the cause, then resubmit once")
                mocks["send"].assert_called_once()                  # no retry
                handle.Close.assert_called_once()

    def test_every_other_service_error_stays_ambiguous_even_with_a_marker(self):
        lost = "protected broker connection lost; no retry"             # a reply lost after admission comes back as this
        for reply in ({"error": lost},                                  # post-forward lost ack, no marker
                      {"error": lost, "unforwarded": True},             # marker with an unlisted reason
                      {"error": "room authentication refused", "unforwarded": 1},
                      {"error": "room authentication refused", "unforwarded": "true"},
                      {"error": "room authentication refused", "unforwarded": False},
                      {"error": "private detail", "unforwarded": True}):
            with self.subTest(reply=reply):
                client, handle, mocks = self.pipe(receive=lambda *a, **k: reply)
                with self.assertRaises(push_client.policy.Refused) as caught:
                    client.submit(self.request, self.actor)
                self.assertEqual(str(caught.exception), push_client.AMBIGUOUS)
                mocks["send"].assert_called_once()
                handle.Close.assert_called_once()

    def test_a_branch_request_travels_whole_and_its_ack_must_name_the_same_ref(self):
        branch = dict(self.request, ref="refs/heads/osprey", expect={"absent": True})
        sent = {}
        self.transport.side_effect = lambda message: sent.update(message["body"]) or dict(self.result, ref="refs/heads/osprey")
        self.assertEqual(self.client.submit(branch, self.actor)["ref"], "refs/heads/osprey")
        self.assertEqual(sent, branch)
        for bad in ({"ref": "refs/heads/other"}, {"ref": None}, {}):                  # another ref, a non-string, or none at all on a pending ack
            with self.subTest(bad=bad):
                result = {k: v for k, v in self.result.items()}
                result.update(bad)
                self.transport.side_effect = None
                self.transport.return_value = result
                with self.assertRaisesRegex(push_client.policy.Refused, "invalid durable push acknowledgment"):
                    self.client.submit(branch, self.actor)

    def test_a_head_read_travels_as_its_own_op_and_returns_one_of_three_answers(self):
        sent = []
        answers = [{"status": "head", "oid": "b" * 40}, {"status": "absent"}, {"status": "failed", "reason": "timeout"}]
        for answer in answers:
            with self.subTest(answer=answer):
                full = dict(answer, destination="o/r", ref="refs/heads/main")
                self.transport.side_effect = lambda message: sent.append(message) or full
                self.assertEqual(self.client.read_head({"owner": "O", "repo": "r"}, self.actor), full)
                self.assertEqual((sent[-1]["op"], sent[-1]["body"]), ("remote_head", {"owner": "o", "repo": "r", "ref": "refs/heads/main"}))

    def test_a_head_answer_that_is_not_one_of_the_three_or_names_another_target_is_refused(self):
        good = {"destination": "o/r", "ref": "refs/heads/main"}
        for bad in (None, {}, dict(good, status="pending"), dict(good, status="head"), dict(good, status="head", oid="x"),
                    dict(good, status="head", oid="b" * 40, destination="o/other"), dict(good, status="absent", ref="refs/heads/other"),
                    dict(good, status="failed"), dict(good, status="failed", reason=3)):
            with self.subTest(bad=bad):
                self.transport.return_value = bad
                with self.assertRaisesRegex(push_client.policy.Refused, "invalid remote head answer"):
                    self.client.read_head({"owner": "o", "repo": "r"}, self.actor)

    def test_a_malformed_head_request_never_reaches_the_transport_and_a_broker_refusal_stays_named(self):
        for bad in ({"owner": "o"}, {"owner": "o", "repo": "r", "ref": "refs/tags/v1"}, {"owner": "o", "repo": "r", "force": True}):
            with self.subTest(bad=bad), self.assertRaises(push_client.policy.Refused):
                self.client.read_head(bad, self.actor)
        self.transport.assert_not_called()
        self.transport.side_effect = push_client.policy.Refused("room is bound to a/b")
        with self.assertRaisesRegex(push_client.policy.Refused, "^room is bound to a/b$"):
            self.client.read_head({"owner": "o", "repo": "r"}, self.actor)

    def test_the_account_list_travels_as_its_own_op_with_an_empty_body_and_returns_label_and_owner_rows(self):
        sent = []
        rows = [{"label": "acct1", "owner": "acme-org"}, {"label": "acct2", "owner": "osprey"}]
        self.transport.side_effect = lambda message: sent.append(message) or {"accounts": rows}
        self.assertEqual(self.client.accounts(self.actor), rows)
        self.assertEqual((sent[-1]["op"], sent[-1]["body"]), ("accounts", {}))

    def test_an_account_answer_with_anything_beyond_label_and_owner_is_refused(self):
        row = {"label": "acct1", "owner": "o"}
        for bad in (None, {}, {"accounts": "x"}, {"accounts": [dict(row, fp="f" * 64)]}, {"accounts": [dict(row, key="C:\\k")]},
                    {"accounts": [{"label": "acct1"}]}, {"accounts": [dict(row, label="a b")]}, {"accounts": [dict(row, owner=3)]},
                    {"accounts": [row], "extra": 1}):
            with self.subTest(bad=bad):
                self.transport.return_value = bad
                with self.assertRaisesRegex(push_client.policy.Refused, "invalid accounts answer"):
                    self.client.accounts(self.actor)
        self.transport.return_value = {"accounts": []}
        self.assertEqual(self.client.accounts(self.actor), [])
        self.transport.side_effect = push_client.policy.Refused("account entry needs owner and key; re-run admin account")
        with self.assertRaisesRegex(push_client.policy.Refused, "^account entry needs owner and key"):
            self.client.accounts(self.actor)

    def test_a_main_request_still_accepts_an_ack_with_no_ref(self):
        self.assertEqual(self.client.submit(self.request, self.actor), self.result)             # a broker that predates the ref field

    def test_the_mirror_row_names_the_ref_and_expect_only_when_the_request_carried_them(self):
        """A Desk told to resubmit reads this row, so an expect:absent first push to an empty repo must survive it: a bare resubmit takes the
        broker's fetch of main and fails there (orch#348)."""
        head = {"head": "b" * 40}
        for tag, request in (("a", dict(self.request, ref="refs/heads/osprey", expect={"absent": True})), ("b", dict(self.request, expect={"absent": True})),
                             ("c", dict(self.request, expect=head)), ("d", self.request)):
            with self.subTest(request=request):
                self.client.record(dict(self.result, attempt_id=tag * 32), request=request, actor=self.actor)
                row = self.log.since(0)[-1]
                self.assertEqual(row["meta"]["request"], request)

    def test_ack_destination_and_oid_must_match_request(self):
        for field, bad in (("destination", "other/repo"), ("destination", None),
                           ("commit_oid", "b" * 40), ("commit_oid", None)):
            with self.subTest(field=field, bad=bad):
                result = dict(self.result)
                if bad is None:
                    result.pop(field)
                else:
                    result[field] = bad
                self.transport.return_value = result
                self.transport.reset_mock()
                with self.assertRaisesRegex(push_client.policy.Refused, "invalid.*ambiguous"):
                    self.client.submit(self.request, self.actor)
                self.transport.assert_called_once()
        self.assertEqual(self.log.since(0), [])

    def test_terminal_first_keeps_local_attestation_and_distinct_event(self):
        for status in ("accepted", "refused"):
            with self.subTest(status=status):
                terminal = dict(self.result, attempt_id=("b" if status == "accepted" else "c") * 32,
                                status=status, completed=True)
                mirror = self.client.record(terminal)
                local = self.client.receipt(terminal, request=self.request,
                                            actor=dict(self.actor, untrusted="omit"))
                self.assertNotEqual(local["room_receipt"], mirror)
                self.assertEqual(self.project(terminal)["room_receipt"], local["room_receipt"])
                self.assertEqual(self.client.record(terminal), mirror)
                event = self.log.get(int(local["room_receipt"].split(":")[1]))
                self.assertEqual(event["meta"]["request"], self.request)
                self.assertEqual(event["meta"]["actor"], self.actor)
                self.assertEqual(event["meta"]["actor_attestation"], "room")
                self.assertEqual(event["meta"]["result"], terminal)
                self.assertEqual(event["meta"]["push_submission"], terminal["attempt_id"])
        self.assertEqual(len(self.log.since(0)), 4)
        self.transport.assert_not_called()

    def test_sql_insert_failure_rolls_back_without_projection(self):
        self.log._conn.execute("CREATE TRIGGER fail_push BEFORE INSERT ON events "
                               "WHEN json_extract(NEW.meta_json,'$.event')='push_broker' "
                               "BEGIN SELECT RAISE(ABORT,'isolated insert failure'); END")
        result = self.client.submit(self.request, self.actor)
        with self.assertRaisesRegex(push_client.policy.Refused, "room receipt unavailable.*" + "a" * 32) as caught:
            self.project(result)
        self.assertNotIn("isolated insert failure", str(caught.exception))
        self.assertEqual(self.log.since(0), [])
        self.assertFalse(self.log._conn.in_transaction)
        self.assertEqual(self.log.pending, set())
        self.assertEqual(len(self.store.events), 0)
        self.transport.assert_called_once()

    def test_publication_failure_leaves_committed_pending_row_for_catch_up(self):
        result = self.client.submit(self.request, self.actor)
        with patch.object(self.store, "upsert_event", side_effect=RuntimeError("isolated publication failure")):
            with self.assertRaisesRegex(push_client.policy.Refused, "room receipt unavailable.*no retry") as caught:
                self.project(result)
        self.assertNotIn("isolated publication failure", str(caught.exception))
        self.assertEqual(len(self.log.since(0)), 1)
        self.assertEqual(len(self.log.pending), 1)
        self.assertEqual(len(self.store.events), 0)
        with self.assertRaisesRegex(push_client.policy.Refused, "room receipt unavailable"):
            self.project(result)
        self.assertEqual(len(self.log.since(0)), 1)
        self.assertEqual(db.catch_up(self.log, self.store), 1)
        self.assertEqual(self.log.pending, set())
        self.assertEqual(len(self.store.events), 1)
        self.assertEqual(self.project(result)["room_receipt"], "room:1")
        self.assertEqual(len(self.log.since(0)), 1)
        self.transport.assert_called_once()

    def test_publication_exception_is_bounded_without_fake_receipt(self):
        with patch.object(push_client.db, "publish", side_effect=RuntimeError("private publication detail")):
            with self.assertRaisesRegex(push_client.policy.Refused, "room receipt unavailable") as caught:
                self.project()
        self.assertNotIn("private publication detail", str(caught.exception))
        self.assertEqual(len(self.log.since(0)), 1)
        self.assertEqual(len(self.store.events), 0)
        self.transport.assert_not_called()

    def test_refusal_log_failure_remains_a_bounded_tool_error(self):
        room = mcp.Room(self.store, self.log, "arc")
        room.push_client = self.client
        ref = types.SimpleNamespace(generation=2, session_id="session", stopping=False, booting=False)
        room.occupancy = types.SimpleNamespace(ref=lambda c: ref, chair_lock=lambda c: threading.RLock())
        cfg = types.SimpleNamespace(roles_of=lambda c: ("DESK",), permissions_of=lambda c: ("git_push",))
        self.log._conn.execute("CREATE TRIGGER fail_all BEFORE INSERT ON events "
                               "BEGIN SELECT RAISE(ABORT,'private SQL failure'); END")
        with patch.object(mcp.roomconfig, "current", return_value=cfg):
            with self.assertRaisesRegex(mcp.ToolError, "room receipt unavailable.*room refusal log unavailable") as caught:
                room._push(occupancy.Principal("desk", 2), self.request)
        self.assertNotIn("private SQL failure", str(caught.exception))
        self.assertEqual(self.log.since(0), [])
        self.transport.assert_called_once()

    def test_real_push_projects_snapshot_after_lifecycle_change(self):
        room = mcp.Room(self.store, self.log, "arc")
        room.push_client = self.client
        ref = types.SimpleNamespace(generation=2, session_id="session", stopping=False, booting=False)
        held = [False]
        class Lock:
            def __enter__(self):
                held[0] = True

            def __exit__(self, *args):
                held[0] = False
        room.occupancy = types.SimpleNamespace(ref=lambda c: ref, chair_lock=lambda c: Lock())
        cfg = types.SimpleNamespace(roles_of=lambda c: ("DESK",), permissions_of=lambda c: ("git_push",))
        receipt = self.client.receipt
        def after_handoff(result, **kw):
            self.assertFalse(held[0])
            ref.generation, ref.session_id = 3, "replacement"
            return receipt(result, **kw)
        with patch.object(mcp.roomconfig, "current", return_value=cfg), \
             patch.object(self.client, "receipt", side_effect=after_handoff):
            result = room._push(occupancy.Principal("desk", 2), self.request)
        event = self.log.get(int(result["room_receipt"].split(":")[1]))
        self.assertEqual(event["meta"]["request"], self.request)
        self.assertEqual(event["meta"]["actor"], self.actor)
        self.assertEqual(event["meta"]["actor_attestation"], "room")
        self.assertEqual(result["status"], "pending")
        self.transport.assert_called_once()


class Registration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "client.json"
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.transport = Mock(return_value={"credential": "c" * 64})
        self.client = push_client.Client(self.log, Store(), "arc", "room1", self.path, self.transport)

    def test_register_writes_exactly_the_room_and_its_credential(self):
        self.client.register()
        self.assertEqual(json.loads(self.path.read_text()), {"room_id": "room1", "credential": "c" * 64})
        sent = self.transport.call_args.args[0]
        self.assertEqual((sent["op"], sent["room_id"], sent["credential"], sent["body"]), ("register", "room1", None, {}))
        self.assertFalse(self.path.with_suffix(".new").exists())
        self.assertEqual(self.client.config(), CREDENTIAL | {"credential": "c" * 64})

    def test_a_reply_without_a_credential_writes_nothing(self):
        for reply in ({}, {"credential": ""}, {"credential": 5}, None):
            with self.subTest(reply=reply):
                self.transport.return_value = reply
                with self.assertRaisesRegex(push_client.policy.Refused, "returned no credential"):
                    self.client.register()
                self.assertFalse(self.path.exists())

    def test_a_refused_registration_names_a_listed_reason_and_never_echoes_any_other_text(self):
        """P45-14: A registration stall said only "registration refused"; the fixed reasons now show, anything else stays generic."""
        for sent, shown in (("room already registered; admin reset-room required", "room already registered; reset needed"),
                            ("room not in registry", "room not in registry"), ("no room registry", "no room registry"),
                            ("C:\\secret\\path leaked", "reason not shown")):
            with self.subTest(sent=sent):
                self.transport.side_effect = push_client.policy.Refused(sent)
                with self.assertRaises(push_client.policy.Refused) as caught:
                    self.client.pass_()
                self.assertEqual(str(caught.exception), f"push broker registration refused ({shown}); delivery status unknown")
                self.assertTrue(caught.exception.unreachable)
                self.assertFalse(self.path.exists())

    def test_a_leftover_temporary_stops_registration_without_writing_a_credential(self):
        self.path.with_suffix(".new").write_text("stale")
        with self.assertRaises(FileExistsError):
            self.client.register()
        self.assertFalse(self.path.exists())


class PollErrors(unittest.TestCase):
    SENTINEL = "https://invalid.example/credential_sentinel_do_not_echo"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "client.json"
        self.path.write_text(json.dumps(CREDENTIAL))
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.transport = Mock(return_value={"events": [], "phone_error": None})
        self.client = push_client.Client(self.log, self.store, "arc", "room1", self.path, self.transport)

    def poll_once(self):
        from room.__main__ import poller
        stop = threading.Event()
        def once():
            try:
                self.client.pass_()
            finally:
                stop.set()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            poller("push_broker", 0.01, once, self.store, stop)
        self.assertNotIn(self.SENTINEL, stderr.getvalue())
        return self.store.state()["errors"].get("push_broker", {}).get("detail")

    @staticmethod
    def mirror(stage, reason):
        return f"Refused: push broker mirror unavailable ({stage}: {reason}); delivery status unknown"

    def test_phone_failure_persists_then_healthy_pass_clears(self):
        self.transport.return_value = {"events": [], "phone_error": self.SENTINEL}
        for _ in range(2):
            self.assertEqual(self.poll_once(), "Refused: push broker phone mirror unavailable; phone delivery status unknown")
        self.assertEqual(self.transport.call_count, 2)
        self.transport.return_value = {"events": [], "phone_error": None}
        self.assertIsNone(self.poll_once())
        self.assertEqual(self.transport.call_count, 3)

    def test_known_prompt_edit_failure_preserves_decision_then_clears(self):
        known = "approval message edit failed; the decision stands"
        self.transport.return_value = {"events": [], "phone_error": known}
        self.assertEqual(self.poll_once(), "Refused: push broker approval message edit failed; the decision stands")
        self.transport.return_value = {"events": [], "phone_error": known + self.SENTINEL}
        self.assertEqual(self.poll_once(), "Refused: push broker phone mirror unavailable; phone delivery status unknown")
        self.transport.return_value = {"events": [], "phone_error": None}
        self.assertIsNone(self.poll_once())

    def test_poll_failures_persist_and_never_echo_transport_or_config_text(self):
        for error, reason in ((push_client.policy.Refused(self.SENTINEL), "refused"),
                              (OSError(self.SENTINEL), "client service unreachable [pipe io OSError]")):
            with self.subTest(error=type(error).__name__):
                self.transport.side_effect = error
                for _ in range(2):
                    self.assertEqual(self.poll_once(), self.mirror("poll", reason))
                self.transport.side_effect = None
                self.assertIsNone(self.poll_once())
        for result in ({}, {"events": [{"body": self.SENTINEL}]}):
            with self.subTest(result=result):
                self.transport.return_value = result
                self.assertEqual(self.poll_once(), self.mirror("decode", "bad data"))
                self.transport.return_value = {"events": [], "phone_error": None}
                self.assertIsNone(self.poll_once())
        self.path.write_text(self.SENTINEL)
        calls = self.transport.call_count
        self.assertEqual(self.poll_once(), self.mirror("poll", "enrollment unreadable"))
        self.assertEqual(self.transport.call_count, calls)

    def test_an_enrolled_poll_or_ack_names_the_connect_stage_and_code_or_the_io_class_and_nothing_else(self):
        denied = type("error", (Exception,), {"winerror": 5})(5, self.SENTINEL)
        busy = type("error", (Exception,), {"winerror": 231})()
        for error, detail in ((push_client.PipeConnectError(push_client.ipc.ConnectStageError("open", denied)), "connect stage open, winerror 5"),
                              (push_client.PipeConnectError(push_client.ipc.ConnectStageError("wait", busy)), "connect stage wait, winerror 231"),
                              (push_client.PipeConnectError(ValueError(self.SENTINEL)), "connect stage unknown, winerror None"),
                              (push_client.PipeConnectError(push_client.ipc.ConnectStageError(self.SENTINEL, denied)), "connect stage unknown, winerror 5"),
                              (BrokenPipeError(self.SENTINEL), "pipe io BrokenPipeError")):
            with self.subTest(detail=detail):
                self.transport.side_effect = error
                self.assertEqual(self.poll_once(), self.mirror("poll", f"client service unreachable [{detail}]"))
        queued = {"events": [{"id": 3, "body": json.dumps({"attempt_id": "a" * 32, "room_id": "room1", "status": "accepted"})}]}
        self.transport.side_effect = [queued, OSError(self.SENTINEL)]                 # the ack fails: named at stage ack
        self.assertEqual(self.poll_once(), self.mirror("ack", "client service unreachable [pipe io OSError]"))

    def test_first_contact_registers_then_polls_and_a_failure_is_visible_only_when_refused(self):
        self.path.unlink()
        def transport(message):
            if message["op"] == "register":
                return {"credential": "c" * 64}
            self.assertEqual(message["credential"], "c" * 64)
            return {"events": [], "phone_error": None}
        self.client.transport = Mock(side_effect=transport)
        self.assertIsNone(self.poll_once())
        self.assertEqual([c.args[0]["op"] for c in self.client.transport.call_args_list], ["register", "poll"])
        self.assertEqual(json.loads(self.path.read_text())["credential"], "c" * 64)
        self.path.unlink()
        self.client.transport = Mock(side_effect=push_client.policy.Refused(self.SENTINEL))
        self.assertEqual(self.poll_once(), "Refused: push broker registration refused (reason not shown); delivery status unknown")
        self.assertFalse(self.path.exists())
        for winerror in push_client.QUIET_PIPE_ERRORS:  # pipe absent or busy: silent, retried
            with self.subTest(winerror=winerror):
                cause = OSError(); cause.winerror = winerror
                self.client.transport = Mock(side_effect=push_client.PipeConnectError(cause))
                self.assertIsNone(self.poll_once())
                self.assertFalse(self.path.exists())

    def test_any_other_registration_failure_is_visible_and_names_only_class_and_code(self):
        self.path.unlink()
        denied = type("error", (Exception,), {"winerror": 5})(5, "CreateFile", self.SENTINEL)
        for error, expected in ((push_client.PipeConnectError(denied), "push client pipe connect failed (winerror 5)"),
                                (push_client.PipeConnectError(ValueError(self.SENTINEL)), "push client pipe connect failed (winerror None)"),
                                (OSError(self.SENTINEL), "push broker registration failed (OSError)")):
            with self.subTest(error=type(error).__name__):
                self.client.transport = Mock(side_effect=error)
                self.assertEqual(self.poll_once(), f"Refused: {expected}; delivery status unknown")
                self.assertFalse(self.path.exists())

    def test_a_named_connect_stage_reaches_the_log_line_and_nothing_else_of_the_cause(self):
        self.path.unlink()
        cause = push_client.ipc.ConnectStageError("owner", type("error", (Exception,), {"winerror": 5})(5, self.SENTINEL))
        self.client.transport = Mock(side_effect=push_client.PipeConnectError(cause))
        self.assertEqual(self.poll_once(), "Refused: push client pipe connect failed (stage owner, winerror 5); delivery status unknown")
        self.assertFalse(self.path.exists())
        for quiet in push_client.QUIET_PIPE_ERRORS:       # a quiet code stays quiet whatever stage carries it
            cause = push_client.ipc.ConnectStageError("wait", type("error", (Exception,), {"winerror": quiet})())
            self.client.transport = Mock(side_effect=push_client.PipeConnectError(cause))
            self.assertIsNone(self.poll_once())

    def test_the_pipe_wraps_a_native_connect_failure_and_lets_a_refusal_through(self):
        message = {"deadline": time.monotonic() + 10}
        cause = OSError(self.SENTINEL); cause.winerror = 5
        with patch.object(push_client.ipc, "sid", return_value="S-1-5-80-1"):
            with patch.object(push_client.ipc, "connect", side_effect=cause):
                with self.assertRaises(push_client.PipeConnectError) as raised:
                    self.client._pipe(message)
            self.assertEqual(raised.exception.winerror, 5)
            self.assertNotIn(self.SENTINEL, str(raised.exception))
            with patch.object(push_client.ipc, "connect", side_effect=push_client.policy.Refused("push pipe server identity mismatch")):
                with self.assertRaisesRegex(push_client.policy.Refused, "identity mismatch"):
                    self.client._pipe(message)

    def test_the_error_names_the_stage_and_only_a_listed_reason(self):
        refusal = push_client.policy.Refused
        # The broker client service raises this text (pushbroker/service.py forward); a map key that differs from it never matches.
        self.assertIn("protected broker connection lost; no retry", push_client.MIRROR_REASONS)
        for text, reason in push_client.MIRROR_REASONS.items():
            with self.subTest(reason=reason):
                self.transport.side_effect = refusal(text)
                self.assertEqual(self.poll_once(), self.mirror("poll", reason))
        self.transport.side_effect = refusal("room not enrolled for client; " + self.SENTINEL)
        self.assertEqual(self.poll_once(), self.mirror("poll", "refused"))
        other = {"attempt_id": "c" * 32, "room_id": "other", "status": "refused"}
        self.transport.side_effect = None
        self.transport.return_value = {"events": [{"id": 1, "body": json.dumps(other)}], "phone_error": None}
        self.assertEqual(self.poll_once(), self.mirror("record", "wrong room"))
        mine = dict(other, room_id="room1")
        self.transport.return_value = {"events": [{"id": 1, "body": json.dumps(mine)}], "phone_error": None}
        self.transport.side_effect = [self.transport.return_value, refusal("room not in registry")]
        self.assertEqual(self.poll_once(), self.mirror("ack", "room not in registry"))

    def test_projection_ack_failure_and_phone_error_preserve_replay_dedupe(self):
        result = {"attempt_id": "b" * 32, "room_id": "room1", "status": "refused", "reason": "expired"}
        queued = [{"id": 4, "body": json.dumps(result)}]
        mode = ["lost"]
        calls = []
        def transport(message):
            calls.append(message["op"])
            if message["op"] == "poll":
                return {"events": list(queued), "phone_error": self.SENTINEL if mode[0] == "phone" else None}
            self.assertEqual(message["op"], "ack")
            self.assertEqual(message["body"], {"event_id": 4, "receipt": "room:1"})
            if mode[0] == "lost":
                raise push_client.policy.Refused(self.SENTINEL)
            if mode[0] == "wrong":
                return {"acked": 5}
            queued.clear()
            return {"acked": 4}
        self.client.transport = transport
        for state in ("lost", "wrong", "phone"):
            mode[0] = state
            detail = self.poll_once()
            self.assertIn("phone mirror unavailable" if state == "phone" else "broker mirror unavailable", detail)
            self.assertEqual(len(self.log.since(0)), 1)
            self.assertEqual(len(queued), 0 if state == "phone" else 1)
        mode[0] = "healthy"
        self.assertIsNone(self.poll_once())
        self.assertEqual(len(self.log.since(0)), 1)
        self.assertEqual(calls, ["poll", "ack"] * 3 + ["poll"])

    def test_pipe_fixed_poll_refusal_closes_handle_without_resend(self):
        handle = Mock()
        with patch.object(push_client.ipc, "sid", return_value="sid"), \
             patch.object(push_client.ipc, "connect", return_value=handle) as connect, \
             patch.object(push_client.ipc, "send") as send, \
             patch.object(push_client.ipc, "receive", return_value={"error": "room not enrolled for client"}):
            with self.assertRaisesRegex(push_client.policy.Refused, "^room not enrolled for client$"):
                self.client._pipe({"op": "poll", "deadline": push_client.time.monotonic() + 10})
        connect.assert_called_once()
        send.assert_called_once()
        handle.Close.assert_called_once()


class IdleMirror(unittest.TestCase):
    """A room that never used the broker raises no error for an unreachable one; every other failure stays loud (P21-71)."""
    SENTINEL = "https://invalid.example/credential_sentinel_do_not_echo"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "client.json"
        self.path.write_text(json.dumps(CREDENTIAL))
        self.log = db.Log(pathlib.Path(self.tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.transport = Mock(return_value={"events": [], "phone_error": None})
        self.client = push_client.Client(self.log, self.store, "arc", "room1", self.path, self.transport)
        self.mine = {"attempt_id": "c" * 32, "room_id": "room1", "status": "refused"}

    def mirror(self):
        try:
            self.client.mirror()
        except push_client.policy.Refused as error:
            return str(error)

    def test_an_unreachable_broker_is_quiet_while_the_room_is_idle(self):
        for winerror in (2, 231):                                       # absent or busy: the poll never left the room
            with self.subTest(winerror=winerror):
                cause = push_client.ipc.ConnectStageError("wait", type("error", (Exception,), {"winerror": winerror})())
                self.transport.side_effect = push_client.PipeConnectError(cause)
                self.assertIsNone(self.mirror())
        self.transport.side_effect = None
        self.assertIs(self.client.active, False)
        self.transport.return_value = {"phone_error": None}            # no events field at all: still the poll stage
        self.assertIsNone(self.mirror())

    def test_a_reached_client_that_refuses_the_poll_is_loud_while_idle(self):
        for error, label in ((push_client.policy.Refused("room authentication refused"), "room auth refused"),
                             (push_client.policy.Refused(self.SENTINEL), "refused"),     # unmarked: never assumed unreachable
                             (OSError(self.SENTINEL), "client service unreachable [pipe io OSError]")):
            with self.subTest(label=label):
                self.transport.side_effect = error
                self.assertEqual(self.mirror(), f"push broker mirror unavailable (poll: {label}); delivery status unknown")
        self.assertTrue(self.client.idle())                             # loud, and the room is still idle

    def test_idle_quiet_follows_the_real_pipe_phase_not_the_reply_text(self):
        client = push_client.Client(self.log, self.store, "arc", "room1", self.path)
        cause = push_client.ipc.ConnectStageError("wait", type("error", (Exception,), {"winerror": 2})())
        with patch.object(push_client.ipc, "sid", return_value="sid"), \
             patch.object(push_client.ipc, "connect", side_effect=cause), patch.object(push_client.ipc, "send") as send:
            self.assertIsNone(client.mirror())
        send.assert_not_called()
        with patch.object(push_client.ipc, "sid", return_value="sid"), \
             patch.object(push_client.ipc, "connect", return_value=Mock()), patch.object(push_client.ipc, "send"), \
             patch.object(push_client.ipc, "receive", return_value={"error": "room authentication refused"}):
            with self.assertRaisesRegex(push_client.policy.Refused, r"^push broker mirror unavailable \(poll: room auth refused\)"):
                client.mirror()
        self.assertTrue(client.idle())

    def test_a_refused_registration_is_quiet_while_the_room_is_idle(self):
        self.path.unlink()
        self.transport.side_effect = push_client.policy.Refused(self.SENTINEL)
        self.assertIsNone(self.mirror())

    def test_a_first_event_that_fails_to_decode_or_record_is_loud(self):
        for event in ({"id": 1, "body": "{not json"}, {"id": 1, "body": json.dumps({"attempt_id": "short", "room_id": "room1"})}):
            with self.subTest(event=event):
                self.client.active = None
                self.transport.return_value = {"events": [event], "phone_error": None}
                self.assertIn("mirror unavailable", self.mirror())
                self.assertIs(self.client.active, True)

    def test_a_malformed_events_field_is_loud(self):
        self.transport.return_value = {"events": [{"id": 1}], "phone_error": None}     # an event with no body
        self.assertIn("(decode: bad data)", self.mirror())

    def test_an_events_field_that_is_not_a_list_is_loud_and_an_empty_list_is_quiet(self):
        for events in ({}, "", None, 0):
            with self.subTest(events=events):
                self.transport.return_value = {"events": events, "phone_error": None}
                self.assertEqual(self.mirror(), "push broker mirror unavailable (decode: bad data); delivery status unknown")
        self.transport.return_value = {"events": [], "phone_error": None}
        self.assertIsNone(self.mirror())

    def test_a_failed_ack_and_a_phone_error_are_loud_while_idle(self):
        self.transport.side_effect = [{"events": [{"id": 4, "body": json.dumps(self.mine)}]}, push_client.policy.Refused(self.SENTINEL)]
        self.assertIn("(ack: refused)", self.mirror())
        self.client.active = None
        self.transport.side_effect = None
        self.transport.return_value = {"events": [], "phone_error": self.SENTINEL}
        self.assertIn("phone mirror unavailable", self.mirror())

    def test_a_submit_then_an_unreachable_broker_is_loud(self):
        self.transport.side_effect = push_client.policy.Refused(self.SENTINEL)
        with self.assertRaises(push_client.policy.Refused):
            self.client.submit(REQUEST, {})
        self.assertIn("(poll: refused)", self.mirror())

    def test_a_recorded_push_makes_the_room_active(self):
        self.client.record(self.mine)
        self.transport.side_effect = push_client.policy.Refused(self.SENTINEL)
        self.assertIn("(poll: refused)", self.mirror())

    def test_history_seeds_the_room_as_active_and_a_failed_read_is_never_idle(self):
        self.client.record(self.mine)
        fresh = push_client.Client(self.log, self.store, "arc", "room1", self.path, self.transport)
        self.assertFalse(fresh.idle())                                # an event already in the log
        broken = push_client.Client(Mock(transact=Mock(side_effect=RuntimeError("db"))), self.store, "arc", "room1", self.path, self.transport)
        self.assertFalse(broken.idle())
        self.transport.side_effect = push_client.policy.Refused(self.SENTINEL)
        with self.assertRaises(push_client.policy.Refused):
            broken.mirror()


REQUEST_ID, OID40 = "c" * 32, "a" * 40


def control(**over):
    out = {"room_id": "r1", "broker_now": 1000.0, "grant": None,
           "pending": [{"request_id": REQUEST_ID, "destination": "acme-org/repo", "commit_oid": OID40, "expires_utc": 2800.0}]}
    out.update(over)
    return out


class ControlCache(unittest.TestCase):
    """P36-26 C: the broker's per-room control snapshot, cached by the client; a bad snapshot is a named state and never breaks the mirror."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = pathlib.Path(self.tmp.name) / "client.json"
        path.write_text(json.dumps({"room_id": "r1", "credential": "isolated"}))
        self.answer = {"events": [], "phone_error": None, "control": control()}
        self.wall, self.mono = [5000.0], [5000.0]
        self.path = path
        self.client = push_client.Client(None, None, "arc", "r1", path, lambda message: self.answer)
        self.client.wall = lambda: self.wall[0]
        self.client.mono = lambda: self.mono[0]

    def test_nothing_read_yet_is_unavailable_with_a_reason_and_no_data(self):
        view = self.client.control_view()
        self.assertEqual((view["state"], view["data"], view["age_s"]), ("unavailable", None, None))
        self.assertTrue(view["reason"])

    def test_a_good_snapshot_is_observed_with_its_receive_age_and_only_the_fixed_fields(self):
        self.client.pass_()
        self.mono[0] += 7
        self.wall[0] += 100_000                                  # a wall-clock step moves no snapshot age: the interval is the monotonic clock's
        view = self.client.control_view()
        self.assertEqual((view["state"], view["reason"], view["age_s"]), ("observed", None, 7.0))
        self.assertEqual(view["data"], control())
        self.answer["control"] = control(grant={"destination": "acme-org/repo", "approved_utc": 900.0, "expires_utc": 87300.0}, pending=[])
        self.client.pass_()
        self.assertEqual(self.client.control_view()["data"]["grant"]["expires_utc"], 87300.0)

    def test_a_missing_key_is_an_older_broker_and_caches_nothing(self):
        self.client.pass_()
        del self.answer["control"]
        self.client.pass_()
        view = self.client.control_view()
        self.assertEqual((view["state"], view["data"]), ("unavailable", None))
        self.assertIn("older broker", view["reason"])

    def test_a_malformed_extra_keyed_wrong_room_or_oversize_snapshot_is_refused_whole_and_keeps_only_the_last_good_one_as_stale(self):
        self.client.pass_()
        good = self.client.control_view()["data"]
        bad = [control(room_id="r2"), control(extra=1), {"room_id": "r1"}, control(broker_now="x"), control(broker_now=True),
               control(grant={"destination": "acme-org/repo"}), control(grant={"destination": 5, "approved_utc": 1, "expires_utc": 2}),
               control(pending="x"), control(pending=[{"request_id": "nope"}]),
               control(pending=[dict(control()["pending"][0], commit_oid="zz")]), control(pending=[dict(control()["pending"][0], extra=1)]),
               control(pending=[control()["pending"][0]] * 6), None, [], "text"]
        for raw in bad:
            with self.subTest(raw=str(raw)[:60]):
                self.answer["control"] = raw
                self.client.pass_()                                                  # never raises: the event mirror goes on
                view = self.client.control_view()
                self.assertEqual((view["state"], view["data"]), ("last-observed", good))
                self.assertTrue(view["reason"])

    def test_the_brokers_own_unavailable_value_and_a_failed_poll_keep_the_last_good_snapshot_as_stale_never_as_live(self):
        self.client.pass_()
        self.answer["control"] = {"unavailable": "broker control snapshot failed"}
        self.client.pass_()
        self.assertEqual(self.client.control_view()["state"], "last-observed")
        self.client.pass_()
        self.answer["control"] = control()
        self.client.pass_()
        self.assertEqual(self.client.control_view()["state"], "observed")
        self.client.transport = Mock(side_effect=push_client.policy.Refused("protected broker connection lost; no retry"))
        with self.assertRaises(push_client.policy.Refused):
            self.client.pass_()
        self.mono[0] += 30
        view = self.client.control_view()
        self.assertEqual((view["state"], view["age_s"]), ("last-observed", 30.0))
        self.assertIn("control read failed or was refused", view["reason"])        # a plain refusal never proves the broker was unreachable

    def test_only_an_unsent_poll_says_unreachable_and_no_raw_error_text_is_echoed(self):
        self.client.pass_()
        for unsent, wanted in ((True, "could not be reached"), (False, "control read failed or was refused")):
            with self.subTest(unsent=unsent):
                error = push_client.policy.Refused("zz-raw-refusal-text")
                error.unsent = unsent
                self.client.transport = Mock(side_effect=error)
                with self.assertRaises(push_client.policy.Refused):
                    self.client.pass_()
                reason = self.client.control_view()["reason"]
                self.assertIn(wanted, reason)
                self.assertNotIn("zz-", reason)

    def test_a_failed_registration_marks_a_good_snapshot_stale_and_a_good_poll_after_it_restores_observed(self):
        self.client.pass_()
        self.assertEqual(self.client.control_view()["state"], "observed")
        self.path.unlink()
        with self.assertRaises(push_client.policy.Refused):                    # the answer carries no credential: registration is refused
            self.client.pass_()
        view = self.client.control_view()
        self.assertEqual((view["state"], view["data"]), ("last-observed", control()))
        self.assertIn("registration not confirmed", view["reason"])
        self.answer["credential"] = "isolated"                                 # registration now succeeds and the same pass polls
        self.client.pass_()
        self.assertEqual((self.client.control_view()["state"], self.client.control_view()["reason"]), ("observed", None))

    def test_destinations_and_commit_ids_are_accepted_and_refused_exactly_as_the_broker_does(self):
        def projected(**row):
            return push_client.control_projection(control(pending=[dict(control()["pending"][0], **row)]), "r1") is not None

        def broker_accepts_destination(value):
            try:
                push_client.policy.destination(*value.split("/"))
            except (push_client.policy.Refused, TypeError):
                return False
            return True

        def broker_accepts_oid(value):
            try:
                push_client.policy.oid(value)
            except push_client.policy.Refused:
                return False
            return True
        accepted = ("_a/b", "a-b/c.d", "A/B", "acme-org/repo")
        refused = ("./r", "../r", "o/.", "o/..", "o/r/x", "o", "o r/x", "/r", "o/", "")
        for value in accepted + refused:
            with self.subTest(destination=value):
                self.assertEqual((broker_accepts_destination(value), projected(destination=value)), (value in accepted,) * 2)
        good_oids, bad_oids = ("0123456789abcdef" * 2 + "01234567", "a" * 40), ("0" * 40, "a" * 39, "a" * 41, "a" * 64, "A" * 40, 5)
        for value in good_oids + bad_oids:
            with self.subTest(oid=value):
                self.assertEqual((broker_accepts_oid(value), projected(commit_oid=value)), (value in good_oids,) * 2)
        self.assertFalse(projected(destination=5))                             # a non-string is refused, not raised

    def test_a_snapshot_never_blocks_the_event_phone_error_check(self):
        self.answer["control"] = control(room_id="r2")
        self.answer["phone_error"] = "approval message edit failed; the decision stands"
        with self.assertRaisesRegex(push_client.policy.Refused, "edit failed"):
            self.client.pass_()
        self.assertEqual(self.client.control_view()["state"], "unavailable")


class BundleRetentionMirror(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.log = db.Log(self.root / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        path = self.root / "client.json"
        path.write_text(json.dumps(CREDENTIAL))
        self.events, self.acks = [], []
        self.phone_error = None
        def transport(message):
            if message["op"] == "poll":
                return {"events": self.events, "phone_error": self.phone_error}
            if message["op"] == "ack":
                self.acks.append(message["body"]["event_id"])
                return {"acked": message["body"]["event_id"]}
            self.fail("unexpected transport operation")
        self.client = push_client.Client(self.log, self.store, "arc", "room1", path, transport,
                                         workspace=self.root)

    def terminal(self):
        result = {"room_id": "room1", "attempt_id": "a" * 32, "commit_oid": OID,
                  "destination": "o/r", "status": "accepted", "completed": True}
        self.events[:] = [{"id": "outbox", "body": json.dumps(result)}]

    def test_first_successful_poll_really_prunes_and_publishes_measured_receipt(self):
        folder = self.root / "_scratch" / "push-bundles" / "r"
        folder.mkdir(parents=True)
        old = time.time() - 172800
        for n in range(1, 6):
            path = folder / (f"{n:040x}" + ".bundle")
            path.write_bytes(b"x" * n)
            os.utime(path, (old + n, old + n))
        self.client.pass_()
        [event] = self.log.since(0)
        self.assertEqual(event["meta"]["event"], "push_bundle_retention")
        [report] = event["meta"]["reports"]
        self.assertEqual((report["before_count"], report["after_count"], report["before_bytes"], report["after_bytes"]),
                         (5, 3, 15, 12))
        self.assertEqual(len(list(folder.iterdir())), 3)

    def test_terminal_mirror_sweeps_after_ack_but_idle_polls_do_not_repeat_startup(self):
        with patch.object(push_client.push_bundle, "prune", return_value=[]) as prune:
            self.client.pass_()
            self.client.pass_()
            prune.assert_called_once_with(self.root)
            self.terminal()
            prune.side_effect = lambda workspace: self.assertEqual(self.acks, ["outbox"]) or []
            self.client.pass_()
            self.assertEqual(prune.call_count, 2)
            self.events.clear()
            self.client.pass_()
            self.assertEqual(prune.call_count, 2)

    def test_no_workspace_and_failed_mirror_do_not_touch_bundles(self):
        with patch.object(push_client.push_bundle, "prune") as prune:
            self.client.workspace = None
            self.client.pass_()
            prune.assert_not_called()
            self.client.workspace = self.root
            self.terminal()
            with patch.object(self.client, "record", side_effect=push_client.policy.Refused("fixture")):
                with self.assertRaisesRegex(push_client.policy.Refused, "mirror unavailable"):
                    self.client.pass_()
            prune.assert_not_called()

    def test_cleanup_error_is_fixed_and_leaves_terminal_push_recorded_and_acked(self):
        self.client._bundles_swept = True
        self.terminal()
        with patch.object(push_client.push_bundle, "prune", side_effect=OSError("private fixture path")):
            self.client.pass_()
        self.assertEqual(self.store.errors["push_bundle_retention"]["detail"],
                         "push bundle retention failed; cleanup unverified")
        self.assertEqual(self.acks, ["outbox"])
        [event] = self.log.since(0)
        self.assertEqual(event["meta"]["result"]["status"], "accepted")
        self.assertTrue(event["meta"]["result"]["completed"])

    def test_cleanup_and_receipt_failures_never_mask_the_phone_error(self):
        self.client._bundles_swept = True
        self.phone_error = "approval message edit failed; the decision stands"
        self.terminal()
        for fault in ("prune", "receipt"):
            with self.subTest(fault=fault):
                prune = (patch.object(push_client.push_bundle, "prune", side_effect=OSError("private fixture path"))
                         if fault == "prune" else patch.object(push_client.push_bundle, "prune", return_value=[{"error": None, "failed": 0}]))
                record = (contextlib.nullcontext() if fault == "prune" else
                          patch.object(push_client.db, "record", side_effect=OSError("private fixture path")))
                with prune, record, self.assertRaisesRegex(push_client.policy.Refused,
                                                          "^push broker approval message edit failed; the decision stands$"):
                    self.client.pass_()
                self.assertEqual(self.store.errors["push_bundle_retention"]["detail"],
                                 "push bundle retention failed; cleanup unverified")
        self.assertEqual(self.acks, ["outbox", "outbox"])
        [event] = self.log.since(0)
        self.assertTrue(event["meta"]["result"]["completed"])

    def test_idle_poll_keeps_cleanup_warning_and_real_success_clears_only_its_key(self):
        self.client._bundles_swept = True
        self.store.set_error("another", "keep")
        self.terminal()
        with patch.object(push_client.push_bundle, "prune", return_value=[{"failed": 1, "error": None}]) as prune:
            self.client.pass_()
            self.events.clear()
            self.client.pass_()
            prune.assert_called_once_with(self.root)
            self.assertEqual(self.store.errors["push_bundle_retention"]["detail"],
                             "push bundle retention incomplete; see cleanup receipt")
            self.terminal()
            prune.return_value = []
            self.client.pass_()
        self.assertNotIn("push_bundle_retention", self.store.errors)
        self.assertEqual(self.store.errors["another"]["detail"], "keep")


if __name__ == "__main__":
    unittest.main()
