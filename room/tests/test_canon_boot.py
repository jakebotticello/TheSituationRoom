"""orch#53 S2b1: `boot` as product code. Parity against the legacy librarian's own source exec'd on the S1 fixture tree, with the oracle's session
store, delivery cache, instance lookup and sid pinned to a temp dir (so it touches nothing under c:\\claude-MCP); the named
divergences (the attached session, the declaration line, a loud failed save) are asserted, not skipped; and the route's gate."""
import asyncio
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import canon_anchor_tools, canon_decls, canon_mcp, canon_serve, canon_session_tools, canon_sessions, switchboard_canon
from room.tests import test_canon_serve as fixture
from room.tests import test_switchboard_canon as server

OLD_SID = "s-00000000"


@unittest.skipUnless(fixture.ORACLE.is_file(), "the legacy librarian's canon_librarian.py is not on this machine")
class Oracle(unittest.TestCase):
    """The shared fixture: the legacy librarian's source exec'd on the S1 tree with its stores pinned to a temp dir, and our store beside it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.base, self.config = base, base / "canon_sources.json"
        self.groups = fixture.build_tree(base)
        self.write_config()
        self.floor = base / "canon_floor.json"
        self.old = fixture.load_oracle(self.config, base / "old.log", base / "no_heartbeat.json")
        self.old.ANCHOR_SESSIONS, self.old.DELIVERIES, self.old.ANCHOR_FLOOR = base / "old_sessions.json", base / "old_deliveries", self.floor
        self.old._own_instance, self.old._new_session_id = (lambda: "test"), (lambda: OLD_SID)
        self.store = canon_sessions.SessionStore(base / "state" / "sessions.json", base / "secret" / "verifiers.json",
                                                 clock=lambda: fixture.NOW.timestamp())
        with mock.patch.object(canon_sessions.secrets, "token_urlsafe", lambda n: OLD_SID if n == 16 else "c" * 43):
            self.sid, _ = self.store.mint("test")                   # the oracle's sid length, so the part headers' counts agree
        canon_session_tools.bind(self.store)
        canon_session_tools._parts.clear()
        self.decls = canon_decls.Decls(base / "decls", rooms_off=lambda path: [])           # the declaration store, marker set, gate open
        self.decls.folder.mkdir()
        self.decls.marker.write_bytes(b"")
        for module, name, value in ((canon_decls, "STORE", [self.decls]), (canon_decls, "SESSIONS", [self.store])):
            patch = mock.patch.object(module, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for module, name, value in ((canon_serve, "CONFIG", self.config), (canon_serve, "LOG", base / "new.log"),
                                    (canon_serve, "FLOOR", self.floor), (canon_session_tools, "FLOOR", self.floor),
                                    (canon_serve, "_max_part_chars", lambda: fixture.LIMIT),
                                    (canon_serve, "datetime", fixture.FixedClock),         # the oracle's clock too: a banner's "N days stale" moves with the date
                                    (canon_session_tools, "_max_part_chars", lambda: fixture.LIMIT),
                                    (canon_anchor_tools, "_max_part_chars", lambda: fixture.LIMIT)):
            patch = mock.patch.object(module, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(canon_serve.STAMP.__setitem__, 0, canon_serve.STAMP[0])
        canon_serve.STAMP[0] = lambda tool: None
        canon_serve._cache.update(mtime=None, data=None)
        token = canon_sessions.CURRENT.set(self.sid)
        self.addCleanup(canon_sessions.CURRENT.reset, token)

    def write(self, path, text):
        """Write a file both sides cache by mtime, and move its mtime so the next read sees a change."""
        path.write_text(text, encoding="utf-8")
        self.ticks = getattr(self, "ticks", 0) + 10
        stamp = os.stat(path).st_mtime + self.ticks
        os.utime(path, (stamp, stamp))

    def write_config(self):
        self.write(self.config, json.dumps(self.groups))

    def ours(self, **args):
        return canon_session_tools.boot(**args)

    def same(self, **args):
        want, got = self.old.boot(**args, **({"sid": OLD_SID} if args.get("part", 1) != 1 else {})), self.ours(**args)
        self.assertEqual(got, want, f"boot({args}) differs from the legacy librarian")
        return got


@unittest.skipUnless(fixture.ORACLE.is_file(), "the legacy librarian's canon_librarian.py is not on this machine")
class Parity(Oracle):
    def test_boot_matches_wallaby_part_by_part(self):
        text = self.same(project="proj")
        self.assertIn("PART 1 OF", text)
        for part in (2, 3):
            self.same(project="proj", part=part)
        self.same(project="proj", part=99)
        for project in ("universal", "blog", "nogroup"):
            with self.subTest(project=project):
                self.same(project=project)

    def test_a_part_after_no_part_one_names_its_own_sid_like_wallaby(self):
        canon_session_tools._parts.clear()
        want = self.old.boot("proj", sid="s-feedbeef", part=2)
        got = canon_session_tools.boot("proj", part=2).replace(self.sid, "s-feedbeef")      # an error text: no part counts to skew
        self.assertEqual(got, want)

    def test_a_new_part_one_retires_the_old_cache_even_when_it_errors(self):
        """P37-6 R35: long A cached, then an error B at part 1; a delayed part 2 must not re-slice A (the legacy librarian keeps A, so no oracle compare)."""
        self.ours(project="proj")
        self.assertIn((self.sid, "boot"), canon_session_tools._parts)
        self.assertTrue(self.ours(project="nogroup").startswith("ERROR: unknown project"))
        self.assertNotIn((self.sid, "boot"), canon_session_tools._parts)
        self.assertTrue(self.ours(project="proj", part=2).startswith("ERROR: no part-1 delivery on record"))

    def test_the_stub_and_the_index_variants_match_and_snapshot_the_same_documents(self):
        self.groups["proj"]["stub_files"] = ["OWNER-RULES.md"]
        self.write_config()
        self.same(project="proj")
        self.assertEqual(self.store.get(self.sid)["seen"], self.old._SESSIONS[OLD_SID]["seen"])
        self.groups["universal"]["boot_index"] = True
        self.write(self.floor, json.dumps({"floor": ["universal/OWNER-RULES.md"]}))
        self.write_config()
        self.same(project="proj")
        self.assertEqual(self.store.get(self.sid)["seen"], self.old._SESSIONS[OLD_SID]["seen"])
        self.assertNotIn("universal/notes/Plain.md", self.store.get(self.sid)["seen"])
        self.write(self.floor, "{not json")                                        # an unreadable floor serves the layer whole
        self.same(project="proj")

    def test_boot_records_what_it_served_on_the_attached_session(self):
        self.same(project="proj")
        record = self.store.get(self.sid)
        self.assertEqual((record["project"], record["anchors"], record["set"], record["instance"]), ("proj", 0, None, "test"))
        self.assertEqual(record["seen"], self.old._SESSIONS[OLD_SID]["seen"])
        self.assertTrue(all(v["served_at"] == 0 for v in record["seen"].values()) and record["seen"])

    def test_the_declaration_arguments_are_recorded_and_the_payload_opens_with_wallabys_block(self):
        self.old.boot("proj", session="S1", arc="X", what_for="y")
        want = self.old._delivery_read(OLD_SID, "boot")                             # the whole text, before paging
        self.ours(project="proj", session="S1", arc="X", what_for="y")
        self.assertEqual(canon_session_tools._parts[(self.sid, "boot")], want)
        self.assertTrue(want.startswith("DECLARED S1 · arc X · seat (no seat)/(no token) · \"y\" · desktop test"))
        decl = self.decls.read()[self.sid]["decl"]
        self.assertEqual((decl["session"], decl["arc"], decl["what_for"]), ("S1", "X", "y"))

    def test_a_declaration_made_earlier_shows_on_a_later_boot_and_part_two_declares_nothing(self):
        self.decls.path.write_text(json.dumps({self.sid: {"instance": "test", "decl": {"arc": "X", "seat": "CC", "instance": "cc1"}}}))
        self.ours(project="proj")
        self.assertTrue(canon_session_tools._parts[(self.sid, "boot")].startswith("DECLARED (no session) · arc X · seat CC/cc1"))
        with mock.patch.object(canon_decls, "boot_declaration") as declared:
            self.ours(project="proj", part=2, session="S1", arc="Y")
        declared.assert_not_called()

    def test_a_declaration_the_store_refuses_is_a_warning_line_and_boot_still_serves_everything_else(self):
        self.old.boot("proj")
        base = self.old._delivery_read(OLD_SID, "boot")
        self.decls.marker.unlink()
        self.ours(project="proj", session="S1", arc="X", what_for="y")
        first, second, rest = canon_session_tools._parts[(self.sid, "boot")].split("\n", 2)
        self.assertTrue(first.startswith("⚠ UNDECLARED") and second.startswith("⚠ DECLARATION NOT RECORDED — ") and "marker is absent" in second)
        self.assertEqual(first + "\n" + rest, base)
        self.assertFalse(self.decls.path.exists())

    def test_the_declaration_side_of_the_stamp_is_soft_in_boot_and_loud_in_an_ordinary_tool(self):
        self.addCleanup(canon_serve.DECL_STAMP.__setitem__, 0, canon_serve.DECL_STAMP[0])

        def broken(tool):
            raise canon_decls.StoreError("declarations will not save")
        canon_serve.DECL_STAMP[0] = broken
        self.ours(project="proj")
        self.assertIn("⚠ DECLARATION ACTIVITY NOT STAMPED — declarations will not save", canon_session_tools._parts[(self.sid, "boot")])
        with self.assertRaises(canon_decls.StoreError):
            canon_serve.now()

        def session_side(tool):
            raise canon_sessions.StoreError("sessions will not save")
        self.addCleanup(canon_serve.STAMP.__setitem__, 0, canon_serve.STAMP[0])
        canon_serve.STAMP[0] = session_side
        with self.assertRaises(canon_sessions.StoreError):
            self.ours(project="proj")                                               # the session store's failure still fails boot

    def test_a_failed_save_fails_the_boot_by_name_and_leaves_the_record(self):
        before = self.store.get(self.sid)
        with mock.patch.object(canon_sessions, "_write", side_effect=OSError("disk full")):
            result = canon_mcp._call("boot", {"project": "proj"})
        self.assertTrue(result["isError"] and "session store could not save" in result["content"][0]["text"])
        self.assertEqual(self.store.get(self.sid), before)

    def test_boot_with_no_verified_session_is_refused_and_the_part_cache_is_capped(self):
        canon_sessions.CURRENT.set(None)
        self.assertTrue(canon_session_tools.boot("proj").startswith("ERROR: boot needs a verified session"))
        for n in range(canon_session_tools.CACHE_CAP + 8):
            canon_session_tools._remember(f"sid{n}", "boot", "text")
        self.assertEqual(len(canon_session_tools._parts), canon_session_tools.CACHE_CAP)
        self.assertNotIn(("sid0", "boot"), canon_session_tools._parts)

    def test_the_tool_schema_matches_fastmcps_for_everything_but_the_description(self):
        theirs = {t.name: t.model_dump(mode="json", exclude_none=True) for t in asyncio.run(self.old.mcp.list_tools())}["boot"]
        ours = next(t for t in canon_mcp.tools_list() if t["name"] == "boot")
        self.assertNotEqual(ours["description"], theirs["description"])
        self.assertEqual({k: v for k, v in ours.items() if k != "description"}, {k: v for k, v in theirs.items() if k != "description"})


class Route(server.Server):
    """boot through POST /mcp: the S2a gate admits it only with the session's own credential, and it records on that session."""

    def start(self, canon=True):
        srv = super().start(canon)
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.groups = fixture.build_tree(tmp)
        config = tmp / "canon_sources.json"
        config.write_text(json.dumps(self.groups), encoding="utf-8")
        for name, value in (("CONFIG", config), ("LOG", tmp / "log")):
            patch = mock.patch.object(canon_serve, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        canon_serve._cache.update(mtime=None, data=None)
        return srv

    def boot(self, header_sid=None, credential=None, **args):
        headers = {**({"Mcp-Session-Id": header_sid} if header_sid else {}),
                   **({"Authorization": f"Bearer {credential}"} if credential else {})}
        return self.rpc("tools/call", {"name": "boot", "arguments": {"project": "proj", **args}}, headers=headers)

    def session(self, **client):
        status, _, body = self.rpc("initialize", {"protocolVersion": "2025-06-18", **client})
        return self.last_headers["Mcp-Session-Id"], json.loads(body)["result"]["_meta"]["tsarCanonCredential"]

    def test_boot_is_listed_and_needs_the_sessions_own_credential(self):
        self.start()
        names = [t["name"] for t in json.loads(self.rpc("tools/list")[2])["result"]["tools"]]
        self.assertIn("boot", names)
        sid, credential = self.session()
        _, other = self.session()
        self.assertEqual(self.boot()[0], 400)
        self.assertEqual(self.boot(header_sid=sid)[0], 403)
        self.assertEqual(self.boot(header_sid=sid, credential=other)[0], 403)
        self.assertEqual(self.boot(header_sid="nope", credential=credential)[0], 404)

    def test_boot_through_the_route_attaches_to_the_session_and_records_the_project(self):
        self.start()
        sid, credential = self.session(clientInfo={"name": "codex", "version": "1"})
        status, _, body = self.boot(header_sid=sid, credential=credential)
        result = json.loads(body)["result"]
        self.assertTrue(status == 200 and not result["isError"] and f"SESSION ID: {sid}" in result["content"][0]["text"])
        record = switchboard_canon.STORE.get(sid)
        self.assertEqual((record["project"], record["instance"]), ("proj", "codex"))
        self.assertTrue(record["seen"])

    def test_either_sid_alias_must_be_the_verified_sid_but_only_sid_is_boots_argument_and_instance_is_a_plain_label(self):
        self.start()
        sid, credential = self.session(clientInfo={"name": 7})
        other, _ = self.session()
        self.assertEqual(switchboard_canon.STORE.get(sid)["instance"], "unknown")
        for key in ("sid", "session_id"):
            with self.subTest(key=key):
                _, _, body = self.boot(header_sid=sid, credential=credential, **{key: other})
                self.assertEqual(json.loads(body)["error"]["code"], -32602)
        _, _, body = self.boot(header_sid=sid, credential=credential, sid=sid)                  # boot's own argument is sid alone
        result = json.loads(body)["result"]
        self.assertFalse(result["isError"])
        self.assertIn(f"SESSION ID: {sid}", result["content"][0]["text"])
        _, _, body = self.boot(header_sid=sid, credential=credential, session_id=sid)           # session_id is anchor's alias, not boot's
        result = json.loads(body)["result"]
        self.assertTrue(result["isError"] and "session_id" in result["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
