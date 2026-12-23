"""Broker fetch boundaries with local fixtures and injected transport; never network or real credentials."""
import copy
import hashlib
import json
import pathlib
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from pushbroker import fetch, git, ipc, policy, service
from room import push_client
from room.tests import test_push_service as fixtures

OID = "a" * 40
ROWS = [{"ref": "refs/heads/main", "oid": OID}, {"ref": "refs/heads/feature", "oid": "b" * 40}]


def stream(root, data=b"fixture"):
    source = root / "input.bundle"
    source.write_bytes(data)
    info = dict(kind="start", destination="owner/repo", workspace_id=[1, 2], scope="c" * 64,
                ref_count=len(ROWS), bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    return list(fetch.frames(info, ROWS, source))


class Frames(unittest.TestCase):
    def test_advertised_uses_exact_git_delimiters_and_cannot_forge_unicode_rows(self):
        for separator in (" ", "\t"):
            valid = OID + separator + "refs/heads/main\n"
            self.assertEqual(fetch.advertised(valid, separator), [{"oid": OID, "ref": "refs/heads/main"}])
            for boundary in ("\u2028", "\u2029", "\x85"):
                forged = OID + separator + "refs/heads/x" + boundary + "b" * 40 + "\u00a0refs/heads/y\n"
                with self.subTest(separator=separator, boundary=boundary), self.assertRaises(policy.Refused):
                    fetch.advertised(forged, separator)
            for whitespace in ("\u00a0", "\u3000"):
                with self.assertRaises(policy.Refused):
                    fetch.advertised(OID + whitespace + "refs/heads/main\n", separator)
        self.assertEqual(fetch.advertised(""), [])

    def test_multichunk_roundtrip_and_every_frame_fits_the_existing_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            frames = stream(root, b"x" * (fetch.CHUNK * 2 + 9))
            self.assertTrue(all(len(json.dumps(row).encode()) <= ipc.MAX_FRAME for row in frames))
            info, rows = fetch.receive(iter(frames).__next__, root / "received", [1, 2])
            self.assertEqual(rows, ROWS)
            self.assertEqual((root / "received").read_bytes(), b"x" * (fetch.CHUNK * 2 + 9))
            self.assertEqual(info["destination"], "owner/repo")

    def test_corruption_truncation_order_identity_size_and_inventory_fail_whole(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            original = stream(root)
            variants = []
            for index, key, value in ((0, "workspace_id", [1, 9]), (0, "bytes", fetch.MAX_BUNDLE + 1),
                                      (0, "ref_count", fetch.MAX_HEADS + 1), (0, "destination", "../repo"),
                                      (1, "ref", "refs/tags/x"), (2, "ref", "refs/heads/main"),
                                      (3, "seq", 1), (3, "data", "!"), (-1, "sha256", "f" * 64),
                                      (-1, "manifest", "f" * 64)):
                rows = copy.deepcopy(original)
                rows[index][key] = value
                variants.append(rows)
            variants.append(original[:-1])
            for index, rows in enumerate(variants):
                with self.subTest(index=index), self.assertRaises((policy.Refused, StopIteration)):
                    fetch.receive(iter(rows).__next__, root / ("out" + str(index)), [1, 2])

    def test_empty_stream_and_unsupported_heads_are_explicit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            info = dict(kind="start", destination="owner/repo", workspace_id=[1, 2], scope="c" * 64,
                        ref_count=0, bytes=0, sha256=hashlib.sha256(b"").hexdigest())
            self.assertEqual(fetch.receive(iter(fetch.frames(info, [], None)).__next__, root / "empty", [1, 2])[1], [])
        for ref in ("refs/heads/HEAD", "refs/heads/a..b", "refs/heads/" + "a" * 65, "refs/tags/x"):
            with self.subTest(ref=ref), self.assertRaises(policy.Refused):
                fetch.heads([{"ref": ref, "oid": OID}])


class Scope(fixtures.Fixture):
    def test_cleanup_oserror_keeps_one_fetched_result_and_preserves_an_original_refusal(self):
        self.approve()
        def command(stage, args, deadline, account=None):
            if args[0] == "ls-remote":
                return OID + "\trefs/heads/main\n"
            if args[0] == "for-each-ref":
                return OID + " refs/heads/main\n"
            if args[0] == "cat-file":
                return "commit\n"
            if args[0] == "bundle":
                pathlib.Path(args[3]).write_bytes(b"fixture")
            return ""
        self.engine.command.side_effect = command
        seen = []
        with patch.object(fetch.shutil, "rmtree", side_effect=OSError("fixture sharing violation")):
            self.broker.fetch("r1", {"workspace_id": [1, 11]}, {}, time.monotonic() + 20, seen.append)
        self.assertEqual(seen[-1]["kind"], "end")
        self.assertEqual([row["status"] for row in self.db.db.execute("SELECT status FROM reads")], ["fetched"])
        self.engine.command.side_effect = policy.Refused("fixture original refusal")
        with patch.object(fetch.shutil, "rmtree", side_effect=OSError("fixture sharing violation")), \
             self.assertRaisesRegex(policy.Refused, "^fixture original refusal$"):
            self.broker.fetch("r1", {"workspace_id": [1, 11]}, {}, time.monotonic() + 20, Mock())
        row = self.db.db.execute("SELECT status,reason FROM reads ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((row["status"], row["reason"]), ("refused", "fixture original refusal"))

    def test_bound_all_heads_read_needs_no_live_grant_and_does_not_widen_other_operations(self):
        self.approve()
        self.grants.grants.clear()
        scope = self.grants.fetch_scope("r1", [1, 11])
        self.assertEqual((scope["owner"], scope["repo"], scope["workspace_id"]), ("acme-org", "repo", [1, 11]))
        with self.assertRaisesRegex(policy.Refused, "branch not enrolled"):
            self.grants.read_account("r1", "acme-org", "repo", "refs/heads/feature")
        with self.assertRaises(policy.Refused):
            self.grants.admit("r1", "acme-org", "repo", OID)

    def test_missing_binding_credential_registry_and_identity_never_reach_engine(self):
        with self.assertRaisesRegex(policy.Refused, "no bound repo"):
            self.broker.fetch("r1", {"workspace_id": [1, 11]}, {}, time.monotonic() + 30, Mock())
        self.approve()
        self.accounts.clear()
        with self.assertRaisesRegex(policy.Refused, "fetch repo acme-org/repo has no enrolled credential"):
            self.broker.fetch("r1", {"workspace_id": [1, 11]}, {}, time.monotonic() + 30, Mock())
        self.accounts["acct1"] = {"owner": "acme-org", "fp": "missing"}
        with self.assertRaisesRegex(policy.Refused, "has no enrolled credential"):
            self.grants.fetch_scope("r1", [1, 11])
        self.accounts["acct1"]["fp"] = "fixture"
        with self.assertRaisesRegex(policy.Refused, "identity mismatch"):
            self.grants.fetch_scope("r1", [1, 99])
        self.path.write_text("{}")
        with self.assertRaises(policy.Refused):
            self.grants.fetch_scope("r1", [1, 11])
        self.engine.command.assert_not_called()

    def test_check_reauthenticates_scope_and_rejects_changed_binding_or_extra_fields(self):
        self.approve()
        scope = self.grants.fetch_scope("r1", [1, 11])
        body = {"workspace_id": [1, 11], "scope": fetch.scope_hash(scope)}
        self.assertEqual(self.broker.fetch_check("r1", body, time.monotonic() + 20)["destination"], "acme-org/repo")
        self.grants.bound["r1"] = ("acme-org", "other")
        with self.assertRaisesRegex(policy.Refused, "scope changed"):
            self.broker.fetch_check("r1", body, time.monotonic() + 20)
        with self.assertRaises(policy.Refused):
            self.broker.fetch_check("r1", dict(body, path="unexpected"), time.monotonic() + 20)

    def test_scope_change_during_export_prevents_terminal_success_frame(self):
        self.approve()
        source = self.root / "bundle"
        source.write_bytes(b"fixture")
        scope = self.grants.fetch_scope("r1", [1, 11])
        info = dict(kind="start", destination="acme-org/repo", workspace_id=[1, 11], scope=fetch.scope_hash(scope),
                    ref_count=2, bytes=7, sha256=hashlib.sha256(b"fixture").hexdigest())
        import contextlib
        @contextlib.contextmanager
        def export(*args):
            yield info, ROWS, source
        seen = []
        def send(row):
            seen.append(row)
            if row["kind"] == "chunk":
                self.grants.bound["r1"] = ("acme-org", "other")
        with patch.object(fetch, "export", export), self.assertRaisesRegex(policy.Refused, "scope changed"):
            self.broker.fetch("r1", {"workspace_id": [1, 11]}, {}, time.monotonic() + 20, send)
        self.assertNotIn("end", [row["kind"] for row in seen])


class Transport(unittest.TestCase):
    def test_fetch_only_escapes_ten_second_clamp_and_relays_typed_frames(self):
        cfg = {"client_id": "client", "credential": "fixture"}
        runtime = service.ClientRuntime(cfg, threading.Event())
        runtime.broker = Mock()
        runtime.authenticate = Mock()
        deadline = time.monotonic() + 90
        def message(op):
            return dict(room_id="r1", credential="fixture", op=op, body={}, actor={}, deadline=deadline)
        frames = [{"kind": "start"}, {"kind": "end"}]
        with patch.object(ipc, "send") as send, patch.object(ipc, "receive", side_effect=[{"fetch": row} for row in frames]):
            seen = []
            runtime.forward(message("fetch"), send=seen.append)
            self.assertEqual(seen, frames)
            self.assertGreater(send.call_args.kwargs["deadline"] - time.monotonic(), 80)
        with patch.object(ipc, "send") as send, patch.object(ipc, "receive", return_value={"result": {}}):
            runtime.forward(message("accounts"))
            self.assertLessEqual(send.call_args.kwargs["deadline"] - time.monotonic(), 10)
        with self.assertRaises(service.PreForward):
            runtime.forward(message("fetch"))

    def test_room_receiver_uses_own_identity_and_same_deadline_and_never_accepts_bad_check_echo(self):
        client = push_client.Client.__new__(push_client.Client)
        client.room_id = "r1"
        client.config = Mock(return_value={"credential": "fixture"})
        deadline = time.monotonic() + 40
        handle = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            frames = stream(root)
            with patch.object(ipc, "connect", return_value=handle), patch.object(ipc, "sid", return_value="fixture-sid"), \
                 patch.object(ipc, "send") as send, patch.object(ipc, "receive", side_effect=[{"fetch": row} for row in frames]):
                info, rows = client.fetch(root / "received", [1, 2], "a" * 32, deadline)
                self.assertEqual(send.call_args.args[1]["room_id"], "r1")
                self.assertEqual(send.call_args.kwargs["deadline"], deadline)
            client.call = Mock(return_value={"destination": "other/repo", "workspace_id": [1, 2], "scope": info["scope"]})
            with self.assertRaisesRegex(policy.Refused, "echo mismatch"):
                client.fetch_check(info, "a" * 32, deadline)
            self.assertEqual(client.call.call_args.kwargs["deadline"], deadline)
        handle.Close.assert_called_once()


class Export(unittest.TestCase):
    def test_network_commands_use_fixed_remote_and_isolated_ssh_even_under_hostile_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            calls = []
            def runner(argv, **kw):
                calls.append((argv, kw))
                if "ls-remote" in argv:
                    return OID + "\trefs/heads/main\n"
                if "for-each-ref" in argv:
                    return OID + " refs/heads/main\n"
                if "cat-file" in argv:
                    return "commit\n"
                if "bundle" in argv:
                    pathlib.Path(argv[argv.index("--version=2") + 1]).write_bytes(b"fixture")
                return ""
            engine = git.Engine(root, root / "git.exe", root / "ssh.exe", root / "fixture-hosts",
                                {"acct": root / "fixture-identity"}, run=runner)
            scope = dict(owner="owner", repo="repo", account="acct", workspace_id=[1, 2])
            with patch.dict(git.os.environ, {"GIT_SSH_COMMAND": "hostile", "SSH_AUTH_SOCK": "agent", "GIT_CONFIG_COUNT": "99"}):
                with fetch.export(engine, scope, time.monotonic() + 20) as (info, rows, bundle):
                    self.assertEqual(rows, [{"oid": OID, "ref": "refs/heads/main"}])
                    self.assertTrue(bundle.exists())
            self.assertEqual(list((root / "reads").iterdir()), [])
            network = [(argv, kw) for argv, kw in calls if "ls-remote" in argv or "fetch" in argv]
            self.assertEqual(len(network), 2)
            for argv, kw in network:
                self.assertIn("git@github.com:owner/repo.git", argv)
                ssh = next(arg for arg in argv if arg.startswith("core.sshCommand="))
                for option in ("IdentityAgent=none", "IdentitiesOnly=yes", "-F", "BatchMode=yes"):
                    self.assertIn(option, ssh)
                self.assertNotIn("GIT_SSH_COMMAND", kw["env"])
                self.assertNotIn("SSH_AUTH_SOCK", kw["env"])
                self.assertLessEqual(kw["timeout"], 20)
