"""room/codemap_graph.py + codemap_model.py: the Code map v2 document (G64 S1, not wired). A synthetic git repo pins the
extraction, the security lines and the request lifecycle (coalescing, last-good-on-failure); the real repo pins the TSaR
profile against the live source; the shared fixture the renderer reads must pass the same validator.
"""
import copy
import json
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from room import codemap_graph as graph, codemap_model as model, codemap_parts, config

FIXTURE = config.REPO / "web" / "tests" / "fixtures" / "codemap_v2.json"


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True, capture_output=True)


class Synthetic(unittest.TestCase):
    FILES = {
        "room/server.py": 'import room.db\nclass Handler:\n    """SECRET-DOCSTRING"""\n    def do_GET(self):\n        # SECRET-COMMENT\n        if path == "/api/state":\n            return 1\n',
        "room/db.py": "import requests\nfrom . import server\ndef append():\n    pass\n",
        "web/app.js": 'import "./util.js";\napi.get("/api/state");\napi.get(`/api/nowhere/${x}`);\n',
        "web/util.js": "export const x = 1;\n",
        "docs/note.md": "# note\n",
        ".env": "TOKEN=1\n",
    }

    def setUp(self):
        graph._last.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name) / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for rel, body in self.FILES.items():
            (self.repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / rel).write_text(body, encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "c")
        self.doc = graph.build(self.repo, "arc1", "generic")

    def edge(self, kind, src, dst):
        return next((e for e in self.doc["edges"] if (e["kind"], e["source"], e["target"]) == (kind, model.file_id(src), dst)), None)

    def test_the_document_is_well_formed_and_one_project_root(self):
        self.assertEqual(model.validate(self.doc), [])
        self.assertEqual((self.doc["schema"], self.doc["project"]["arc"], self.doc["project"]["profile"]), (2, "arc1", "generic"))
        self.assertEqual(len(self.doc["project"]["repoKey"]), 16)
        self.assertNotIn(str(self.repo), json.dumps(self.doc))

    def test_observed_imports_and_routes_and_calls_are_edges_with_evidence(self):
        self.assertIsNotNone(self.edge("imports", "room/server.py", model.file_id("room/db.py")))
        self.assertIsNotNone(self.edge("imports", "web/app.js", model.file_id("web/util.js")))
        self.assertIsNotNone(self.edge("imports", "room/db.py", "external:requests"))
        state = next(e for e in self.doc["entities"] if e["kind"] == "endpoint" and e["label"] == "GET /api/state")
        call = self.edge("http", "web/app.js", state["id"])
        self.assertEqual(call["provenance"], "observed")
        self.assertEqual(call["evidence"][0]["location"], {"path": "web/app.js", "line": 2})
        self.assertEqual(self.doc["coverage"]["unresolvedCalls"], 1)            # /api/nowhere/{} matches no route

    def test_red_control_removing_a_declaration_removes_its_edge(self):
        (self.repo / "room" / "server.py").write_text(self.FILES["room/server.py"].replace('path == "/api/state"', "path == other").replace("import room.db\n", ""), encoding="utf-8")
        doc = graph.build(self.repo, "arc1", "generic")
        self.assertFalse([e for e in doc["entities"] if e["kind"] == "endpoint"])
        self.assertFalse([e for e in doc["edges"] if e["target"] == model.file_id("room/db.py") and e["source"] == model.file_id("room/server.py")])

    def test_coverage_partitions_every_candidate_and_names_the_skip(self):
        c = self.doc["coverage"]
        self.assertEqual(c["candidates"], c["parsed"] + c["fileOnly"] + c["missing"] + sum(c["skipped"].values()))
        self.assertEqual(c["skipped"], {"credential": 1})
        note = next(e for e in self.doc["entities"] if e["id"] == model.file_id("docs/note.md"))
        self.assertEqual(note["status"], "unsupported")

    def test_no_credential_name_docstring_or_comment_reaches_the_output(self):
        text = json.dumps(self.doc)
        for leak in (".env", "TOKEN", "SECRET-DOCSTRING", "SECRET-COMMENT"):
            self.assertNotIn(leak, text)

    def test_symbols_carry_qualified_names_and_lines(self):
        sym = next(e for e in self.doc["entities"] if e["id"] == model.symbol_id("room/server.py", "Handler.do_GET"))
        self.assertEqual(sym["location"], {"path": "room/server.py", "line": 4, "endLine": 7})
        self.assertEqual(sym["parent"], model.file_id("room/server.py"))

    def test_a_file_that_will_not_parse_stays_a_node_with_an_issue(self):
        (self.repo / "room" / "bad.py").write_text("def (:\n", encoding="utf-8")
        doc = graph.build(self.repo, "arc1", "generic")
        self.assertEqual(model.validate(doc), [])
        bad = next(e for e in doc["entities"] if e["id"] == model.file_id("room/bad.py"))
        self.assertEqual(bad["status"], "unparsed")
        self.assertIn("parse-error", {i["code"] for i in doc["issues"]})

    def test_a_deleted_file_is_a_missing_node_and_a_changed_one_carries_its_git_mark(self):
        (self.repo / "web" / "util.js").unlink()
        (self.repo / "room" / "db.py").write_text("x = 1\n", encoding="utf-8")
        doc = graph.build(self.repo, "arc1", "generic")
        ents = {e["id"]: e for e in doc["entities"]}
        self.assertEqual(ents[model.file_id("web/util.js")]["status"], "missing")
        self.assertEqual(ents[model.file_id("room/db.py")]["git"], {"status": "M"})
        self.assertTrue(doc["snapshot"]["dirty"])

    def test_snapshot_id_moves_with_content_and_holds_when_nothing_changed(self):
        again = graph.build(self.repo, "arc1", "generic")
        self.assertEqual(again["snapshot"]["id"], self.doc["snapshot"]["id"])
        (self.repo / "web" / "util.js").write_text("export const x = 2;\n", encoding="utf-8")
        self.assertNotEqual(graph.build(self.repo, "arc1", "generic")["snapshot"]["id"], self.doc["snapshot"]["id"])

    def test_the_tsar_profile_is_only_for_the_server_chosen_repo_and_flags_empty_parts(self):
        self.assertEqual(graph.profile_for(self.repo), "generic")
        with mock.patch.object(config, "PROJECT", "tsar"), mock.patch.object(config, "PROJECT_DIR", config.REPO):
            self.assertEqual(graph.profile_for(config.REPO), "tsar")
        doc = graph.build(self.repo, "arc1", "tsar")
        self.assertIn("part-empty", {i["code"] for i in doc["issues"]})
        self.assertEqual(model.validate(doc), [])
        self.assertFalse([e for e in self.doc["entities"] if e["kind"] == "subsystem"])

    def test_a_directory_that_is_not_a_repo_fails_loud(self):
        plain = self.repo.parent / "plain"
        plain.mkdir()
        with self.assertRaises(graph.CodemapError):
            graph.build(plain, "arc1", "generic")

    def test_a_graph_over_the_byte_budget_drops_symbols_and_says_so(self):
        with mock.patch.object(graph, "GRAPH_BYTES", 1000):
            doc = graph.build(self.repo, "arc1", "generic")
        self.assertFalse([e for e in doc["entities"] if e["kind"] == "symbol"])
        self.assertFalse(doc["snapshot"]["complete"])
        self.assertEqual(doc["coverage"]["omitted"]["reason"], "graph-size-budget")
        self.assertEqual(model.validate(doc), [])

    def test_a_file_changing_during_the_build_marks_the_snapshot_inconsistent(self):
        real = graph._stamp
        calls = []

        def flip(path):
            calls.append(path)
            return real(path) if len(calls) <= 5 else (-1, -1)
        with mock.patch.object(graph, "_stamp", flip):
            doc = graph.build(self.repo, "arc1", "generic")
        self.assertFalse(doc["snapshot"]["consistent"])
        self.assertIn("changed-during-read", {i["code"] for i in doc["issues"]})

    def test_a_write_between_the_read_and_the_end_of_the_build_is_seen_even_if_it_lands_right_after_the_read(self):
        real, target = pathlib.Path.read_bytes, self.repo / "web" / "util.js"

        def read_then_write(path):
            raw = real(path)
            if path == target:
                path.write_text("export const x = 22222;\n", encoding="utf-8")
            return raw
        with mock.patch.object(pathlib.Path, "read_bytes", read_then_write):
            doc = graph.build(self.repo, "arc1", "generic")
        self.assertFalse(doc["snapshot"]["consistent"])

    def test_a_file_skipped_for_the_byte_budget_is_counted_once_under_skipped(self):
        with mock.patch.object(graph.scan, "BUILD_BYTES", 60):
            doc = graph.build(self.repo, "arc1", "generic")
        c = doc["coverage"]
        self.assertGreaterEqual(c["skipped"].get("byte-budget", 0), 1)
        self.assertEqual(c["candidates"], c["parsed"] + c["fileOnly"] + c["missing"] + sum(c["skipped"].values()))
        self.assertFalse(doc["snapshot"]["complete"])

    def test_a_star_stays_inside_one_path_segment_except_for_a_trailing_directory_star(self):
        self.assertTrue(graph._claims("web/*.html", "web/index.html"))
        self.assertFalse(graph._claims("web/*.html", "web/switchboard/index.html"))
        self.assertTrue(graph._claims("canon/*", "canon/build-specs/a.md"))
        claim = graph._Build(self.repo, "arc1", "tsar").claim
        self.assertEqual(claim("web/switchboard/index.html"), "switchboard-ui")
        self.assertEqual(claim("web/tests/codemap_v2_harness.html"), "tests")
        self.assertEqual(claim("web/index.html"), "browser-shell")
        self.assertEqual(claim("web/other.html"), "browser-panels")

    def test_a_partial_inventory_is_not_reported_complete(self):
        real = graph.scan.inventory
        with mock.patch.object(graph.scan, "inventory", lambda repo: {**real(repo), "errors": ["ls-files failed"]}):
            doc = graph.build(self.repo, "arc1", "generic")
        self.assertIn("inventory-partial", {i["code"] for i in doc["issues"]})
        self.assertFalse(doc["snapshot"]["complete"])

    def test_a_committed_edit_of_an_unparsed_file_moves_the_snapshot_id(self):
        (self.repo / "docs" / "note.md").write_text("# nota\n", encoding="utf-8")       # same length, not parsed
        git(self.repo, "commit", "-qam", "edit")
        self.assertNotEqual(graph.build(self.repo, "arc1", "generic")["snapshot"]["id"], self.doc["snapshot"]["id"])

    def test_a_repeated_def_is_one_symbol_and_counted_once(self):
        (self.repo / "room" / "dup.py").write_text("def f():\n    pass\ndef f():\n    pass\n", encoding="utf-8")
        doc = graph.build(self.repo, "arc1", "generic")
        self.assertEqual(len([e for e in doc["entities"] if e["id"] == model.symbol_id("room/dup.py", "f")]), 1)
        self.assertEqual(doc["coverage"]["symbols"], len([e for e in doc["entities"] if e["kind"] == "symbol"]))

    def test_an_external_import_is_labelled_with_its_own_extractor(self):
        (self.repo / "web" / "ext.js").write_text('import "lodash";\n', encoding="utf-8")
        doc = graph.build(self.repo, "arc1", "generic")
        edge = next(e for e in doc["edges"] if e["target"] == "external:lodash" and e["source"] == model.file_id("web/ext.js"))
        self.assertEqual(edge["evidence"][0]["extractor"], "js-imports/1")


class Lifecycle(unittest.TestCase):
    def setUp(self):
        graph._last.clear()
        graph._inflight.clear()
        self.repo = config.REPO

    def test_concurrent_requests_for_one_project_share_one_build(self):
        gate, calls = threading.Event(), []

        def slow(repo, arc, profile):
            calls.append(1)
            gate.wait(2)
            return {"snapshot": {"id": "x", "state": "fresh"}}
        results = []
        with mock.patch.object(graph, "build", slow):
            threads = [threading.Thread(target=lambda: results.append(graph.graph(self.repo, "a", "tsar"))) for _ in range(4)]
            for t in threads:
                t.start()
            time.sleep(0.3)
            gate.set()
            for t in threads:
                t.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 4)
        self.assertEqual(graph._inflight, {})

    def test_two_arcs_on_one_repo_get_their_own_build_and_last_good_graph(self):
        with mock.patch.object(graph, "build", side_effect=lambda repo, arc, profile: {"snapshot": {"id": arc, "state": "fresh"}}):
            self.assertEqual(graph.graph(self.repo, "a", "tsar")["snapshot"]["id"], "a")
            self.assertEqual(graph.graph(self.repo, "b", "tsar")["snapshot"]["id"], "b")
        with mock.patch.object(graph, "build", side_effect=RuntimeError("down")):
            self.assertEqual(graph.graph(self.repo, "b", "tsar")["snapshot"]["state"], "stale")
            self.assertEqual(graph.graph(self.repo, "b", "tsar")["snapshot"]["id"], "b")

    def test_a_failed_refresh_returns_the_last_good_graph_marked_stale_with_the_error(self):
        good = {"snapshot": {"id": "x", "state": "fresh", "complete": True}, "entities": []}
        with mock.patch.object(graph, "build", return_value=good):
            self.assertEqual(graph.graph(self.repo, "a", "tsar")["snapshot"]["state"], "fresh")
        with mock.patch.object(graph, "build", side_effect=RuntimeError("scan blew up")):
            out = graph.graph(self.repo, "a", "tsar")
        self.assertEqual(out["snapshot"]["state"], "stale")
        self.assertFalse(out["snapshot"]["complete"])
        self.assertEqual(out["error"]["code"], "refresh-failed")
        self.assertIn("scan blew up", out["error"]["message"])
        self.assertEqual(graph._inflight, {})
        with mock.patch.object(graph, "build", return_value=good):
            self.assertNotIn("error", graph.graph(self.repo, "a", "tsar"))

    def test_a_first_failure_has_no_graph_to_fall_back_on_and_raises_a_named_error(self):
        with mock.patch.object(graph, "build", side_effect=RuntimeError("no repo")):
            with self.assertRaises(graph.CodemapError):
                graph.graph(self.repo, "a", "tsar")
        self.assertEqual(graph._inflight, {})


class ProfileIdentity(unittest.TestCase):
    """The tsar annotations follow the room's identity and its configured project root, not the installed app root."""

    def test_the_installed_app_root_is_not_the_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            installed, checkout, other = (pathlib.Path(tmp) / n for n in ("installed", "checkout", "other"))
            for d in (installed, checkout, other):
                d.mkdir()
            with mock.patch.object(graph.config, "REPO", installed), mock.patch.object(graph.config, "PROJECT_DIR", checkout), \
                    mock.patch.object(graph.config, "PROJECT", "tsar"):
                self.assertEqual(graph.profile_for(checkout), "tsar")              # the daemon's own checkout, though REPO is the install
                self.assertEqual(graph.profile_for(installed), "generic")          # the app root is not the project
                self.assertEqual(graph.profile_for(other), "generic")
            with mock.patch.object(graph.config, "REPO", installed), mock.patch.object(graph.config, "PROJECT_DIR", checkout), \
                    mock.patch.object(graph.config, "PROJECT", "kestrel"):
                self.assertEqual(graph.profile_for(checkout), "generic")           # another room never gets tsar's annotations


class Validator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def bad(self, change):
        doc = copy.deepcopy(self.base)
        change(doc)
        return model.validate(doc)

    def test_the_shared_fixture_is_well_formed(self):
        self.assertEqual(model.validate(self.base), [])

    def test_each_kind_of_malformed_document_is_named(self):
        ents, edges = lambda d: d["entities"], lambda d: d["edges"]
        cases = {
            "duplicate id": lambda d: ents(d).append(dict(ents(d)[1])),
            "dangling parent": lambda d: ents(d)[1].update(parent="file:nope"),
            "cycle": lambda d: ents(d)[0].update(parent=ents(d)[1]["id"]),
            "unknown kind": lambda d: ents(d)[1].update(kind="widget"),
            "absolute location": lambda d: ents(d)[2].update(location={"path": "C:/x.py"}),
            "traversal location": lambda d: ents(d)[2].update(location={"path": "a/../b.py"}),
            "bad line": lambda d: ents(d)[2].update(location={"path": "a.py", "line": 0}),
            "dangling edge": lambda d: edges(d)[0].update(target="file:nope"),
            "bad edge kind": lambda d: edges(d)[0].update(kind="calls"),
            "flow edge missing": lambda d: d["flows"][0]["steps"][0].update(edge="edge:gone"),
            "wrong schema": lambda d: d.update(schema=1),
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertTrue(self.bad(change), name)


class RealRepo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        graph._last.clear()
        cls.doc = graph.build(config.REPO, config.ROOM_ARC, "tsar")

    def test_it_is_well_formed_and_every_maintained_claim_holds_against_the_source(self):
        self.assertEqual(model.validate(self.doc), [])
        self.assertEqual([i for i in self.doc["issues"] if i["code"] in ("part-empty", "annotation-missing-path", "flow-unresolved")], [])
        self.assertEqual({f["id"] for f in self.doc["flows"]}, {"flow:message", "flow:approval", "flow:handoff", "flow:screen"})
        self.assertEqual(len([e for e in self.doc["entities"] if e["kind"] == "subsystem"]), len(codemap_parts.PARTS))

    def test_known_positive_imports_routes_and_calls_are_found(self):
        edges = {(e["kind"], e["source"], e["target"]) for e in self.doc["edges"]}
        self.assertIn(("imports", model.file_id("room/server.py"), model.file_id("room/mcp.py")), edges)
        self.assertIn(("imports", model.file_id("web/panels/projectmap.js"), model.file_id("web/codemap/mount.js")), edges)
        state = [e["id"] for e in self.doc["entities"] if e["kind"] == "endpoint" and e["label"] == "GET /api/state" and e["parent"] == model.file_id("room/server.py")]
        self.assertTrue(state)
        self.assertTrue([e for e in self.doc["edges"] if e["kind"] == "http" and e["target"] in state and e["source"] == model.file_id("web/room.js")])
        defs = {e["id"] for e in self.doc["entities"] if e["kind"] == "symbol"}
        self.assertIn(model.symbol_id("room/server.py", "Handler.do_GET"), defs)

    def test_no_test_stub_declares_an_endpoint_and_no_credential_path_is_named(self):
        self.assertFalse([e for e in self.doc["entities"] if e["kind"] == "endpoint" and "/tests/" in "/" + e["location"]["path"]])
        names = json.dumps(self.doc)
        for leak in ("id_rsa", ".ssh", "auth.json"):
            self.assertNotIn(leak, names)

    def test_the_build_meets_its_proposed_budgets_on_this_checkout(self):
        c = self.doc["coverage"]
        self.assertEqual(c["candidates"], c["parsed"] + c["fileOnly"] + c["missing"] + sum(c["skipped"].values()))
        self.assertTrue(self.doc["snapshot"]["complete"], c["skipped"])
        self.assertLess(len(json.dumps(self.doc, separators=(",", ":"))), graph.GRAPH_BYTES)


if __name__ == "__main__":
    unittest.main()
