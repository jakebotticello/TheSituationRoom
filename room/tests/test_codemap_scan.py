"""room/codemap_scan.py: the Code map v2's collector. Extractors on literal source, and the inventory over a real git repo
in a temp dir: every candidate path ends in exactly one disposition, a credential is counted and never named, and a link
or junction out of the project is skipped. Plus the budgets, which name what they omit.
"""
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import codemap_scan as scan


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True)


class PythonFacts(unittest.TestCase):
    KNOWN = {"room/a.py", "room/b.py", "room/pkg/__init__.py", "room/pkg/c.py", "room/tests/test_a.py"}

    def facts(self, rel, text):
        return scan.py_facts(rel, text, self.KNOWN)

    def test_absolute_relative_and_package_imports_resolve_to_files(self):
        out = self.facts("room/a.py", "import room.b\nfrom room import pkg\nfrom . import b\nfrom .pkg import c\nfrom .pkg.c import thing\n")
        got = {(spec, target) for spec, target, _, _ in out["imports"]}
        self.assertEqual(got, {("room.b", "room/b.py"), ("room.pkg", "room/pkg/__init__.py"), (".b", "room/b.py"),
                               (".pkg.c", "room/pkg/c.py"), (".pkg.c.thing", "room/pkg/c.py")})

    def test_stdlib_is_dropped_third_party_is_external_and_a_missing_internal_is_unresolved_by_target(self):
        out = self.facts("room/a.py", "import os\nimport requests\nfrom room import gone\n")
        fam = {spec: (target, family) for spec, target, _, family in out["imports"]}
        self.assertEqual(fam["os"], (None, "stdlib"))
        self.assertEqual(fam["requests"], (None, "external"))
        self.assertEqual(fam["room.gone"], ("room/__init__.py" if "room/__init__.py" in self.KNOWN else None, "internal"))

    def test_qualified_defs_carry_methods_and_lines_and_never_text(self):
        out = self.facts("room/a.py", 'class Handler:\n    """SECRET-DOC"""\n    def do_GET(self):\n        # SECRET-COMMENT\n        pass\n\ndef top():\n    def inner():\n        pass\n')
        self.assertEqual([(q, k, a) for q, k, a, _ in out["defs"]], [("Handler", "class", 1), ("Handler.do_GET", "method", 3), ("top", "function", 7)])
        self.assertNotIn("SECRET", repr(out))

    def test_a_syntax_error_raises_for_the_caller_to_name(self):
        with self.assertRaises(SyntaxError):
            self.facts("room/a.py", "def (:\n")


class Routes(unittest.TestCase):
    SERVER = ('class Handler:\n    def do_GET(self):\n        path = self.path\n        if path == "/api/state":\n            return 1\n'
              '        if path in ("/a", "/b"):\n            return 2\n        if path.startswith("/api/x/"):\n            return 3\n'
              '        if other == "/not-a-route":\n            return 4\n    def do_POST(self):\n        if self.path == "/api/say":\n            return 5\n')

    def test_literal_branches_become_method_pattern_handler_and_line(self):
        got = {(m, p, k, h) for m, p, k, h, _ in scan.py_routes(self.SERVER)}
        self.assertEqual(got, {("GET", "/api/state", "exact", "Handler.do_GET"), ("GET", "/a", "exact", "Handler.do_GET"),
                               ("GET", "/b", "exact", "Handler.do_GET"), ("GET", "/api/x/", "prefix", "Handler.do_GET"),
                               ("POST", "/api/say", "exact", "Handler.do_POST")})

    def test_red_control_removing_the_branch_removes_the_route(self):
        self.assertNotIn("/api/state", {p for _, p, _, _, _ in scan.py_routes(self.SERVER.replace('path == "/api/state"', 'path == other'))})


class BrowserFacts(unittest.TestCase):
    KNOWN = {"web/a.js", "web/b.js", "web/panels/c.js", "web/index.html"}

    def test_es_imports_web_absolute_and_relative_resolve_and_the_rest_are_named(self):
        text = 'import {x} from "./b.js";\nimport "/web/panels/c.js";\nexport * from "./a";\nconst m = await import("../b.js");\nimport z from "./nope.js";\nimport fs from "node:fs";\n'
        out = scan.js_facts("web/panels/c.js", text, self.KNOWN)
        got = {(s, t, f) for s, t, _, f in out["imports"]}
        self.assertIn(("./b.js", None, "unresolved"), got)                       # web/panels/b.js does not exist
        self.assertIn(("/web/panels/c.js", "web/panels/c.js", "internal"), got)
        self.assertIn(("./nope.js", None, "unresolved"), got)
        self.assertIn(("node:fs", None, "external"), got)

    def test_markup_script_and_css_import_references(self):
        out = scan.markup_facts("web/index.html", '<script type="module" src="/web/a.js"></script><link rel="stylesheet" href="b.js">', self.KNOWN)
        self.assertEqual({(s, t) for s, t, _, _ in out["imports"]}, {("/web/a.js", "web/a.js"), ("b.js", None)})

    def test_literal_calls_keep_method_slot_and_sse_and_drop_the_query(self):
        text = ('api.get("/api/state");\napi.getPrivate(`/api/desk/answered?arc=${encodeURIComponent(arc)}`);\napi.post("/api/say", {});\n'
                'fetch(`/api/terminal/${verb}`, {method: "POST"});\nfetch("/api/x");\nnew EventSource("/events");\napi.get(dynamic);\n')
        got = [(m, p, s) for m, p, _, s in scan.js_calls(text)]
        self.assertEqual(got, [("GET", "/api/state", False), ("GET", "/api/desk/answered", False), ("POST", "/api/say", False),
                               ("POST", "/api/terminal/{}", False), ("GET", "/api/x", False), ("GET", "/events", True)])


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for rel, body in (("room/a.py", "x = 1\n"), ("room/gone.py", "y = 1\n"), ("web/app.js", "export {}\n"), ("docs/readme.md", "# r\n"),
                          ("secrets/prod.env", "KEY=1\n"), (".ssh/id_rsa", "k\n"), ("vendor/lib.js", "v\n"), ("logo.png", "b\n"),
                          ("web/xterm/6.0/x.js", "x\n"), ("_scratch/wt/z.py", "z\n")):
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(body, encoding="utf-8")
        (self.repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        (self.repo / "room" / "big.py").write_text("# " + "x" * 60 + "\n", encoding="utf-8")
        git(self.repo, "add", "-A", "-f")
        git(self.repo, "commit", "-q", "-m", "c")
        (self.repo / "debug.log").write_text("noise\n", encoding="utf-8")
        (self.repo / "room" / "gone.py").unlink()
        (self.repo / "room" / "new.py").write_text("n = 1\n", encoding="utf-8")

    def test_every_candidate_has_exactly_one_disposition_and_credentials_are_counted_not_named(self):
        out = scan.inventory(self.repo)
        paths = {f["path"] for f in out["files"]}
        self.assertEqual(paths, {"room/a.py", "room/big.py", "web/app.js", "docs/readme.md", "room/new.py", ".gitignore"})
        self.assertEqual(out["missing"], ["room/gone.py"])
        self.assertEqual(out["skipped"], {"credential": 2, "vendor": 2, "binary": 1, "excluded-directory": 1})
        self.assertEqual(out["candidates"], len(paths) + len(out["missing"]) + sum(out["skipped"].values()))
        self.assertNotIn("prod.env", repr(out))
        self.assertNotIn("id_rsa", repr(out))
        self.assertNotIn("debug.log", paths)
        marks = {f["path"]: f["mark"] for f in out["files"]}
        self.assertEqual((marks["room/new.py"], marks["room/a.py"]), ("??", ""))
        self.assertEqual(len(out["head"]), 40)
        self.assertTrue(out["dirty"])

    def test_languages_are_named_and_an_unsupported_type_has_none(self):
        langs = {f["path"]: f["lang"] for f in scan.inventory(self.repo)["files"]}
        self.assertEqual((langs["room/a.py"], langs["web/app.js"], langs["docs/readme.md"]), ("python", "js", None))

    def test_a_file_over_the_size_limit_is_skipped_by_name(self):
        with mock.patch.object(scan, "FILE_BYTES", 12):
            out = scan.inventory(self.repo)
        self.assertEqual(out["skipped"]["file-size"], 1)
        self.assertNotIn("room/big.py", {f["path"] for f in out["files"]})

    def test_the_candidate_budget_names_what_it_omits(self):
        with mock.patch.object(scan, "CANDIDATES_MAX", 3):
            out = scan.inventory(self.repo)
        self.assertEqual(out["skipped"]["candidate-budget"], out["candidates"] - 3)

    def test_a_directory_junction_or_link_out_of_the_project_is_skipped(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("s = 1\n", encoding="utf-8")
        link = self.repo / "room" / "escape"
        try:
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
        except (ImportError, OSError):
            try:
                os.symlink(outside, link, target_is_directory=True)
            except OSError:
                self.skipTest("no directory-link capability")
        git(self.repo, "add", "-A", "-f")
        out = scan.inventory(self.repo)
        self.assertNotIn("room/escape/secret.py", {f["path"] for f in out["files"]})
        self.assertGreaterEqual(out["skipped"].get("escaping-link", 0), 1)

    def test_a_file_under_a_secret_root_is_skipped_as_a_credential_and_an_ordinary_path_is_kept(self):
        vault = self.repo / "vault"
        vault.mkdir()
        (vault / "note.py").write_text("n = 1\n", encoding="utf-8")
        with mock.patch.object(scan.resolve, "secret_roots", return_value=(scan.resolve.real(str(vault)),)):
            out = scan.inventory(self.repo)
        paths = {f["path"] for f in out["files"]}
        self.assertNotIn("vault/note.py", paths)
        self.assertIn("room/a.py", paths)
        self.assertEqual(out["skipped"]["credential"], 3)                        # the two by name, plus the one under the root

    def test_the_secret_roots_are_read_once_per_inventory_not_once_per_file(self):
        with mock.patch.object(scan.resolve, "secret_roots", wraps=scan.resolve.secret_roots) as roots:
            out = scan.inventory(self.repo)
        self.assertGreater(len(out["files"]), 2)
        self.assertEqual(roots.call_count, 1)

    def test_a_directory_that_is_not_a_repo_is_an_error_and_never_an_empty_success(self):
        plain = self.root / "plain"
        plain.mkdir()
        out = scan.inventory(plain)
        self.assertTrue(out["errors"])
        self.assertEqual(out["files"], [])


if __name__ == "__main__":
    unittest.main()
