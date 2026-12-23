"""P23-3 S1: the steward link (room/steward_link.py): ensure/revoke by the one writer, the checks, the receipt states and the event receiver.

    python -m unittest room.tests.test_steward_link
"""
import hashlib
import http.client
import json
import pathlib
import tempfile
import threading
import types
import unittest
import urllib.error
from unittest import mock

from room import attest, config, db, registry, roomconfig, server, steward_link as link, switchboard_creds as creds, switchboard_port
from room.store import Store
from room.tests.attest_legacy import legacy_request
from room.writes import RoomError

_wire = mock.patch.object(link.attest, "request", legacy_request)
setUpModule, tearDownModule = _wire.start, _wire.stop      # the tests below fake the wire; test_attest.py pins attest.request itself

ID = "0123456789abcdef0123456789abcdef"
ROWS = {"alpha": {"id": "alpha", "arc": "ARC_ONE"}, "beta": {"id": "beta", "arc": "ARC_TWO"}, "steward": {"id": "steward", "arc": "STEWARD"}}
SHA = "a" * 64


class Writer(unittest.TestCase):
    """Links: the four files, the fleet gate, never overwriting, revoking with nothing running."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.homes = {name: self.root / "rooms" / name for name in ROWS}
        for home in self.homes.values():
            (home / "state").mkdir(parents=True)
        self.registered = set(ROWS)
        self.links = link.Links(creds.Store(self.root / "secret", registered=lambda: self.registered, homes=lambda r: str(self.homes[r])))

    def paths(self, room="alpha"):
        return {"steward_in": self.homes["steward"] / "state" / "steward_link" / f"{room}.in",
                "steward_out": self.homes["steward"] / "state" / "steward_link" / f"{room}.out",
                "room_in": self.homes[room] / "state" / "steward_link_in.token", "room_out": self.homes[room] / "state" / "steward_link_out.token"}

    def read(self, path):
        return path.read_text(encoding="ascii")

    def test_ensure_writes_two_distinct_tokens_one_per_direction_and_returns_none_of_them(self):
        out = self.links.ensure("alpha")
        self.assertEqual(out, "issued")
        self.assertEqual(self.links.state("alpha"), {"room": "alpha", "linked": True, "verifiers": {"steward": True, "room": True},
                                                     "presenters": {"steward": True, "room": True}})
        p = self.paths()
        self.assertEqual(self.read(p["steward_in"]), self.read(p["room_out"]))          # the room's events
        self.assertEqual(self.read(p["room_in"]), self.read(p["steward_out"]))          # the steward's calls
        self.assertNotEqual(self.read(p["steward_in"]), self.read(p["room_in"]))
        for path in p.values():
            self.assertGreaterEqual(len(self.read(path)), creds.MIN_LEN)
            self.assertNotIn(self.read(path), json.dumps([out, self.links.state("alpha")]))

    def test_a_registry_that_will_not_read_skips_ensure_and_blocks_revoke_by_name(self):
        def boom():
            raise registry.RegistryError("bad")
        self.links.store.registered = boom
        self.assertIn("will not read", self.links.ensure("alpha"))
        with self.assertRaises(creds.CredentialError) as caught:
            self.links.revoke("alpha")
        self.assertIn("will not read", str(caught.exception))

    def test_a_file_that_appears_between_the_check_and_the_write_is_kept_and_only_own_files_are_removed(self):
        real = self.links.store._write_new
        calls = []

        def write(path, token):
            calls.append(path.name)
            if len(calls) == 3:
                raise FileExistsError
            real(path, token)
        with mock.patch.object(self.links.store, "_write_new", write):
            self.assertTrue(self.links.ensure("alpha").startswith("skipped: "))
        self.assertEqual([p for p in self.paths().values() if p.exists()], [])

    def test_a_failed_write_removes_what_this_call_made(self):
        real = self.links.store._write_new

        def write(path, token):
            if path.name == "steward_link_out.token":
                raise OSError("disk")
            real(path, token)
        with mock.patch.object(self.links.store, "_write_new", write):
            said = self.links.ensure("alpha")
        self.assertTrue(said.startswith("skipped: "))
        self.assertNotIn("disk", said)
        self.assertEqual([p for p in self.paths().values() if p.exists()], [])

    def test_a_rollback_that_cannot_remove_a_file_tries_the_rest_and_names_the_residue_by_role(self):
        real_write, real_unlink = self.links.store._write_new, pathlib.Path.unlink

        def write(path, token):
            if path.name == "steward_link_out.token":
                raise OSError("disk")
            real_write(path, token)

        def unlink(path, missing_ok=False):
            if path.name == "alpha.in":
                raise PermissionError(str(path))
            return real_unlink(path, missing_ok=missing_ok)
        with mock.patch.object(self.links.store, "_write_new", write), mock.patch.object(pathlib.Path, "unlink", unlink):
            message = self.links.ensure("alpha")
        self.assertTrue(message.startswith("skipped: "))
        self.assertIn("['steward_in']", message)
        self.assertNotIn("nothing was changed", message)                   # a file remains, so it does not say so
        self.assertNotIn(str(self.root), message)                          # and names a role, never a path
        self.assertTrue(self.paths()["steward_in"].exists())
        self.assertFalse(self.paths()["room_in"].exists())                 # the later file was still removed
        self.assertEqual(self.links.revoke("alpha")["state"], "revoked")

    def test_a_pair_that_is_unregistered_the_same_room_or_sharing_a_home_is_refused(self):
        for room, setup in (("ghost", None), ("steward", None), ("../x", None), ("alpha", "share")):
            with self.subTest(room=room):
                if setup == "share":
                    self.homes["alpha"] = self.homes["steward"]
                self.assertTrue(self.links.ensure(room).startswith("skipped: "))
        self.assertEqual(list((self.homes["steward"] / "state").iterdir()), [])

    def test_the_verifiers_are_written_before_the_presenters(self):
        order = []
        real = self.links.store._write_new
        with mock.patch.object(self.links.store, "_write_new", lambda path, token: (order.append(path.name), real(path, token))):
            self.links.ensure("alpha")
        self.assertEqual(order, ["alpha.in", "steward_link_in.token", "steward_link_out.token", "alpha.out"])

    def test_revoke_needs_nothing_running_removes_all_four_and_is_idempotent(self):
        self.links.ensure("alpha")
        self.assertEqual(self.links.revoke("alpha"), {"room": "alpha", "state": "revoked", "left": []})
        self.assertEqual([p for p in self.paths().values() if p.exists()], [])
        self.assertEqual(self.links.revoke("alpha")["state"], "revoked")
        self.assertFalse(self.links.state("alpha")["linked"])

    def test_a_room_that_left_the_registry_is_revoked_only_through_its_given_home_and_a_registered_one_never(self):
        self.links.ensure("alpha"), self.links.ensure("beta")
        self.registered.discard("alpha")
        with self.assertRaisesRegex(creds.CredentialError, "alpha is not registered"):
            self.links.revoke("alpha")                                                     # the normal revoke still refuses a gone room
        self.assertEqual(len([p for p in self.paths().values() if p.exists()]), 4)
        for bad in ("relative/home", 5, self.homes["steward"]):
            with self.subTest(bad=bad), self.assertRaises(creds.CredentialError):
                self.links.revoke("alpha", gone_home=bad if not isinstance(bad, pathlib.Path) else str(bad))      # no relative or non-text home; never the Steward's own
        self.assertEqual(len([p for p in self.paths().values() if p.exists()]), 4)
        self.assertEqual(self.links.revoke("alpha", gone_home=str(self.homes["alpha"])), {"room": "alpha", "state": "revoked", "left": []})
        self.assertEqual([p for p in self.paths().values() if p.exists()], [])
        self.assertEqual(len([p for p in self.paths("beta").values() if p.exists()]), 4)       # another room's link is not reached
        self.assertEqual(self.links.revoke("alpha", gone_home=str(self.homes["alpha"]))["state"], "revoked")       # idempotent
        self.registered.add("alpha")                                                       # registered again: the override is refused and nothing goes
        self.assertEqual(self.links.ensure("alpha"), "issued")
        with self.assertRaisesRegex(creds.CredentialError, "is registered"):
            self.links.revoke("alpha", gone_home=str(self.homes["alpha"]))
        self.assertEqual(len([p for p in self.paths().values() if p.exists()]), 4)

    def test_a_verifier_that_will_not_go_is_partly_revoked_and_named_by_role(self):
        self.links.ensure("alpha")
        real = pathlib.Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == "alpha.in":
                raise PermissionError("held")
            return real(path, missing_ok=missing_ok)
        with mock.patch.object(pathlib.Path, "unlink", unlink):
            out = self.links.revoke("alpha")
        self.assertEqual(out, {"room": "alpha", "state": "partly revoked", "left": ["steward_in"]})
        self.assertTrue(self.paths()["steward_in"].exists())
        self.assertFalse(self.paths()["room_in"].exists())            # the other verifier went, so the room refuses calls already
        self.assertFalse(self.links.state("alpha")["linked"])

    # P23-120: Links.ensure makes a room's link whole inside the fleet pass: issued, present, repaired, or skipped by name.
    def test_ensure_issues_a_missing_link_leaves_a_paired_one_alone_and_repairs_a_broken_one(self):
        self.assertEqual(self.links.ensure("alpha"), "issued")
        self.assertTrue(self.links.paired("alpha"))
        p, before = self.paths(), {k: self.read(v) for k, v in self.paths().items()}
        self.assertEqual(self.links.ensure("alpha"), "present")
        self.assertEqual({k: self.read(v) for k, v in p.items()}, before)                  # nothing touched
        p["room_out"].write_text("x" * 43, encoding="ascii")                               # all four present, the events pair broken
        self.assertFalse(self.links.state("alpha")["linked"])                              # present is not paired
        self.assertEqual(self.links.ensure("alpha"), "repaired")
        self.assertTrue(self.links.paired("alpha"))
        self.assertEqual(self.read(p["steward_in"]), self.read(p["room_out"]))
        p["steward_out"].unlink()                                                          # a missing file
        self.assertEqual(self.links.ensure("alpha"), "repaired")
        self.assertTrue(self.links.paired("alpha"))

    def test_ensure_runs_under_the_held_fleet_lock_without_calling_a_public_writer(self):
        with creds._FLEET, mock.patch.object(link.Links, "revoke") as revoke:
            self.assertEqual(self.links.ensure("alpha"), "issued")
            p = self.paths()
            p["room_in"].write_text("y" * 43, encoding="ascii")
            self.assertEqual(self.links.ensure("alpha"), "repaired")
        revoke.assert_not_called()

    def test_ensure_names_a_link_that_will_not_clear_and_writes_nothing_new(self):
        self.links.ensure("alpha")
        p = self.paths()
        p["steward_out"].write_text("z" * 43, encoding="ascii")                           # unpaired, so a repair is due
        real = pathlib.Path.unlink

        def unlink(path, *args, **kwargs):
            if path == p["room_in"]:
                raise PermissionError("locked")
            return real(path, *args, **kwargs)
        with mock.patch.object(pathlib.Path, "unlink", unlink):
            said = self.links.ensure("alpha")
        self.assertEqual(said, "skipped: its old link would not clear (room_in)")
        self.assertNotIn(self.read(p["room_in"]), said)
        self.assertEqual(self.links.ensure("alpha"), "repaired")                          # retryable once it can clear

    def test_a_room_the_registry_does_not_know_is_skipped_by_name(self):
        self.registered = {"alpha", "steward"}
        self.assertIn("beta is not registered", self.links.ensure("beta"))
        self.assertEqual([p for p in self.paths("beta").values() if p.exists()], [])

    def test_the_stewards_rooms_lists_only_a_whole_link(self):
        self.links.ensure("alpha")
        self.links.ensure("beta")
        self.paths("beta")["room_out"].write_text("q" * 43, encoding="ascii")             # present but unpaired
        with mock.patch.object(registry, "load", lambda *a, **k: ROWS):
            self.assertEqual(link.rooms(self.homes["steward"] / "state"), ["alpha", "beta"])           # presence only, as before
            self.assertEqual(link.rooms(self.homes["steward"] / "state", self.links), ["alpha"])


class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.folder = self.root / "state" / "steward_link"
        self.folder.mkdir(parents=True)
        patch = mock.patch.object(registry, "load", lambda *a, **k: ROWS)
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, name, token):
        (self.folder / name).write_text(token, encoding="ascii")

    def test_verify_event_names_the_one_room_whose_verifier_matches(self):
        self.put("alpha.in", "a" * 40)
        self.put("beta.in", "b" * 40)
        self.assertEqual(link.verify_event("a" * 40, self.root / "state"), "alpha")
        self.assertEqual(link.verify_event("b" * 40, self.root / "state"), "beta")

    def test_verify_event_refuses_wrong_short_duplicate_unregistered_and_the_steward_itself(self):
        self.put("alpha.in", "a" * 40)
        self.put("beta.in", "a" * 40)                       # the same token in two files is ambiguous
        self.put("ghost.in", "g" * 40)
        self.put("steward.in", "s" * 40)
        self.put("short.in", "tiny")
        for given in ("a" * 40, "g" * 40, "s" * 40, "tiny", "z" * 40, "", None, 5):
            with self.subTest(given=given):
                self.assertIsNone(link.verify_event(given, self.root / "state"))
        self.assertIsNone(link.verify_event("a" * 40, self.root / "none"))

    def test_the_switchboards_tokens_never_match(self):
        self.put("alpha.in", "a" * 40)
        deliver = self.root / "state" / "switchboard_deliver.token"
        deliver.write_text("d" * 40, encoding="ascii")
        self.assertIsNone(link.verify_event("d" * 40, self.root / "state"))
        self.assertFalse(link.check_in("d" * 40, self.root))

    def test_check_in_reads_the_verifier_every_time(self):
        self.assertFalse(link.check_in("c" * 40, self.root))           # nothing issued: closed
        verifier = self.root.joinpath(*link.ROOM_IN)
        verifier.write_text("c" * 40, encoding="ascii")
        self.assertTrue(link.check_in("c" * 40, self.root))
        self.assertFalse(link.check_in("c" * 39 + "d", self.root))
        verifier.unlink()                                              # revoked: the next call is refused
        self.assertFalse(link.check_in("c" * 40, self.root))
        self.assertFalse(link.check_in(None, self.root))

    def test_rooms_lists_the_presenting_tokens_still_registered(self):
        self.put("alpha.out", "a" * 40)
        self.put("ghost.out", "g" * 40)
        self.put("beta.out", "tiny")
        self.assertEqual(link.rooms(self.root / "state"), ["alpha"])

    def test_room_rows_lists_every_registered_room_with_its_own_state_and_link(self):
        from room import switchboard
        self.put("alpha.out", "a" * 40)
        self.put("beta.out", "b" * 40)                       # a presenter file with no whole pair behind it
        links = types.SimpleNamespace(paired=lambda room: room == "alpha")
        probes = [{"id": "alpha", "port": 1, "up": True, "boot_id": "b1", "code_ref": "c1", "secret_fence": True, "error": None},
                  {"id": "beta", "port": 2, "up": False, "boot_id": None, "code_ref": None, "secret_fence": False, "error": None},
                  {"id": "gamma", "port": 3, "up": False, "boot_id": None, "code_ref": None, "secret_fence": False, "error": "x",
                   "unanswered": True},
                  {"id": "delta", "port": 4, "up": False, "boot_id": None, "code_ref": None, "secret_fence": False, "error": "wrong room"}]
        with mock.patch.object(switchboard, "rooms", return_value=probes), \
                mock.patch.object(switchboard, "prove_stopped", side_effect=lambda rows: rows):
            rows = link.room_rows(self.root / "state", links)
        self.assertEqual([(r["id"], r["state"], r["linked"]) for r in rows],
                         [("alpha", "up", True), ("beta", "not-listening", False), ("gamma", "unknown", False), ("delta", "error", False)])
        self.assertEqual(set(rows[0]), {"id", "port", "state", "boot_id", "code_ref", "secret_fence", "error", "linked",
                                        "stopped", "stopped_why"})
        self.assertFalse(any(r["stopped"] for r in rows))

    def proof_rows(self, proof, prove):
        """Real batching and projection, injected process/proof reads; no PowerShell or runtime folders."""
        from room import switchboard
        probes = [{"id": name, "port": port, "up": name == "alpha", "boot_id": None, "code_ref": None,
                   "secret_fence": False, "error": "wrong room" if name == "delta" else "timeout" if name in ("beta", "gamma") else None,
                   "unanswered": name in ("beta", "gamma")} for port, name in enumerate(("alpha", "beta", "gamma", "delta"), 1)]
        entries = {r["id"]: {"id": r["id"]} for r in probes}
        batch_proof = switchboard.prove_stopped
        with mock.patch.object(switchboard, "rooms", return_value=probes), \
                mock.patch.object(switchboard, "prove_stopped",
                                  side_effect=lambda rows: batch_proof(rows, entries, proof, prove)), \
                mock.patch.object(registry, "load", return_value=entries):
            return {r["id"]: r for r in link.room_rows(self.root / "state", types.SimpleNamespace(paired=lambda room: False))}

    def test_room_rows_uses_one_batch_and_requires_true_proof_despite_a_timeout(self):
        self.put("beta.out", "b" * 40)       # presenting alone never means linked
        proof = mock.Mock(return_value={"rooms": {}})
        prove = mock.Mock(side_effect=lambda entry, row, batch: (entry["id"] == "beta", "six checks hold" if entry["id"] == "beta"
                                                               else "census incomplete"))
        rows = self.proof_rows(proof, prove)
        self.assertEqual([e["id"] for e in proof.call_args.args[0]], ["beta", "gamma"])
        proof.assert_called_once()
        self.assertEqual(prove.call_count, 2)
        self.assertEqual((rows["alpha"]["state"], rows["delta"]["state"]), ("up", "error"))
        self.assertEqual((rows["beta"]["state"], rows["beta"]["stopped"], rows["beta"]["stopped_why"]),
                         ("stopped", True, "six checks hold"))
        self.assertFalse(rows["beta"]["linked"])
        self.assertEqual((rows["gamma"]["state"], rows["gamma"]["stopped"], rows["gamma"]["stopped_why"]),
                         ("unknown", False, "census incomplete"))

    def test_failed_batch_read_retains_unknown_with_its_reason(self):
        prove = mock.Mock()
        rows = self.proof_rows(mock.Mock(side_effect=OSError("process read failed")), prove)
        prove.assert_not_called()
        for name in ("beta", "gamma"):
            self.assertEqual((rows[name]["state"], rows[name]["stopped"]), ("unknown", False))
            self.assertIn("process read failed", rows[name]["stopped_why"])
        self.assertEqual((rows["alpha"]["state"], rows["delta"]["state"]), ("up", "error"))

    def test_room_rows_names_an_unreadable_registry_never_an_empty_list(self):
        from room import switchboard
        with mock.patch.object(switchboard, "rooms", side_effect=registry.RegistryError("bad")), \
                self.assertRaises(link.StewardLinkError) as caught:
            link.room_rows(self.root / "state", types.SimpleNamespace(paired=lambda room: True))
        self.assertEqual(caught.exception.kind, "registry")

    def test_room_rows_names_a_registry_that_fails_after_the_health_read_not_an_all_unlinked_list(self):
        from room import switchboard
        self.put("alpha.out", "a" * 40)
        probes = [{"id": "alpha", "port": 1, "up": True, "boot_id": "b1", "code_ref": "c1", "secret_fence": True, "error": None}]
        with mock.patch.object(switchboard, "rooms", return_value=probes), \
                mock.patch.object(registry, "load", side_effect=registry.RegistryError("went away")), \
                self.assertRaises(link.StewardLinkError) as caught:
            link.room_rows(self.root / "state", types.SimpleNamespace(paired=lambda room: True))
        self.assertEqual(caught.exception.kind, "registry")

    def test_the_receipt_namespace_cannot_be_a_room_id(self):
        self.assertIsNone(registry.ID.fullmatch(link.RECEIPT_SOURCE))

    def test_require_gives_one_fixed_refusal_and_the_room_id(self):
        with mock.patch.object(config, "ROOM_HOME", self.root), mock.patch.object(config, "PROJECT", "alpha"):
            self.root.joinpath(*link.ROOM_IN).write_text("c" * 40, encoding="ascii")
            ok = types.SimpleNamespace(headers={"Authorization": "Bearer " + "c" * 40})
            self.assertEqual(link.require(ok), "alpha")
            for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": "c" * 40}, {"Authorization": "Bearer "}):
                with self.assertRaises(RoomError) as caught:
                    link.require(types.SimpleNamespace(headers=headers))
                self.assertEqual((caught.exception.status, caught.exception.detail), (403, link.REFUSED))


class Client(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = pathlib.Path(tmp.name)
        (self.state / "steward_link").mkdir()
        (self.state / "steward_link" / "alpha.out").write_text("t" * 40, encoding="ascii")
        for patch in (mock.patch.object(registry, "get", lambda rid, *a, **k: {"port": 9001}),):
            patch.start()
            self.addCleanup(patch.stop)

    def go(self, **kw):
        return link.call("alpha", kw.pop("endpoint", "brief"), state_dir=self.state, **kw)

    def test_it_sends_the_bearer_and_receipt_header_only_after_the_port_answers_as_the_room(self):
        seen = {}

        class Response:
            status = 200

            def read(self, n=-1):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout):
            seen.update(url=request.full_url, method=request.get_method(), auth=request.get_header("Authorization"),
                        receipt=request.get_header("X-steward-receipt"))
            return Response()
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                mock.patch.object(link.local_http, "open_local", opener):
            status, parsed, rid = self.go(endpoint="say", body={"x": 1})
        self.assertEqual((status, parsed), (200, {"ok": True}))
        self.assertEqual((seen["url"], seen["method"], seen["auth"]), ("http://127.0.0.1:9001/api/steward/say", "POST", "Bearer " + "t" * 40))
        self.assertEqual(seen["receipt"], rid)
        self.assertRegex(rid, r"[0-9a-f]{32}")

    def test_read_is_a_post_so_its_filters_ride_a_body_and_brief_and_state_stay_gets(self):
        self.assertEqual({k: link.ENDPOINTS[k][0] for k in ("brief", "state", "read", "say")},
                         {"brief": "GET", "state": "GET", "read": "POST", "say": "POST"})
        seen = {}

        class Response:
            status = 200

            def read(self, n=-1):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout):
            seen.update(method=request.get_method(), data=request.data)
            return Response()
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), mock.patch.object(link.local_http, "open_local", opener):
            self.go(endpoint="read", body={"kind": "log", "params": {"since": 0}})
        self.assertEqual((seen["method"], json.loads(seen["data"])), ("POST", {"kind": "log", "params": {"since": 0}}))

    def test_a_get_with_parameters_or_any_body_that_is_not_an_object_is_refused_by_name_and_nothing_is_dropped(self):
        with mock.patch.object(link.local_http, "identity") as ident:
            for endpoint, body in (("brief", {"since": 5}), ("brief", {"limit": 1, "q": "x"}), ("state", {"": 1}),
                                   ("brief", []), ("say", []), ("say", ""), ("say", 0), ("read", [1]), ("say", "x"), ("brief", False)):
                with self.subTest(endpoint=endpoint, body=body), self.assertRaises(link.StewardLinkError) as caught:
                    self.go(endpoint=endpoint, body=body)
                self.assertEqual(caught.exception.kind, "refused")
            ident.assert_not_called()                                        # refused before any network call
        with self.assertRaises(link.StewardLinkError) as caught:
            self.go(endpoint="state", body={"since": 5, "limit": 9})
        self.assertIn("'limit', 'since'", str(caught.exception))
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                mock.patch.object(link.local_http, "open_local", side_effect=OSError), self.assertRaises(link.StewardLinkError) as caught:
            self.go(endpoint="brief", body={})                               # an empty object drops nothing: it goes as far as the transport
        self.assertEqual(caught.exception.kind, "unreachable")

    def test_a_cut_or_non_http_reply_is_unreachable_not_a_raw_exception(self):
        for exc in (http.client.IncompleteRead(b""), http.client.BadStatusLine("x"), http.client.LineTooLong("line")):
            with self.subTest(exc=type(exc).__name__), mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                    mock.patch.object(link.local_http, "open_local", side_effect=exc), self.assertRaises(link.StewardLinkError) as caught:
                self.go()
            self.assertEqual(caught.exception.kind, "unreachable")

    # G137 P3: decide() reaches a fixed path that no endpoint name, MCP tool or generic caller can name.
    REQ = "ab" * 16

    def test_push_decide_is_in_no_endpoint_table_and_call_by_name_refuses_it(self):
        self.assertNotIn("push_decide", link.ENDPOINTS)
        self.assertNotIn(link.DECIDE_PATH, [path for _, path in link.ENDPOINTS.values()])
        with mock.patch.object(link.local_http, "identity") as ident, self.assertRaises(link.StewardLinkError) as caught:
            self.go(endpoint="push_decide", body={"request": self.REQ, "action": "approve"})
        self.assertEqual(caught.exception.kind, "unknown-endpoint")
        ident.assert_not_called()

    def test_decide_posts_exactly_the_request_and_action_to_the_fixed_path_after_the_identity_proof(self):
        seen = {}

        class Response:
            status = 200

            def read(self, n=-1):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout):
            seen.update(url=request.full_url, method=request.get_method(), data=request.data, auth=request.get_header("Authorization"),
                        receipt=request.get_header("X-steward-receipt"), timeout=timeout)
            return Response()
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), mock.patch.object(link.local_http, "open_local", opener), \
                mock.patch.object(config, "STATE", self.state):
            status, parsed, rid = link.decide("alpha", self.REQ, "deny")
        self.assertEqual((status, parsed), (200, {"ok": True}))
        self.assertEqual((seen["url"], seen["method"], json.loads(seen["data"])), ("http://127.0.0.1:9001" + link.DECIDE_PATH, "POST",
                                                                                 {"request": self.REQ, "action": "deny"}))
        self.assertEqual((seen["auth"], seen["receipt"], seen["timeout"]), ("Bearer " + "t" * 40, rid, link.BUDGETS["push_decide"]))

    def test_decide_refuses_a_bad_action_or_request_before_any_token_or_network(self):
        with mock.patch.object(link.local_http, "identity") as ident, mock.patch.object(link.creds, "read_token") as read:
            for request, action in ((self.REQ, "grant"), (self.REQ, None), ("short", "approve"), (7, "approve"), (self.REQ.upper(), "deny")):
                with self.subTest(request=request, action=action), self.assertRaises(link.StewardLinkError) as caught:
                    link.decide("alpha", request, action)
                self.assertEqual(caught.exception.kind, "refused")
            ident.assert_not_called()
            read.assert_not_called()

    def test_a_decide_timeout_says_it_may_have_acted_and_is_never_replayed(self):
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                mock.patch.object(link.local_http, "open_local", side_effect=TimeoutError("t")), \
                mock.patch.object(config, "STATE", self.state), self.assertRaises(link.StewardLinkError) as caught:
            link.decide("alpha", self.REQ, "approve")
        self.assertEqual(caught.exception.kind, "timeout")
        self.assertIn("may have acted", str(caught.exception))
        self.assertNotIn("nothing was changed", str(caught.exception))

    # P23-267: set_mode reaches a fixed path that no endpoint name, MCP tool or generic caller can name.

    def test_mode_is_in_no_endpoint_table_and_call_by_name_refuses_it(self):
        self.assertNotIn("mode", link.ENDPOINTS)
        self.assertNotIn(link.MODE_PATH, [path for _, path in link.ENDPOINTS.values()])
        with mock.patch.object(link.local_http, "identity") as ident, self.assertRaises(link.StewardLinkError) as caught:
            self.go(endpoint="mode", body={"mode": "dormant"})
        self.assertEqual(caught.exception.kind, "unknown-endpoint")
        ident.assert_not_called()

    def test_set_mode_posts_exactly_the_mode_to_the_fixed_path_after_the_identity_proof(self):
        seen = {}

        class Response:
            status = 200

            def read(self, n=-1):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout):
            seen.update(url=request.full_url, method=request.get_method(), data=request.data, auth=request.get_header("Authorization"),
                        receipt=request.get_header("X-steward-receipt"), timeout=timeout)
            return Response()
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), mock.patch.object(link.local_http, "open_local", opener), \
                mock.patch.object(config, "STATE", self.state):
            status, parsed, rid = link.set_mode("alpha", "dormant", self.REQ)
        self.assertEqual((status, parsed, rid), (200, {"ok": True}, self.REQ))
        self.assertEqual((seen["url"], seen["method"], json.loads(seen["data"])), ("http://127.0.0.1:9001" + link.MODE_PATH, "POST", {"mode": "dormant"}))
        self.assertEqual((seen["auth"], seen["receipt"], seen["timeout"]), ("Bearer " + "t" * 40, self.REQ, link.BUDGETS["mode"]))

    def test_set_mode_refuses_a_bad_mode_or_receipt_by_name_before_any_token_or_network(self):
        with mock.patch.object(link.local_http, "identity") as ident, mock.patch.object(link.creds, "read_token") as read:
            for mode, receipt in (("sleepy", self.REQ), (None, self.REQ), (["live"], self.REQ), ("DORMANT", self.REQ), ("live", "short"), ("live", None), ("live", 7)):
                with self.subTest(mode=mode, receipt=receipt), self.assertRaises(link.StewardLinkError) as caught:
                    link.set_mode("alpha", mode, receipt)
                self.assertEqual(caught.exception.kind, "refused")
                self.assertFalse(caught.exception.maybe_sent)
            ident.assert_not_called()
            read.assert_not_called()
        with self.assertRaisesRegex(link.StewardLinkError, r"\['live', 'away', 'dormant'\]"):
            link.set_mode("alpha", "sleepy", self.REQ)

    def test_a_set_mode_that_had_begun_to_leave_may_have_acted_and_one_that_never_left_did_not(self):
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                mock.patch.object(link.local_http, "open_local", side_effect=TimeoutError("t")), mock.patch.object(config, "STATE", self.state), \
                self.assertRaises(link.StewardLinkError) as caught:
            link.set_mode("alpha", "away", self.REQ)
        self.assertEqual(caught.exception.kind, "timeout")
        self.assertTrue(caught.exception.maybe_sent)
        with mock.patch.object(link.local_http, "identity", side_effect=OSError("down")), mock.patch.object(config, "STATE", self.state), \
                self.assertRaises(link.StewardLinkError) as caught:
            link.set_mode("alpha", "away", self.REQ)
        self.assertEqual((caught.exception.kind, caught.exception.maybe_sent), ("unreachable", False))

    def clock(self, *ticks):
        """link.CLOCK reading these seconds in order: began, then one reading per stamp the call takes."""
        return mock.patch.object(link, "CLOCK", side_effect=list(ticks))

    def test_a_successful_brief_carries_every_phase_stamp_in_ms_from_its_start(self):
        class Response:
            status = 200

            def read(self, n=-1):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        stamps = {}
        # began, identity end, opener start, opener end, body end, end
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                mock.patch.object(link.local_http, "open_local", return_value=Response()), self.clock(10.0, 10.012, 10.013, 10.5, 10.52, 10.53):
            self.go(stamps=stamps)
        self.assertEqual(stamps, {"concurrent": 1, "identity_ms": 12, "opener_start_ms": 13, "opener_end_ms": 500, "body_ms": 520, "end_ms": 530})

    def test_an_opener_timeout_stamps_the_stage_and_where_the_time_went_and_the_calls_in_flight(self):
        stamps, other = {}, {}
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}):
            def opener(request, timeout):
                with mock.patch.object(link.local_http, "open_local", side_effect=TimeoutError("t")), self.clock(20.0, 20.001, 20.002, 20.003, 20.004), \
                        self.assertRaises(link.StewardLinkError):
                    self.go(stamps=other)                       # a second brief opens while this one waits
                raise TimeoutError("t")
            with mock.patch.object(link.local_http, "open_local", opener), self.clock(30.0, 30.002, 30.003, 45.003, 45.004), \
                    self.assertRaises(link.StewardLinkError) as caught:
                self.go(stamps=stamps)
        self.assertEqual(caught.exception.kind, "timeout")
        self.assertEqual(stamps, {"concurrent": 1, "identity_ms": 2, "opener_start_ms": 3, "opener_end_ms": 15003, "error_stage": "opener",
                                  "end_ms": 15004})
        self.assertEqual((other["concurrent"], other["error_stage"]), (2, "opener"))
        self.assertEqual(link._in_flight, 0)

    def test_a_registry_miss_is_preflight_and_only_the_probe_itself_is_identity(self):
        for name, patched, stage in (("lookup", mock.patch.object(link.registry, "get", side_effect=KeyError("alpha")), "preflight"),
                                     ("probe", mock.patch.object(link.local_http, "identity", side_effect=TimeoutError("t")), "identity")):
            stamps = {}
            with self.subTest(name=name), patched, self.assertRaises(link.StewardLinkError):
                self.go(stamps=stamps)
            self.assertEqual(stamps["error_stage"], stage)
            self.assertNotIn("identity_ms", stamps)

    def test_the_response_budget_is_15_s_for_the_reads_and_5_s_for_say_and_seat(self):
        seen = []

        def opener(request, timeout):
            seen.append(timeout)
            raise OSError("stop")
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), mock.patch.object(link.local_http, "open_local", opener):
            for endpoint in ("brief", "state", "read", "say", "seat_missing_role", "seat_op"):
                with self.assertRaises(link.StewardLinkError):
                    self.go(endpoint=endpoint, body=None if endpoint in ("brief", "state") else {"x": 1})
        self.assertEqual(seen, [15, 15, 15, 5, 5, 120], "seat_op outlasts a synchronous spawn or recover (P37-21)")

    def test_a_timeout_at_the_probe_or_the_response_is_its_own_kind_and_names_the_stage_and_budget(self):
        timeouts = (TimeoutError("t"), urllib.error.URLError(TimeoutError("t")))     # raw, and wrapped by urllib as the reason
        for exc in timeouts:
            with self.subTest(stage="probe", exc=type(exc).__name__), mock.patch.object(link.local_http, "identity", side_effect=exc), \
                    mock.patch.object(link.local_http, "open_local") as sent, self.assertRaises(link.StewardLinkError) as caught:
                self.go()
            self.assertEqual(caught.exception.kind, "timeout")
            self.assertIn("within 2 s (probe)", str(caught.exception))
            sent.assert_not_called()                                         # no identity: no bearer left
        for endpoint, budget in (("brief", 15), ("state", 15), ("read", 15), ("say", 5), ("seat_missing_role", 5), ("seat_op", 120)):
            for exc in timeouts:
                with self.subTest(stage=endpoint, exc=type(exc).__name__), mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                        mock.patch.object(link.local_http, "open_local", side_effect=exc), self.assertRaises(link.StewardLinkError) as caught:
                    self.go(endpoint=endpoint, body=None if endpoint in ("brief", "state") else {"x": 1})
                self.assertEqual(caught.exception.kind, "timeout")
                self.assertIn(f"within {budget} s ({endpoint} response)", str(caught.exception))
                self.assertIn("may have acted, never replayed automatically" if endpoint in ("say", "seat_missing_role", "seat_op") else "nothing was changed",
                              str(caught.exception))

    def test_push_gets_90_s_and_remote_30_and_only_the_push_timeout_says_it_may_have_acted(self):
        for endpoint, budget, said in (("push", 90, "may have acted, never replayed automatically"), ("remote", 30, "a read, nothing was changed")):
            seen = []

            def opener(request, timeout):
                seen.append((request.full_url.rsplit("/", 1)[1], request.get_method(), timeout))
                raise TimeoutError("t")
            with self.subTest(endpoint=endpoint), mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                    mock.patch.object(link.local_http, "open_local", opener), self.assertRaises(link.StewardLinkError) as caught:
                self.go(endpoint=endpoint, body={"owner": "a", "repo": "b"})
            self.assertEqual((seen, caught.exception.kind), ([(endpoint, "POST", budget)], "timeout"))
            self.assertIn(f"within {budget} s ({endpoint} response)", str(caught.exception))
            self.assertIn(said, str(caught.exception))

    def test_a_reset_a_refusal_and_an_unreadable_reply_stay_unreachable_never_a_timeout(self):
        for exc in (ConnectionResetError("r"), urllib.error.URLError(ConnectionRefusedError("c")), http.client.BadStatusLine("x")):
            with self.subTest(stage="response", exc=type(exc).__name__), mock.patch.object(link.local_http, "identity", return_value={"room_id": "alpha"}), \
                    mock.patch.object(link.local_http, "open_local", side_effect=exc), self.assertRaises(link.StewardLinkError) as caught:
                self.go()
            self.assertEqual(caught.exception.kind, "unreachable")
        for exc in (ConnectionResetError("r"), OSError("o")):
            with self.subTest(stage="probe", exc=type(exc).__name__), mock.patch.object(link.local_http, "identity", side_effect=exc), \
                    self.assertRaises(link.StewardLinkError) as caught:
                self.go()
            self.assertEqual(caught.exception.kind, "unreachable")

    def test_forward_wraps_a_cut_or_non_http_reply_the_same_way(self):
        home = self.state / "home"
        token = home.joinpath(*creds.ROOM_COPY)
        token.parent.mkdir(parents=True)
        token.write_text("t" * 40, encoding="ascii")
        with mock.patch.object(config, "ROOM_HOME", home), \
                mock.patch.object(switchboard_port, "request", side_effect=attest.MaybeSent(http.client.BadStatusLine("x"))), \
                self.assertRaises(link.StewardLinkError) as caught:
            link.forward({"op": "status"}, link.ROOM_PATH)
        self.assertEqual(caught.exception.kind, "unreachable")
        self.assertNotIn("t" * 40, str(caught.exception))

    def test_forward_names_what_left_and_what_did_not(self):
        home = self.state / "home"
        token = home.joinpath(*creds.ROOM_COPY)
        token.parent.mkdir(parents=True)
        token.write_text("t" * 40, encoding="ascii")
        for failure, kind in ((attest.ProofRefused("not the switchboard"), "wrong-room"), (attest.NotSent(ConnectionRefusedError()), "unreachable"),
                              (attest.NotSent(TimeoutError()), "unreachable"), (attest.MaybeSent(TimeoutError()), "timeout")):
            with self.subTest(failure=repr(failure)), mock.patch.object(config, "ROOM_HOME", home), \
                    mock.patch.object(switchboard_port, "request", side_effect=failure), self.assertRaises(link.StewardLinkError) as caught:
                link.forward({"op": "x"}, link.ROOM_PATH)
            self.assertEqual(caught.exception.kind, kind)
            self.assertNotIn("t" * 40, str(caught.exception))
            self.assertEqual("nothing was sent" in str(caught.exception), not isinstance(failure, attest.MaybeSent))

    def test_forward_uses_the_callers_ceiling_names_a_timeout_and_takes_only_the_fixed_paths(self):
        home = self.state / "home"
        token = home.joinpath(*creds.ROOM_COPY)
        token.parent.mkdir(parents=True)
        token.write_text("t" * 40, encoding="ascii")
        seen = []

        def opener(token, sender, *, path, timeout, **kwargs):
            seen.append((path, timeout))
            raise attest.MaybeSent(TimeoutError("timed out"))
        with mock.patch.object(config, "ROOM_HOME", home), mock.patch.object(switchboard_port, "request", opener):
            for args, ceiling in (((link.ROOM_PATH,), link.CALL_TIMEOUT_S), ((link.ROOM_PATH, 60), 60), ((link.ROOM_PATH, 120), 120)):
                with self.subTest(args=args), self.assertRaises(link.StewardLinkError) as caught:
                    link.forward({"op": "x"}, *args)
                self.assertEqual(caught.exception.kind, "timeout")
                self.assertIn(f"within {ceiling} s", str(caught.exception))
            for gone in ("/api/rooms/restart", "/api/steward/link"):         # the link route is gone: no allowance survives for it
                with self.subTest(path=gone), self.assertRaises(link.StewardLinkError) as caught:
                    link.forward({"op": "x"}, gone)
                self.assertEqual(caught.exception.kind, "unknown-endpoint")
            with self.assertRaises(TypeError):                                # and no default path
                link.forward({"op": "x"})
        self.assertEqual([t for _, t in seen], [link.CALL_TIMEOUT_S, 60, 120])
        self.assertEqual({"start": 480, "restart": 60, "stop": 480, "status": 20, "hide": 20, "configure": 20, "unregister": 120, "create": 120,
                          "move_home": 600, "move_home_undo": 600, "create_status": 20, "gh_account": 45, "accounts": 20, "creates": 20, "discard": 180, "resume": 120, "mode": 30},
                         link.LIFECYCLE_TIMEOUT_S)

    def test_refusals_are_named_and_never_carry_the_token(self):
        cases = [("unknown-endpoint", dict(endpoint="/etc/passwd"), None), ("not-enrolled", dict(), None),
                 ("wrong-room", dict(), {"room_id": "other"}), ("unreachable", dict(), "none"), ("refused", dict(receipt_id="short"), None)]
        for kind, kw, identity in cases:
            with self.subTest(kind):
                token = self.state / "steward_link" / "alpha.out"
                token.write_text("t" * 40, encoding="ascii")
                if kind == "not-enrolled":
                    token.unlink()
                with mock.patch.object(link.local_http, "identity", return_value=None if identity == "none" else identity), \
                        self.assertRaises(link.StewardLinkError) as caught:
                    self.go(**kw)
                self.assertEqual(caught.exception.kind, kind)
                self.assertNotIn("t" * 40, str(caught.exception))


class Reply:
    def __init__(self, status, body):
        self.status, self.body = status, body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Sender(unittest.TestCase):
    """send_event: one attempt, injected transport, no network."""
    TOKEN = "s" * 40
    FIELDS = {"ask_ref": "room:12", "steward_class": "git", "chair": "oc", "summary": "git is stuck"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        (self.home / "state").mkdir()
        self.token_file = self.home.joinpath(*link.ROOM_OUT)
        self.token_file.write_text(self.TOKEN, encoding="ascii")
        self.requests = []
        self.answer = lambda body: Reply(200, {"event_id": body["event_id"], "stored": True, "duplicate": False})
        for patch in (mock.patch.object(config, "ROOM_HOME", self.home), mock.patch.object(config, "PROJECT", "alpha"),
                      mock.patch.object(link.service, "lookup", lambda rid, *a, **k: {"port": 9002}),
                      mock.patch.object(link.local_http, "identity", return_value={"room_id": "steward"}),
                      mock.patch.object(link.local_http, "open_local", self.opener)):
            patch.start()
            self.addCleanup(patch.stop)

    def opener(self, request, timeout):
        body = json.loads(request.data)
        self.requests.append((request.full_url, request.get_header("Authorization"), request.data))
        reply = self.answer(body)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def send(self, **kw):
        return link.send_event("jake_ask", kw.pop("fields", self.FIELDS), now=kw.pop("now", 1760000000), **kw)

    def test_an_echo_of_the_event_id_with_stored_true_is_accepted_and_a_duplicate_too(self):
        result = self.send(event_id=ID)
        self.assertEqual((result.state, result.event_id), ("accepted", ID))
        self.assertEqual(result.link, hashlib.sha256(self.TOKEN.encode()).hexdigest()[:16])
        url, auth, data = self.requests[0]
        self.assertEqual((url, auth), ("http://127.0.0.1:9002/api/steward/event", "Bearer " + self.TOKEN))
        self.assertEqual(json.loads(data), {"event_id": ID, "kind": "jake_ask", "room": "alpha", "ts": 1760000000, "fields": self.FIELDS})
        self.answer = lambda body: Reply(200, {"event_id": body["event_id"], "stored": True, "duplicate": True})
        self.assertEqual(self.send(event_id=ID).state, "accepted")

    def test_anything_less_than_the_echo_is_unknown(self):
        for reply in (Reply(200, {}), Reply(200, {"event_id": "f" * 32, "stored": True}), Reply(200, {"event_id": ID, "stored": False}),
                      Reply(200, {"event_id": ID}), Reply(200, [1]), Reply(200, b"not json"), Reply(200, b" " * 4097),
                      Reply(200, b'{"event_id": "%s", "stored": true, "pad": "%s"}' % (ID.encode(), b"x" * 4100)),
                      Reply(500, {}), Reply(503, b""), Reply(302, b""), TimeoutError(), ConnectionResetError(), http.client.BadStatusLine("x"),
                      http.client.IncompleteRead(b"")):
            self.answer = lambda body, reply=reply: reply
            with self.subTest(reply=repr(reply)[:60]):
                self.assertEqual(self.send(event_id=ID).state, "unknown")

    def test_a_409_no_oc_holder_is_unknown_before_the_general_4xx_and_a_definite_4xx_is_refused(self):
        self.answer = lambda body: Reply(409, {"error": "the steward room has no OC holder; the event stays queued at its sender"})
        self.assertEqual(self.send(event_id=ID).state, "unknown")
        for code in (400, 403, 404):
            self.answer = lambda body, code=code: Reply(code, {"error": "kind must be nothing"})
            result = self.send(event_id=ID)
            self.assertEqual((result.state, result.detail), ("refused", "kind must be nothing"))
        self.answer = lambda body: Reply(400, b"<html>")
        self.assertEqual(self.send(event_id=ID).detail, "the steward room refused it (400)")

    def test_not_linked_sends_no_bearer(self):
        def not_linked(why):
            result = self.send(event_id=ID)
            self.assertEqual((result.state, why in result.detail), ("not-linked", True))
            self.assertEqual(self.requests, [])
            return result
        with mock.patch.object(link.local_http, "identity", return_value={"room_id": "other"}):
            not_linked("nothing answers")
        with mock.patch.object(link.local_http, "identity", return_value=None):
            not_linked("nothing answers")
        with mock.patch.object(link.local_http, "identity", side_effect=TimeoutError):
            not_linked("did not answer")
        with mock.patch.object(link.service, "lookup", side_effect=registry.RegistryError("LOCALAPPDATA is not set")):
            not_linked("will not resolve")
        with mock.patch.object(config, "PROJECT", "steward"):
            not_linked("steward room")
        self.token_file.write_text("short", encoding="ascii")
        self.assertIsNone(not_linked("no steward link").link)
        self.token_file.unlink()
        self.assertIsNone(not_linked("no steward link").link)

    def test_a_bad_kind_field_or_event_id_raises_before_any_token_is_read(self):
        with mock.patch.object(link.creds, "read_token") as read:
            for kw in (dict(kind="nope"), dict(fields={}), dict(fields={**self.FIELDS, "extra": 1}), dict(fields={**self.FIELDS, "ask_ref": "x"}),
                       dict(fields=[1]), dict(event_id="short"), dict(now=-1)):
                with self.subTest(kw=kw), self.assertRaises(ValueError):
                    link.send_event(kw.pop("kind", "jake_ask"), kw.pop("fields", self.FIELDS), now=kw.pop("now", 1760000000), **kw)
            read.assert_not_called()
        self.assertEqual(self.requests, [])

    def test_a_retry_with_the_same_id_and_now_is_byte_identical_and_without_now_the_ts_is_the_clock(self):
        self.send(event_id=ID)
        self.send(event_id=ID)
        self.assertEqual(self.requests[0], self.requests[1])
        with mock.patch.object(link.time, "time", return_value=1760000123.9):
            link.send_event("jake_ask", self.FIELDS, event_id=ID)
        self.assertEqual(json.loads(self.requests[2][2])["ts"], 1760000123)
        link.send_event("jake_ask", self.FIELDS)
        self.assertRegex(json.loads(self.requests[3][2])["event_id"], r"[0-9a-f]{32}")

    def test_prose_is_redacted_and_a_long_chair_and_its_request_ref_are_untouched(self):
        chair = "Engi" + "x" * 28
        ref = f"rq-{chair}-g12-0a1b2c3d"
        self.send(fields={**self.FIELDS, "summary": "token sk-" + "a" * 40})
        self.assertNotIn("sk-" + "a" * 40, self.requests[0][2].decode())
        self.assertIn("[redacted]", json.loads(self.requests[0][2])["fields"]["summary"])
        link.send_event("handoff", {"chair": chair, "request_ref": ref}, now=1760000000)
        self.assertEqual(json.loads(self.requests[1][2])["fields"], {"chair": chair, "request_ref": ref})

    def test_the_token_is_in_no_result_and_no_exception(self):
        for answer in (Reply(200, {"event_id": ID, "stored": True}), Reply(400, {"error": "x"}), OSError(self.TOKEN)):
            self.answer = lambda body, answer=answer: answer
            self.assertNotIn(self.TOKEN, repr(self.send(event_id=ID)))


class Receipts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "room.db"
        patch = mock.patch.object(config, "ROOM_ARC", "STEWARD")
        patch.start()
        self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.path)
        self.addCleanup(lambda: self.log.close())

    def test_new_pending_done_and_changed(self):
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA), (link.NEW, None))
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA), (link.PENDING, None))
        self.assertEqual(link.once(self.log, self.store, ID, "seat", "b" * 64), (link.CHANGED, None))
        self.assertTrue(link.record_outcome(self.log, self.store, ID, "ok", "seated"))
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA), (link.SAME_DONE, {"outcome": "ok", "detail": "seated"}))
        self.assertEqual(link.once(self.log, self.store, ID, "seat", "b" * 64), (link.CHANGED, None))

    def test_the_first_outcome_stands_and_an_outcome_needs_an_intent(self):
        with self.assertRaises(RoomError) as caught:
            link.record_outcome(self.log, self.store, ID, "ok")
        self.assertEqual(caught.exception.status, 409)
        link.once(self.log, self.store, ID, "seat", SHA)
        self.assertTrue(link.record_outcome(self.log, self.store, ID, "refused", "no"))
        self.assertFalse(link.record_outcome(self.log, self.store, ID, "ok"))
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA), (link.SAME_DONE, {"outcome": "refused", "detail": "no"}))

    def test_the_states_survive_a_restart_of_the_log(self):
        link.once(self.log, self.store, ID, "seat", SHA)
        self.log.close()
        self.log = db.Log(self.path)
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA), (link.PENDING, None))
        link.record_outcome(self.log, self.store, ID, "ok", '{"outcome":"seated","seat":"val2"}')
        self.log.close()
        self.log = db.Log(self.path)
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA),
                         (link.SAME_DONE, {"outcome": "ok", "detail": '{"outcome":"seated","seat":"val2"}'}))      # the detail survives the reopen

    def test_an_empty_detail_and_one_past_the_cap_are_both_projected_whole_or_cut_at_200(self):
        link.once(self.log, self.store, ID, "seat", SHA)
        link.record_outcome(self.log, self.store, ID, "ok")
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA)[1], {"outcome": "ok", "detail": ""})
        other = "1" * 32
        link.once(self.log, self.store, other, "seat", SHA)
        link.record_outcome(self.log, self.store, other, "refused", "x" * 300)
        self.assertEqual(link.once(self.log, self.store, other, "seat", SHA)[1], {"outcome": "refused", "detail": "x" * 200})

    def test_a_partial_outcome_round_trips_keeps_its_first_200_characters_and_survives_a_reopen(self):
        detail = "credential NOT revoked: " + "y" * 300
        link.once(self.log, self.store, ID, "unregister", SHA)
        self.assertTrue(link.record_outcome(self.log, self.store, ID, "partial", detail))
        self.assertFalse(link.record_outcome(self.log, self.store, ID, "ok"))          # the first outcome still stands
        self.log.close()
        self.log = db.Log(self.path)
        self.assertEqual(link.once(self.log, self.store, ID, "unregister", SHA),
                         (link.SAME_DONE, {"outcome": "partial", "detail": detail[:200]}))

    def test_an_outcome_outside_ok_partial_refused_is_refused_by_name_and_records_nothing(self):
        link.once(self.log, self.store, ID, "seat", SHA)
        for outcome in ("done", "unknown", "", None):
            with self.subTest(outcome=outcome), self.assertRaises(RoomError) as caught:
                link.record_outcome(self.log, self.store, ID, outcome)
            self.assertEqual(caught.exception.status, 400)
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA), (link.PENDING, None))

    def test_a_stored_outcome_that_is_missing_or_malformed_reads_unknown_and_is_still_done_never_rerun(self):
        unknown = {"outcome": "unknown", "detail": "the stored outcome is missing or unreadable"}
        for n, meta in enumerate(({"event": "steward_action", "receipt_id": "x"}, {"outcome": "maybe", "detail": "d"},
                                  {"outcome": "ok", "detail": 5}, {"outcome": "ok"})):
            rid = f"{n + 2:032x}"
            link.once(self.log, self.store, rid, "seat", SHA)

            def work(tx, rid=rid, meta=meta):
                ev = tx.event(frm="room", to=["room"], kind="system", arc="STEWARD", body="x", meta=meta)
                tx.run("INSERT INTO inbound(source, delivery_id, event_id) VALUES (?,?,?)", (link.RECEIPT_SOURCE, f"{rid}:outcome", ev["id"]))
            self.log.transact(work)
            with self.subTest(meta=meta):
                self.assertEqual(link.once(self.log, self.store, rid, "seat", SHA), (link.SAME_DONE, unknown))

    def test_only_same_done_carries_a_result(self):
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA)[1], None)
        self.assertEqual(link.once(self.log, self.store, ID, "seat", SHA)[1], None)
        self.assertEqual(link.once(self.log, self.store, ID, "seat", "b" * 64)[1], None)

    def test_concurrent_repeats_admit_exactly_one_new(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(link.once(self.log, self.store, ID, "seat", SHA)[0])) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((results.count(link.NEW), results.count(link.PENDING)), (1, 7))

    def test_a_malformed_id_or_digest_is_refused_and_the_digest_is_computed_server_side(self):
        for rid, sha in (("short", SHA), (ID.upper(), SHA), (ID, "x"), (ID, SHA[:-1]), (None, SHA)):
            with self.subTest(rid=rid, sha=sha), self.assertRaises(RoomError):
                link.once(self.log, self.store, rid, "seat", sha)
        self.assertEqual(link.action_sha("a", "t", {"b": 1, "a": 2}), link.action_sha("a", "t", {"a": 2, "b": 1}))
        self.assertNotEqual(link.action_sha("a", "t", {}), link.action_sha("a", "u", {}))
        self.assertEqual(len(link.action_sha("a", "t", {})), 64)


class Receiver(unittest.TestCase):
    """POST /api/steward/event through the real server, and that /api/steward/link is gone."""
    TOKEN = "e" * 40

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.state = self.tmp / "state"
        (self.state / "steward_link").mkdir(parents=True)
        (self.state / "steward_link" / "alpha.in").write_text(self.TOKEN, encoding="ascii")
        (self.state / "steward_link" / "beta.in").write_text("b" * 40, encoding="ascii")
        self.holders = ["oc"]
        self.project = "steward"
        for patch in (mock.patch.object(config, "STATE", self.state), mock.patch.object(config, "ROOM_HOME", self.tmp),
                      mock.patch.object(config, "PROJECT", "steward"), mock.patch.object(config, "ROOM_ARC", "STEWARD"),
                      mock.patch.object(registry, "load", lambda *a, **k: ROWS),
                      mock.patch.object(roomconfig, "current",
                                        lambda: types.SimpleNamespace(chairs={"oc": 1}, holders=lambda role, arc: list(self.holders)))):
            patch.start()
            self.addCleanup(patch.stop)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.srv = server.make_server(self.store, "tok", port=0, room=types.SimpleNamespace(log=self.log, store=self.store))
        self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def event(self, kind="jake_ask", fields=None, **over):
        base = {"event_id": ID, "kind": kind, "room": "alpha", "ts": 1760000000, "fields": fields if fields is not None else {
            "ask_ref": "room:12", "steward_class": "git", "chair": "oc", "summary": "git is stuck"}}
        return {**base, **over}

    def post(self, path, body, token=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        self.addCleanup(conn.close)
        hdrs = {"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})}
        conn.request("POST", path, raw if raw is not None else json.dumps(body), hdrs)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def sent(self, body=None, token=TOKEN, **kw):
        return self.post("/api/steward/event", self.event() if body is None else body, token=token, **kw)

    def recorded(self):
        return [e for e in self.store.events.values() if (e.get("meta") or {}).get("via") == "steward_link"]

    def test_an_event_is_one_say_to_the_oc_holder_from_the_room_at_its_tag_and_a_replay_records_nothing(self):
        code, out = self.sent()
        self.assertEqual((code, out), (200, {"event_id": ID, "stored": True, "duplicate": False}))
        [ev] = self.recorded()
        self.assertEqual((ev["from"], ev["to"], ev["kind"], ev["arc"]), ("room@arc_one", ["oc"], "say", "STEWARD"))
        self.assertEqual((ev["meta"]["source_room"], ev["meta"]["kind"], ev["meta"]["fields"]["ask_ref"]), ("alpha", "jake_ask", "room:12"))
        self.assertEqual(self.sent()[1]["duplicate"], True)
        self.assertEqual(len(self.recorded()), 1)

    def test_a_handoff_event_is_a_system_record_that_wakes_nobody(self):
        code, _ = self.sent(self.event("handoff", {"chair": "oc", "request_ref": "rq-oc-g3-0a1b2c3d"}))
        self.assertEqual(code, 200)
        [ev] = self.recorded()
        self.assertEqual((ev["kind"], ev["to"]), ("system", ["room"]))
        self.holders = []                                      # a refresh needs no OC holder
        self.assertEqual(self.sent(self.event("handoff", {"chair": "oc", "request_ref": "rq-oc-g3-0a1b2c3d"}, event_id="1" * 32))[0], 200)

    def test_handoff_episode_opens_once_and_recovery_is_a_separate_bound_resolution(self):
        fields = {"chair": "oc", "request_ref": "rq-oc-g3-0a1b2c3d", "status": "failed", "evidence_ref": "room:12"}
        opened = self.event("handoff_status", fields)
        self.assertEqual(self.sent(opened)[0], 200)
        self.assertTrue(self.sent(opened)[1]["duplicate"])
        closed = self.event("handoff_status", {**fields, "status": "recovered", "evidence_ref": "room:20"}, event_id="1" * 32)
        self.assertEqual(self.sent(closed)[0], 200)
        self.assertTrue(self.sent(closed)[1]["duplicate"])
        rows = self.recorded()
        self.assertEqual([r["meta"]["fields"]["status"] for r in rows], ["failed", "recovered"])
        self.assertTrue(all(r["kind"] == "say" and r["to"] == ["oc"] for r in rows))
        for extra in ({"body": "private"}, {"status": "timer expired"}, {"evidence_ref": "bad"}):
            self.assertEqual(self.sent(self.event("handoff_status", {**fields, **extra}, event_id="2" * 32))[0], 400)

    def test_superseded_is_one_explicit_closure_of_the_original_failed_request(self):
        fields = {"chair": "oc", "request_ref": "rq-oc-g3-0a1b2c3d", "status": "failed", "evidence_ref": "room:12"}
        self.assertEqual(self.sent(self.event("handoff_status", fields))[0], 200)
        closed = self.event("handoff_status", {**fields, "status": "superseded", "evidence_ref": "room:20"}, event_id="3" * 32)
        self.assertEqual(self.sent(closed)[0], 200)
        self.assertTrue(self.sent(closed)[1]["duplicate"])
        self.assertEqual([e["meta"]["fields"]["status"] for e in self.recorded()], ["failed", "superseded"])
        self.assertEqual({e["meta"]["fields"]["request_ref"] for e in self.recorded()}, {fields["request_ref"]})

    def test_every_auth_failure_is_the_same_403_before_the_body_is_read(self):
        before = len(self.store.events)
        for token, headers in (("z" * 40, None), (None, {"X-Room-Token": "tok"}), ("tok", {"X-Room-Token": "tok"}), ("", None)):
            code, out = self.sent(token=token, headers=headers)
            self.assertEqual((code, out), (403, {"error": "refused", "detail": link.REFUSED}), token)
        self.assertEqual(self.sent(token="b" * 40)[0], 403)                # beta's valid token cannot send an event naming alpha
        self.assertEqual(len(self.store.events), before)
        self.assertEqual(self.recorded(), [])
        (self.state / "steward_link" / "alpha.in").unlink()               # revoked: refused next
        self.assertEqual(self.sent()[0], 403)

    def test_a_room_that_is_not_the_steward_room_has_no_such_route(self):
        with mock.patch.object(config, "PROJECT", "alpha"):
            self.assertEqual(self.sent()[0], 404)
        self.assertEqual(self.recorded(), [])

    def test_unknown_missing_or_invalid_keys_and_fields_are_refused_by_name(self):
        self.assertEqual(self.sent(self.event(room="beta"))[0], 403)       # alpha's credential cannot speak as beta
        bad = [self.event(extra=1), {k: v for k, v in self.event().items() if k != "ts"}, self.event(kind="nope"),
               self.event(ts=True), self.event(ts=-1), self.event(event_id="short"), self.event(fields=[]),
               self.event(fields={"ask_ref": "room:12", "steward_class": "git", "chair": "oc"}),
               self.event(fields={"ask_ref": "room:12", "steward_class": "git", "chair": "oc", "summary": "x", "token": "t"}),
               self.event(fields={"ask_ref": "12", "steward_class": "git", "chair": "oc", "summary": "x"}),
               self.event(fields={"ask_ref": "room:12", "steward_class": "other", "chair": "oc", "summary": "x"}),
               self.event(fields={"ask_ref": "room:12", "steward_class": "git", "chair": "-oc", "summary": "x"}),
               self.event(fields={"ask_ref": "room:12", "steward_class": "git", "chair": "c" * 33, "summary": "x"}),
               self.event(fields={"ask_ref": "room:12", "steward_class": "git", "chair": "oc", "summary": "x" * 401}),
               self.event("push_refused", {"event_ref": "room:1", "chair": None, "owner": "o", "repo": "r", "reason": " "}),
               self.event("role_unseated", {"role": "REV", "since": 1, "grace_s": 600}),
               self.event("silence", {"quiet_min": 1, "unclaimed_items": "2", "claimed_items": 0}),
               self.event("handoff", {"chair": "oc", "request_ref": "room:5"})]
        for body in bad:
            with self.subTest(body=body):
                code, out = self.sent(body)
                self.assertEqual(code, 400)
                self.assertIn("detail", out)
        self.assertEqual(self.sent(raw="not json")[0], 400)
        self.assertEqual(self.recorded(), [])

    def test_secret_shaped_text_in_any_accepted_string_is_redacted_before_it_is_logged(self):
        secret = "sk" + "q" * 30
        cases = (("jake_ask", {"ask_ref": "room:1", "steward_class": "git", "chair": "oc", "summary": f"fix with Bearer {secret} now"}),
                 ("push_refused", {"event_ref": "room:2", "chair": None, "owner": f"token: {secret}", "repo": f"password={secret}",
                                   "reason": f"refused authorization: {secret}"}))
        for n, (kind, fields) in enumerate(cases):
            with self.subTest(kind):
                self.assertEqual(self.sent(self.event(kind, fields, event_id=f"{n + 1:032x}"))[0], 200)
        blob = json.dumps([e for e in self.recorded()], default=str)
        self.assertNotIn(secret, blob)
        held = {k: v for e in self.recorded() for k, v in e["meta"]["fields"].items()}
        for name in ("summary", "owner", "repo", "reason"):
            self.assertIn("[redacted]", held[name], name)
        self.assertEqual((held["ask_ref"], held["event_ref"]), ("room:1", "room:2"))      # the structural refs survive untouched

    def test_a_long_mixed_case_chair_and_its_request_ref_are_recorded_intact_not_redacted(self):
        chair = "Engi" + "x" * 28                              # 32 characters, valid in the room's chair grammar
        ref = f"rq-{chair}-g12-0a1b2c3d"                       # 46 characters of the class the secret pattern eats
        self.assertEqual(self.sent(self.event("handoff", {"chair": chair, "request_ref": ref}))[0], 200)
        self.assertEqual(self.sent(self.event("jake_ask", {"ask_ref": "room:1", "steward_class": "git", "chair": chair, "summary": "s"},
                                              event_id="2" * 32))[0], 200)
        held = [e["meta"]["fields"] for e in self.recorded()]
        self.assertEqual((held[0]["chair"], held[0]["request_ref"], held[1]["chair"]), (chair, ref, chair))

    def test_the_four_wake_kinds_all_validate(self):
        good = {"jake_ask": {"ask_ref": "room:1", "steward_class": "broker", "chair": "oc", "summary": "s"},
                "push_refused": {"event_ref": "room:2", "chair": None, "owner": "o", "repo": "r", "reason": "refused"},
                "role_unseated": {"role": "DESK", "since": 1760000000, "grace_s": 600},
                "silence": {"quiet_min": 30, "unclaimed_items": 2, "claimed_items": 1}}
        for n, (kind, fields) in enumerate(good.items()):
            with self.subTest(kind):
                self.assertEqual(self.sent(self.event(kind, fields, event_id=f"{n:032x}"))[0], 200)

    def test_no_oc_holder_or_two_is_a_409_and_records_nothing(self):
        for holders in ([], ["oc", "oc2"]):
            self.holders = holders
            code, out = self.sent()
            self.assertEqual(code, 409)
            self.assertIn("OC holder", out["detail"])
        self.assertEqual(self.recorded(), [])
        self.holders = ["oc"]
        self.assertEqual(self.sent()[0], 200)                                # the same event id, sent again, is accepted

    def test_the_token_is_in_no_answer_and_no_recorded_event(self):
        answers = [self.sent()[1], self.sent(token="z" * 40)[1], self.sent(self.event(kind="x"))[1]]
        blob = json.dumps(answers) + json.dumps([e for e in self.store.events.values()], default=str)
        self.assertNotIn(self.TOKEN, blob)

    def test_the_removed_link_route_answers_404_not_a_200_no_op(self):
        headers = {"X-Room-Token": "tok", "Origin": self.srv.origin}
        for body in ({"op": "enroll"}, {"op": "revoke"}, {"op": "revoke", "room": "alpha"}):
            self.assertEqual(self.post("/api/steward/link", body, headers=headers)[0], 404, body)

    # orch#140 S2: the Steward window's card click asks one room's brief for its one OC chair.
    def oc(self, body=None, call=None, token=True):
        headers = {"X-Room-Token": "tok", "Origin": self.srv.origin} if token else {"Origin": self.srv.origin}
        sent = []

        def fake(room_id, endpoint, body=None, receipt_id=None, state_dir=None):
            sent.append((room_id, endpoint, receipt_id))
            return call(receipt_id) if callable(call) else call
        with mock.patch.object(link, "call", fake):
            code, out = self.post("/api/steward/oc", {"room": "alpha"} if body is None else body, headers=headers)
        return code, out, sent

    def test_oc_names_the_one_oc_chair_from_the_brief_with_the_receipt_echoed(self):
        code, out, sent = self.oc(call=lambda r: (200, {"receipt": {"id": r, "logged": True}, "data": {"oc": {"chair": "oc", "pane": "s-1"}}}, r))
        self.assertEqual((code, out["room"], out["oc_chair"], out["oc_pane"]), (200, "alpha", "oc", "s-1"))
        self.assertEqual([(s[0], s[1]) for s in sent], [("alpha", "brief")])
        self.assertEqual(out["receipt"]["id"], sent[0][2])

    def test_oc_refuses_by_name_and_never_calls_for_a_bad_request(self):
        for body in ({}, {"room": "alpha", "x": 1}, {"room": 5}, {"room": "nobody"}, {"room": "steward"}):
            code, out, sent = self.oc(body=body, call=lambda r: (200, {}, r))
            self.assertIn(code, (400, 404), body)
            self.assertEqual(sent, [], body)
        self.assertEqual(self.oc(token=False, call=lambda r: (200, {}, r))[0], 403)

    def test_oc_without_the_echo_a_non_200_or_no_single_oc_is_named_never_a_chair(self):
        cases = [(lambda r: (200, {"receipt": {"id": "f" * 32}, "data": {"oc": {"chair": "oc", "pane": "s-1"}}}, r), 502, "receipt echo"),
                 (lambda r: (200, {"receipt": {"id": r}, "data": {"oc": {"chair": "oc", "pane_unknown": "3 live sessions are named oc on A"}}}, r),
                  409, "3 live sessions are named oc"),                     # a chair NAME is not a pane: the duplicate-name case opens nothing
                 (lambda r: (200, {"receipt": {"id": r}, "data": {"oc": {"chair": "oc"}}}, r), 409, "names no OC"),
                 (lambda r: (403, {"detail": "no"}, r), 502, "answered 403"),
                 (lambda r: (200, {"receipt": {"id": r}, "data": {"oc": {"unknown": "more than one OC holder"}}}, r), 409, "more than one OC holder"),
                 (lambda r: (200, {"receipt": {"id": r}, "data": {}}, r), 409, "names no OC")]
        for call, want, text in cases:
            code, out, _ = self.oc(call=call)
            self.assertEqual(code, want, text)
            self.assertIn(text, out["detail"])
            self.assertNotIn("oc_chair", out)
        down = link.StewardLinkError("unreachable", "room alpha is not running")
        code, out, _ = self.oc(call=lambda r: (_ for _ in ()).throw(down))
        self.assertEqual(code, 502)
        self.assertIn("unreachable", out["detail"])

    def test_oc_is_only_the_steward_rooms(self):
        with mock.patch.object(config, "PROJECT", "alpha"):
            code, out, sent = self.oc(call=lambda r: (200, {}, r))
        self.assertEqual((code, sent), (404, []))

    # G137 P3: the owner's Approve/Deny from the Steward's column, POST /api/push/decide, and the target's own POST /api/steward/push_decide.
    REQ = "cd" * 16

    def decide(self, body=None, result=None, token=True, origin=True, steward=True):
        headers = {**({"X-Room-Token": "tok"} if token else {}), **({"Origin": self.srv.origin} if origin else {})}
        sent = []

        def fake(room_id, request, action, receipt_id=None):
            sent.append((room_id, request, action))
            if isinstance(result, Exception):
                raise result
            return result
        with mock.patch.object(link, "decide", fake), mock.patch.object(config, "PROJECT", "steward" if steward else "alpha"):
            code, out = self.post("/api/push/decide", {"room": "alpha", "request": self.REQ, "action": "approve"} if body is None else body, headers=headers)
        return code, out, sent

    def echo(self, **over):
        return {"room": "alpha", "request": self.REQ, "ask": "room:9", "status": "approved", "publication": "published", **over}

    def test_decide_confirmed_only_when_the_rooms_own_echo_names_this_room_and_request_and_the_actions_word(self):
        code, out, sent = self.decide(result=(200, self.echo(), "r" * 32))
        self.assertEqual((code, out["state"], out["outcome"], out["room"], out["request"], out["action"]), (200, "confirmed", "approved", "alpha", self.REQ, "approve"))
        self.assertEqual(sent, [("alpha", self.REQ, "approve")])
        code, out, _ = self.decide(body={"room": "alpha", "request": self.REQ, "action": "deny"}, result=(200, self.echo(status="denied"), "r" * 32))
        self.assertEqual((out["state"], out["outcome"]), ("confirmed", "denied"))
        _, out, _ = self.decide(result=(200, self.echo(publication="pending"), "r" * 32))
        self.assertEqual((out["state"], out["publication"]), ("confirmed", "pending"))          # approved with the log still catching up, not "no grant"

    def test_decide_names_a_different_first_answer_as_settled_never_as_the_requested_actions_success(self):
        for word in ("denied", "approval_expired", "approval_cancelled"):
            _, out, _ = self.decide(result=(200, self.echo(status=word), "r" * 32))
            self.assertEqual((out["state"], out["outcome"]), ("settled", word), word)

    def test_decide_calls_a_4xx_refused_and_everything_unproven_unknown(self):
        _, out, _ = self.decide(result=(404, {"error": "refused", "detail": "this room has no Desk ask for that push request"}, "r" * 32))
        self.assertEqual(out["state"], "refused")
        self.assertIn("no Desk ask", out["detail"])
        bad = [(503, {"error": "refused", "detail": "push approval decision unconfirmed; no answer inferred"}), (500, None), (200, None), (200, []),
               (200, self.echo(room="beta")), (200, self.echo(request="f" * 32)), (200, self.echo(ask="")), (200, self.echo(status="pending")),
               (200, self.echo(publication="lost")), (200, {k: v for k, v in self.echo().items() if k != "ask"})]
        for status, parsed in bad:
            with self.subTest(status=status, parsed=parsed):
                _, out, _ = self.decide(result=(status, parsed, "r" * 32))
                self.assertEqual(out["state"], "unknown")
                self.assertNotIn("outcome", out)
        for kind, state in (("timeout", "unknown"), ("unreachable", "unknown"), ("not-enrolled", "refused"), ("no-room", "refused"), ("wrong-room", "refused")):
            _, out, _ = self.decide(result=link.StewardLinkError(kind, "x"))
            self.assertEqual(out["state"], state, kind)

    def test_decide_refuses_by_name_and_never_calls_for_a_bad_request_a_chair_or_a_non_steward_room(self):
        for body in ({}, {"room": "alpha", "request": self.REQ}, {"room": "alpha", "request": self.REQ, "action": "approve", "ask": "room:1"},
                     {"room": "alpha", "request": "nope", "action": "approve"}, {"room": "alpha", "request": self.REQ, "action": "done"},
                     {"room": "nobody", "request": self.REQ, "action": "approve"}, {"room": "steward", "request": self.REQ, "action": "approve"},
                     {"room": 5, "request": self.REQ, "action": "approve"}):
            code, out, sent = self.decide(body=body, result=(200, self.echo(), "r" * 32))
            self.assertIn(code, (400, 404), body)
            self.assertEqual(sent, [], body)
        for kw in ({"token": False}, {"origin": False}):
            code, _, sent = self.decide(result=(200, self.echo(), "r" * 32), **kw)
            self.assertEqual((code, sent), (403, []), kw)                                      # the browser token and a strict Origin, both required
        code, _, sent = self.decide(result=(200, self.echo(), "r" * 32), steward=False)
        self.assertEqual((code, sent), (404, []))                                                # another room has no such route

    def test_the_targets_route_needs_the_stewards_bearer_and_decides_only_through_its_own_push_client(self):
        body, bearer = {"request": self.REQ, "action": "approve"}, "s" * 40
        (self.state / "steward_link_in.token").write_text(bearer, encoding="ascii")                # this room's verifier of calls from the Steward
        self.assertEqual(self.post("/api/steward/push_decide", body)[0], 403)                      # no bearer
        self.assertEqual(self.post("/api/steward/push_decide", body, token="z" * 40)[0], 403)      # a wrong one
        code, out = self.post("/api/steward/push_decide", body, token=bearer)
        self.assertEqual((code, out["detail"]), (503, "push broker unavailable"))                  # this room has no push client
        self.srv.room.push_client = object()
        seen = []

        def fake(client, store, got):
            seen.append((client, got))
            return {"ask": "room:9", "status": "approved", "publication": "published", "room": "alpha", "request": self.REQ}
        with mock.patch("room.push_approval.decide", fake):
            code, out = self.post("/api/steward/push_decide", body, token=bearer)
        self.assertEqual((code, out["room"], out["request"], out["status"]), (200, "alpha", self.REQ, "approved"))
        self.assertEqual(seen, [(self.srv.room.push_client, body)])


if __name__ == "__main__":
    unittest.main()
