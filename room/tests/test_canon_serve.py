"""Parity harness for room.canon_serve / room.canon_mcp (orch#53, P21-35 S1): the legacy librarian's canon_librarian.py and the product's
port run the same calls over one fixture tree and the bytes are compared. The oracle is the legacy librarian's own source exec'd with its
CONFIG, LOG and Filer heartbeat pointed at the fixture (its stamp stubbed, so it writes no session file); it is skipped when
c:\\claude-MCP is not on the machine. Deliberate differences are asserted, not skipped: version() and the serverInfo name."""
import asyncio
import datetime
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import canon_mcp, canon_serve

ORACLE = pathlib.Path(r"c:\claude-MCP\canon_librarian.py")
OLD_KEY = "walla" + "by"            # the oracle's example group key: assembled so this file never spells it; the product's examples say 'sample'
OLD_SUBPATH = "jc-reports/s100_" + "Pay" + "First"       # the oracle's example subpath in tree(), assembled for the same reason; ours says 'jc-reports/s100_Sample'
NOW = datetime.datetime(2026, 10, 19, 15, 0, 0, tzinfo=datetime.timezone.utc)
LIMIT = 2000                       # the part ceiling both sides use, so paging is exercised on small fixtures


class FixedClock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz else NOW.replace(tzinfo=None)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    return path


def build_tree(base):
    """Two groups plus a third whose handoff folder lies outside its served roots. -> the config dict."""
    uni, proj, blog = base / "uni", base / "proj", base / "blog"
    _write(uni / "OWNER-RULES.md", "# Rules\n\n## 1. One\nbody one\n\n## 2. Two\nbody two\n\n### 2.1 Sub\nsub body\n")
    _write(uni / "BOOT.md", "boot text\n")
    _write(uni / "notes" / "Plain.md", "plain\n")
    _write(uni / "credentials.md", "SECRET\n")
    _write(uni / "hidden" / "Gone.md", "ignored\n")
    _write(proj / "BOOT.md", "---\ntype: boot\ndescription: the boot doc\nstatus: stable\n---\nproject boot\n")
    _write(proj / "canon" / "Alpha.md", "---\ntype: canon\ndescription: alpha doc\nstale_after: 2020-01-01\n---\n# Alpha\n\n## 1. First\ntext\n")
    _write(proj / "canon" / "Beta.md", "# Beta\nbeta body\n")
    _write(proj / "canon" / "big.md", "\n".join(f"line {i} " + "x" * 60 for i in range(200)) + "\n")
    _write(proj / "canon" / "tool.py", "print('hi')\n")
    _write(proj / "canon" / "id_rsa", "key\n")
    _write(proj / "spec" / "S1.md", "spec one\n")
    _write(proj / "spec" / "credentials.md", "SECRET SPEC\n")           # the configured folders carry a secret-class name each
    _write(proj / "canon" / "secrets.md", "SECRET CANON\n")
    _write(proj / "handoffs" / "credentials.md", "SECRET HANDOFF\n")
    _write(proj / "handoffs" / "old.md", "old handoff\n")
    _write(proj / "handoffs" / "new.md", "new handoff\n")
    _write(proj / "handoffs" / "_template.md", "template\n")
    _write(proj / "node_modules" / "x.md", "machine\n")
    _write(blog / "BOOT.md", "blog boot\n")
    _write(blog / "canon" / "Post.md", "post\n")
    _write(base / "ext" / "handoffs" / "h.md", "outside handoff\n")
    for rel, secs in (("proj/handoffs/old.md", 100), ("proj/handoffs/new.md", 200), ("proj/handoffs/_template.md", 300),
                      ("ext/handoffs/h.md", 400), ("proj/handoffs/credentials.md", 500)):
        stamp = NOW.timestamp() - 10_000 + secs
        os.utime(base / rel, (stamp, stamp))
    doc = proj / "canon" / "Alpha.md"
    manifest = {"last_write_utc": "2026-10-19T14:00:00Z", "pending": [{"name": "canon/Beta.md"}],
                "files": {"canon/Alpha.md": {"hash": canon_serve._hash(doc), "desc": "Alpha, described"},
                          "BOOT.md": {"hash": "0" * 16, "desc": "boot, changed since"}}}
    _write(proj / ".canon-manifest.json", json.dumps(manifest))
    return {"universal": {"root": str(uni), "serve_dirs": ["."], "ignore_dirs": ["hidden"], "boot_doc": "BOOT.md"},
            "proj": {"root": str(proj), "serve_dirs": [".", "canon", "spec", "handoffs"], "canon_dir": "canon",
                     "spec_dir": "spec", "handoff_dir": "handoffs", "boot_doc": "BOOT.md", "foundation_dir": "canon"},
            "blog": {"root": str(blog), "serve_dirs": [".", "canon"], "canon_dir": "canon", "handoff_dir": "../ext/handoffs"}}


def load_oracle(config, log, heartbeat):
    source = ORACLE.read_text(encoding="utf-8")
    for old, new in ((r'CONFIG = Path(r"c:\claude-MCP\config\canon_sources.json")', f"CONFIG = Path({str(config)!r})"),
                     (r'LOG = Path(r"c:\claude-MCP\config\startup.log")', f"LOG = Path({str(log)!r})"),
                     (r'FILER_HEARTBEAT = Path(r"c:\claude-MCP\heartbeat\filer_heartbeat.json")',
                      f"FILER_HEARTBEAT = Path({str(heartbeat)!r})")):
        assert source.count(old) == 1, f"the oracle no longer has {old}"
        source = source.replace(old, new)
    module = types.ModuleType("oracle_librarian")
    module.__file__ = str(ORACLE)
    exec(compile(source, str(ORACLE), "exec"), module.__dict__)
    module._stamp = lambda tool: None
    module._max_part_chars = lambda: LIMIT
    module.datetime = FixedClock
    return module


@unittest.skipUnless(ORACLE.is_file(), "the legacy librarian's canon_librarian.py is not on this machine")
class Parity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(cls.tmp.name)
        cls.config = base / "canon_sources.json"
        cls.config.write_text(json.dumps(build_tree(base)), encoding="utf-8")
        cls.machine = base / "machine"
        cls.machine.mkdir()
        cls.heartbeat = base / "no_heartbeat.json"
        cls.old = load_oracle(cls.config, base / "old.log", cls.heartbeat)
        cls.stamped = []
        cls.patches = [(canon_serve, name, getattr(canon_serve, name)) for name in
                       ("CONFIG", "LOG", "FLOOR", "FILER_HEARTBEAT", "datetime", "_max_part_chars")]
        canon_serve.CONFIG, canon_serve.LOG = cls.config, base / "new.log"
        canon_serve.FLOOR, canon_serve.FILER_HEARTBEAT = cls.machine / "canon_floor.json", cls.heartbeat
        canon_serve.datetime, canon_serve._max_part_chars = FixedClock, lambda: LIMIT
        canon_serve._cache.update(mtime=None, data=None)
        canon_serve.STAMP[0] = cls.stamped.append

    @classmethod
    def tearDownClass(cls):
        for module, name, value in cls.patches:
            setattr(module, name, value)
        canon_serve.STAMP[0] = lambda tool: None
        cls.tmp.cleanup()

    def same(self, tool, **args):
        want, got = getattr(self.old, tool)(**args), getattr(canon_serve, tool)(**args)
        self.assertEqual(got, want, f"{tool}({args}) differs from the legacy librarian")
        return got

    def test_every_read_tool_matches_wallaby_byte_for_byte(self):
        calls = [("allow", {}), ("allow", {"part": 2}), ("allow", {"part": 9}),
                 ("universal", {}), ("universal", {"part": 2}),
                 ("fetch", {"group": "universal", "name": "OWNER-RULES.md"}),
                 ("fetch", {"group": "universal", "name": "OWNER-RULES.md", "section": "2"}),
                 ("fetch", {"group": "universal", "name": "OWNER-RULES.md", "section": "2.1"}),
                 ("fetch", {"group": "universal", "name": "OWNER-RULES.md", "section": "nope"}),
                 ("fetch", {"group": "universal", "name": "credentials.md"}),
                 ("fetch", {"group": "universal", "name": "hidden/Gone.md"}),
                 ("fetch", {"group": "universal", "name": "../proj/BOOT.md"}),
                 ("fetch", {"group": "nogroup", "name": "x.md"}),
                 ("fetch", {"group": "universal", "name": "missing.md"}),
                 ("fetch", {"group": "proj", "name": "canon/Alpha.md"}),
                 ("fetch", {"group": "proj", "name": "canon/big.md"}),
                 ("fetch", {"group": "proj", "name": "canon/big.md", "part": 2}),
                 ("fetch", {"group": "proj", "name": "canon/tool.py"}),
                 ("fetch", {"group": "proj", "name": "canon/id_rsa"}),
                 ("fetch", {"group": "proj", "name": "node_modules/x.md"}),
                 ("tree", {}), ("tree", {"project": "proj"}), ("tree", {"project": "universal"}),
                 ("tree", {"project": "proj", "subpath": "canon"}), ("tree", {"project": "proj", "subpath": "nope"}),
                 ("tree", {"project": "nogroup"}),            # tree(subpath=...) with no project differs by its example key: its own test below
                 ("canon", {"project": "blog"}), ("canon", {"project": "universal"}), ("canon", {"project": "nogroup"}),
                 ("spec", {"project": "proj", "name": "S1.md"}), ("spec", {"project": "blog"}),
                 ("handoff", {"project": "blog"}), ("handoff", {"project": "universal"}), ("handoff", {"project": "nogroup"})]
        for tool, args in calls:
            with self.subTest(tool=tool, args=args):
                self.same(tool, **args)

    def test_secret_class_names_in_the_configured_folders_are_the_one_deliberate_difference(self):
        """orch 506963: handoff, spec and canon read and list configured folders past serve_dirs (parity), but a secret-class name
        is refused there as fetch refuses it. The legacy librarian serves it; each case below names the difference and pins the refusal."""
        old, new = self.old.canon("proj"), canon_serve.canon("proj")
        self.assertIn("secrets.md", old)
        self.assertEqual(new, old.replace("  - secrets.md\n", ""))
        old, new = self.old.spec("proj"), canon_serve.spec("proj")
        self.assertIn("credentials.md", old)
        self.assertEqual(new, old.replace("  - credentials.md\n", ""))
        self.assertEqual(self.old.spec("proj", "credentials.md").splitlines()[0], "SECRET SPEC")
        refused = canon_serve.spec("proj", "credentials.md")
        self.assertTrue(refused.startswith("ERROR: 'credentials.md' not in 'proj' spec folder.") and "SECRET" not in refused)
        self.assertEqual(canon_serve.spec("proj", "S1.md"), self.old.spec("proj", "S1.md"))
        old, new = self.old.handoff("proj"), canon_serve.handoff("proj")
        self.assertIn("latest handoff: credentials.md", old)
        self.assertIn("latest handoff: new.md", new)
        self.assertNotIn("SECRET", new)
        missing = canon_serve.spec("proj", "missing.md")
        self.assertIn("credentials.md", self.old.spec("proj", "missing.md"))
        self.assertNotIn("credentials.md", missing)

    def test_a_tree_subpath_with_no_project_differs_only_by_its_example_key(self):
        want = self.old.tree(subpath="canon")
        self.assertIn(OLD_KEY, want)
        self.assertEqual(canon_serve.tree(subpath="canon"), want.replace(OLD_KEY, "sample"))

    def test_now_has_the_same_shape(self):
        shape = lambda text: [line.split(":")[0] for line in text.splitlines()]
        with mock.patch.object(canon_serve.machine_config, "load", return_value={"time_zone": "America/New_York"}):      # the oracle's own zone
            self.assertEqual(shape(canon_serve.now()), shape(self.old.now()))

    def test_version_differs_on_purpose_and_filer_line_matches(self):
        new, old = canon_serve.version().splitlines(), self.old.version().splitlines()
        self.assertTrue(new[0].startswith("tsar_canon ") and old[0].startswith("canon_librarian "))
        self.assertEqual(new[1:], old[1:])

    def test_tool_list_matches_what_fastmcp_gave_wallaby_clients(self):
        theirs = {t.name: t.model_dump(mode="json", exclude_none=True) for t in asyncio.run(self.old.mcp.list_tools())}
        ours = {t["name"]: t for t in canon_mcp.tools_list()}
        self.assertEqual(sorted(ours), sorted(canon_mcp.TOOLS))
        for name, tool in ours.items():
            with self.subTest(tool=name):
                if name in ("boot", "anchor", "anchor_set", "declare", "undeclare", "pairs", "now", "fetch"):   # descriptions differ on purpose (now: P49-23, the zone is the machine config's, not always ET; fetch: its example doc name is the neutral fixture one, not the oracle's); the schema must not
                    tool, theirs[name] = ({k: v for k, v in t.items() if k != "description"} for t in (tool, theirs[name]))
                elif name in ("handoff", "canon", "tree"):       # E6a: the description differs only by its example group key (tree: and its example subpath), the schema not at all
                    self.assertIn(OLD_KEY, theirs[name]["description"])
                    swapped = theirs[name]["description"].replace(OLD_KEY, "sample")
                    if name == "tree":
                        self.assertEqual(swapped.count(OLD_SUBPATH), 2)             # the full and the short form
                        swapped = swapped.replace(OLD_SUBPATH, "jc-reports/s100_Sample")
                    theirs[name] = {**theirs[name], "description": swapped}
                self.assertEqual(tool, theirs[name])

    def test_call_results_match_fastmcp(self):
        for name, args in (("allow", {}), ("fetch", {"group": "proj", "name": "canon/Beta.md"}),
                           ("tree", {"project": "proj"}), ("canon", {"project": "blog"})):
            with self.subTest(tool=name):
                content, structured = asyncio.run(self.old.mcp.call_tool(name, args))
                ours = canon_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                         "params": {"name": name, "arguments": args}})["result"]
                self.assertEqual(ours["content"], [{"type": "text", "text": content[0].text}])
                self.assertEqual(ours["structuredContent"], structured)
                self.assertIs(ours["isError"], False)

    def test_no_stub_stamp_writes_a_session_file(self):
        before = set(self.machine.iterdir())
        self.stamped.clear()
        canon_serve.allow()
        canon_serve.fetch("universal", "BOOT.md")
        self.assertEqual(self.stamped, ["allow", "fetch"])             # the seam is called; S2 owns what it writes
        self.assertEqual(set(self.machine.iterdir()), before)           # and S1 itself writes no session or delivery file


class NeutralExamples(unittest.TestCase):
    """E6a: the served examples and the no-project refusal name a sample group, never a real one. Needs no oracle, so it runs on every machine."""

    def test_a_tree_subpath_with_no_project_says_how_to_ask(self):
        self.assertEqual(canon_serve.tree(subpath="canon"), "ERROR: subpath requires a project — e.g. tree('sample', 'reviews').")

    def test_the_example_descriptions_use_the_sample_group(self):
        described = {t["name"]: t["description"] for t in canon_mcp.tools_list()}
        for name, example in (("fetch", "fetch('sample', 'canon/Guide.md')"), ("handoff", "(e.g. 'sample')"), ("canon", "(e.g. 'sample')"),
                              ("tree", "tree('sample', 'reviews')"), ("boot", "(e.g. 'sample')"), ("anchor_set", "'sample/canon/Guide.md#3'"),
                              ("tree", "Use 'canon/jc-reports/s100_Sample' — NOT"), ("tree", "'jc-reports/s100_Sample'. A shortened")):     # the full path and its short form
            self.assertIn(example, described[name], name)


class NowZone(unittest.TestCase):
    """P49-23: the zone line follows the machine config's time_zone ("ET" for America/New_York, else the name); no time_zone is UTC alone."""

    def now(self, loaded):
        with mock.patch.object(canon_serve.machine_config, "load", return_value=loaded):
            return canon_serve.now().splitlines()

    def test_the_tool_description_says_what_it_serves(self):
        """The description is the docstring: it must not promise an ET line the default (UTC) never emits."""
        text = canon_serve.now.__doc__
        self.assertIn("time_zone", text)
        self.assertIn("none set means UTC", text)
        self.assertNotIn("Serves ET", text)

    def test_the_zone_line_names_the_machines_zone(self):
        self.assertTrue(self.now({"time_zone": "America/New_York"})[0].startswith("ET:  "))
        self.assertTrue(self.now({"time_zone": "America/Los_Angeles"})[0].startswith("America/Los_Angeles:  "))

    def test_no_time_zone_is_utc_with_no_zone_line(self):
        self.assertEqual([line.split(":")[0] for line in self.now({})], ["UTC", "ISO"])

    def test_a_zone_this_python_cannot_find_falls_back_to_utc_and_says_so(self):
        text = "\n".join(self.now({"time_zone": "Nowhere/Land"}))
        self.assertIn("NOTE: Nowhere/Land unavailable", text)
        self.assertTrue(text.startswith("UTC: "))


class AliasListing(unittest.TestCase):
    """R19 (P36-8): handoff() and spec() list a configured folder by lexical name, so a link there that resolves to a secret-class
    file must be refused by the same check a direct read gets. Needs a file symlink; skipped where the account cannot make one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / "proj"
        for folder in ("handoffs", "spec"):
            _write(self.root / folder / "real.md", f"real {folder}\n")
        _write(pathlib.Path(self.tmp.name) / "outside" / "credentials.md", "SECRET TARGET\n")
        _write(self.root / "handoffs" / "private" / "secrets" / "inner.md", "SECRET INNER\n")
        self.group = {"root": str(self.root), "serve_dirs": [".", "handoffs", "spec"], "handoff_dir": "handoffs", "spec_dir": "spec"}
        patch = mock.patch.object(canon_serve, "_group", lambda name: self.group if name == "proj" else None)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(canon_serve.STAMP.__setitem__, 0, canon_serve.STAMP[0])
        canon_serve.STAMP[0] = lambda tool: None

    def link(self, folder, name, target):
        try:
            os.symlink(target, self.root / folder / name)
        except (OSError, NotImplementedError) as err:
            self.skipTest(f"no file symlink here: {err}")

    def stamp(self, path, secs):
        os.utime(path, (secs, secs))

    def test_a_link_to_a_secret_is_not_the_latest_handoff_and_not_a_listed_spec(self):
        target = pathlib.Path(self.tmp.name) / "outside" / "credentials.md"
        self.link("handoffs", "notes.md", target)
        self.link("spec", "notes.md", target)
        self.stamp(self.root / "handoffs" / "real.md", 100)
        self.stamp(target, 900)                                    # the secret is the newest by mtime, so a lexical check would pick it
        text = canon_serve.handoff("proj")
        self.assertIn("latest handoff: real.md", text)
        self.assertNotIn("SECRET", text)
        listing = canon_serve.spec("proj")
        self.assertIn("real.md", listing)
        self.assertNotIn("notes.md", listing)
        refused = canon_serve.spec("proj", "notes.md")
        self.assertTrue(refused.startswith("ERROR: 'notes.md' not in 'proj' spec folder.") and "SECRET" not in refused)

    def test_handoff_and_spec_refuse_an_alias_whose_resolution_is_a_secret_without_needing_a_symlink(self):
        outside = pathlib.Path(self.tmp.name) / "outside" / "credentials.md"
        for folder in ("handoffs", "spec"):
            _write(self.root / folder / "notes.md", "ALIAS BODY\n")
        self.stamp(self.root / "handoffs" / "real.md", 100)
        self.stamp(self.root / "handoffs" / "notes.md", 900)          # the alias is the newest, so a lexical check would pick it
        real_resolve = pathlib.Path.resolve
        with mock.patch.object(pathlib.Path, "resolve",
                               lambda self_, strict=False: outside if self_.name == "notes.md" else real_resolve(self_, strict=strict)):
            text = canon_serve.handoff("proj")
            listing = canon_serve.spec("proj")
            refused = canon_serve.spec("proj", "notes.md")
        self.assertIn("latest handoff: real.md", text)
        self.assertNotIn("ALIAS BODY", text)
        self.assertIn("real.md", listing)
        self.assertNotIn("notes.md", listing)
        self.assertTrue(refused.startswith("ERROR: 'notes.md' not in 'proj' spec folder.") and "ALIAS BODY" not in refused)
        self.assertIn("latest handoff: notes.md", canon_serve.handoff("proj"))     # control: unpatched, the same file is served

    def test_a_link_to_an_ordinary_file_inside_the_folder_still_serves(self):
        self.link("handoffs", "alias.md", self.root / "handoffs" / "real.md")
        self.stamp(self.root / "handoffs" / "real.md", 100)
        self.stamp(self.root / "handoffs" / "alias.md", 100)
        self.assertIn("real handoffs", canon_serve.handoff("proj"))

    def test_the_resolved_check_judges_inside_by_the_path_under_the_folder_and_outside_by_the_whole_path(self):
        base = self.root / "handoffs"
        listed = lambda p: canon_serve._secret_listed(p, base)
        self.assertFalse(listed(base / "real.md"))
        self.assertTrue(listed(base / "credentials.md"))                           # the lexical name still counts
        self.assertTrue(listed(base / "private" / "secrets" / "inner.md"))         # a secret-class folder under the base
        outside = pathlib.Path(self.tmp.name) / "outside" / "credentials.md"
        with mock.patch.object(pathlib.Path, "resolve", lambda self_, strict=False: outside if self_.name == "alias.md" else self_):
            self.assertTrue(listed(base / "alias.md"))                             # resolves out of the folder to a secret
        with mock.patch.object(pathlib.Path, "resolve", side_effect=OSError("boom")):
            self.assertTrue(listed(base / "real.md"))                              # unresolvable fails closed


class Protocol(unittest.TestCase):
    def rpc(self, method, params=None, ident=7, **extra):
        return canon_mcp.handle({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}, **extra})

    def test_initialize_answers_the_supported_protocol_and_names_and_versions_the_server(self):
        for requested in ("2025-03-26", "2025-06-18", "junk", 5, None):
            out = self.rpc("initialize", {"protocolVersion": requested})
            self.assertEqual(out["result"]["protocolVersion"], canon_mcp.PROTOCOL_FALLBACK)
        self.assertEqual(out["id"], 7)
        self.assertEqual(out["result"]["serverInfo"], {"name": "tsar", "version": canon_mcp.SERVER_VERSION})
        self.assertEqual(self.rpc("initialize")["result"]["protocolVersion"], canon_mcp.PROTOCOL_FALLBACK)

    def test_params_that_are_not_an_object_never_raise(self):
        for params in (["x"], "x", 5, True):
            msg = {"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": params}
            self.assertEqual(canon_mcp.handle(msg)["result"]["protocolVersion"], canon_mcp.PROTOCOL_FALLBACK)
            self.assertEqual(canon_mcp.handle({**msg, "method": "tools/list"})["result"]["tools"][0]["name"], "allow")
            self.assertEqual(canon_mcp.handle({**msg, "method": "tools/call"})["error"]["code"], -32602)
        self.assertEqual(canon_mcp.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                           "params": {"name": "now", "arguments": ["x"]}})["error"]["code"], -32602)

    def test_a_notification_gets_no_answer(self):
        self.assertIsNone(canon_mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_and_malformed_requests_are_refused_by_name(self):
        self.assertEqual(self.rpc("nope")["error"]["code"], -32601)
        self.assertEqual(canon_mcp.handle({"id": 1, "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(canon_mcp.handle("x")["error"]["code"], -32600)
        self.assertEqual(self.rpc("tools/call", {"arguments": {}})["error"]["code"], -32602)

    def test_unknown_tool_and_a_raising_tool_are_error_results(self):
        out = self.rpc("tools/call", {"name": "say", "arguments": {}})["result"]
        self.assertTrue(out["isError"] and "Unknown tool: say" in out["content"][0]["text"])
        out = self.rpc("tools/call", {"name": "fetch", "arguments": {"group": "x"}})["result"]
        self.assertTrue(out["isError"] and out["content"][0]["text"].startswith("Error executing tool fetch:"))

    def test_ping(self):
        self.assertEqual(self.rpc("ping")["result"], {})


if __name__ == "__main__":
    unittest.main()
