"""test_codeboard_runtime.py v1.0: runtime service wiring against temporary databases."""
import ast
import inspect
import json
import pathlib
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from room import codeboard_model as model
from room import config, db, mcp, roomconfig, runtime
from room.store import Store

ARC = "HARNESS_demo"
OWNER = model.Ctx(ARC, {"kind": "human", "id": "jake"})


def board(blocks):
    return {"schema": 1, "id": "board-a", "project": {"arc": ARC, "repo": "demo"}, "title": "Notes", "target": {"kind": "plan"},
            "pins": {}, "blocks": blocks, "lenses": []}


def peek(pin):
    return {"id": "peek", "kind": "code_peek", "ref": {"path": "loader.py", "side": "head", "startLine": 1, "endLine": 2,
                                                       "pin": pin}}


def checkout(directory):
    """A two-commit repository at directory/demo -> (its path, the first commit's Rev, the second's)."""
    repo = directory / "demo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *args], capture_output=True, check=True, text=True).stdout.strip()

    git("init", "-q")
    revs = []
    for name, data in (("loader.py", b"import os\nVALUE = 1\n"), ("extra.py", b"MORE = 2\n")):
        (repo / name).write_bytes(data)
        git("add", "-A")
        git("commit", "-q", "-m", name)
        revs.append({"repo": "demo", "commit": git("rev-parse", "HEAD")})
    return (repo, *revs)


class CodeboardWiring(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)       # git's objects are read-only on Windows
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        for patch in (mock.patch.object(config, "ATTACHMENTS", self.dir / "attachments"),
                      mock.patch.object(runtime, "CODEBOARD_RUNTIME", self.dir / "runtime")):     # nothing staged there
            patch.start()
            self.addCleanup(patch.stop)
        self.held = {}

    def boot(self):
        log = db.Log(self.dir / "state" / "room.db")
        self.addCleanup(log.close)
        self.store = Store()
        built = runtime.codeboard_services(log, self.store)
        self.built = built
        self.tool, self.held["codeboard"], self.held["languages"] = built.tool, built.semantic, built.languages
        return log, built.handlers

    def test_a_saved_board_is_there_after_a_restart(self):
        log, handlers = self.boot()
        made = model.dispatch(handlers, OWNER, "board.create",
                              {"requestId": "r1", "document": board([{"id": "m1", "kind": "markdown", "text": "Hello"}])})
        self.assertEqual(made.get("version"), 1, made)
        log.close()
        _, handlers = self.boot()
        got = model.dispatch(handlers, OWNER, "board.get", {"boardId": "board-a"})
        self.assertEqual(got["record"]["document"], made["stored"]["document"], got)

    def project(self, record):
        patch = mock.patch.object(runtime.arcid, "project", lambda arc: record)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_source_reference_is_quoted_from_the_arcs_repository_under_its_folder_name(self):
        self.project({"repo_root": str(checkout(self.dir)[0]), "project_name": "Renamed Later"})
        _, handlers = self.boot()
        head = model.dispatch(handlers, OWNER, "target.resolve", {"requestId": "r1", "request": {"kind": "plan"}})["pins"]["head"]
        self.assertEqual(head["repo"], "demo", head)
        made = model.dispatch(handlers, OWNER, "board.create", {"requestId": "r2", "document": board([peek(head)])})
        self.assertEqual([(q["first"], q["last"]) for q in made["quotes"]], [("import os", "VALUE = 1")], made)

    def test_an_arc_with_no_repository_refuses_a_source_reference_and_saves_nothing(self):
        self.project(None)
        _, handlers = self.boot()
        out = model.dispatch(handlers, OWNER, "board.create",
                             {"requestId": "r1", "document": board([peek({"repo": "demo", "commit": "b" * 40})])})
        self.assertEqual(out["error"], "not_found", out)
        self.assertEqual(model.dispatch(handlers, OWNER, "board.list", {})["boards"], [])

    def test_a_chair_writes_a_board_with_the_room_tool_and_a_person_asks_a_chair_of_that_arc(self):
        cfg = roomconfig.RoomConfig(chairs={name: roomconfig.Chair("claude", roles=("ENG",), arc=arc)
                                            for name, arc in (("engi1", ARC), ("engi2", "HARNESS_other"))})
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(cfg))
        log, handlers = self.boot()
        room = mcp.Room(Store(), log, ARC)
        room.codeboard = self.tool
        made = room.call("engi1", "codeboard", {"call": "board.create", "args": {
            "requestId": "r1", "document": board([{"id": "m1", "kind": "markdown", "text": "Hello"}])}})
        self.assertEqual(made.get("version"), 1, made)
        seen = model.dispatch(handlers, OWNER, "activity.list", {"boardId": "board-a"})
        self.assertEqual([said["actor"] for said in seen["activities"]], [{"kind": "chair", "id": "engi1"}], seen)
        question = {"boardId": "board-a", "version": 1, "context": {}, "text": "Why?"}
        elsewhere = model.dispatch(handlers, OWNER, "ask.send", dict(question, requestId="q1", to="engi2"))
        self.assertEqual(elsewhere["error"], "not_found", elsewhere)
        asked = model.dispatch(handlers, OWNER, "ask.send", dict(question, requestId="q2", to="engi1"))
        self.assertEqual(asked.get("destination"), "engi1", asked)

    def test_the_overview_and_the_structural_compare_are_served_and_name_an_unstaged_runtime(self):
        repo, base, head = checkout(self.dir)
        self.project({"repo_root": str(repo)})
        _, handlers = self.boot()
        node = str(runtime.CODEBOARD_RUNTIME / "node" / "node.exe")
        worker = str(runtime.CODEBOARD_RUNTIME / "semantic" / "worker.mjs")
        overview = model.dispatch(handlers, OWNER, "map.overview", {})
        self.assertEqual(overview["document"]["pins"], {"head": head}, overview)
        self.assertIn(f"2 files not parsed (unavailable: no semantic runtime (missing {node}, {worker}))",
                      overview["coverage"]["notes"])
        compared = model.dispatch(handlers, OWNER, "compare.structural", {"base": base, "head": head})
        self.assertEqual([(f["path"], f["mode"]) for f in compared["files"]], [("extra.py", "raw")], compared)
        self.assertIn(node, compared["files"][0]["reason"])

    def test_each_overview_leaves_one_room_row_of_its_cost_and_a_row_that_cannot_be_written_changes_nothing(self):
        repo, _, head = checkout(self.dir)
        self.project({"repo_root": str(repo)})
        log, handlers = self.boot()

        def rows():
            found = log.transact(lambda tx: tx.query("SELECT arc, kind, meta_json FROM events"))
            metas = [(arc, kind, json.loads(meta)) for arc, kind, meta in found if meta]
            return [row for row in metas if row[2].get("event") == "codeboard_map_read"]

        overview = model.dispatch(handlers, OWNER, "map.overview", {})
        (arc, kind, meta), = rows()
        self.assertEqual((arc, kind, meta["actor"], meta["head"], meta["cache"], meta["dirs"], meta["reads"]),
                         (ARC, "system", OWNER.actor, head, "miss", 1, 2))
        with mock.patch.object(db, "record", side_effect=RuntimeError("no room")):
            self.assertEqual(model.dispatch(handlers, OWNER, "map.overview", {}), overview)
        self.assertIn("RuntimeError: no room", self.store.errors["codeboard_map_read"]["detail"])
        self.assertEqual(len(rows()), 1)

    def test_the_language_services_are_served_and_name_an_unstaged_runtime(self):
        repo, _, head = checkout(self.dir)
        self.project({"repo_root": str(repo)})
        _, handlers = self.boot()
        servers = model.dispatch(handlers, OWNER, "lsp.status", {"rev": head})["servers"]
        self.assertTrue(servers)
        for row in servers:
            self.assertEqual((row["state"], row["detail"]),
                             ("unavailable", "the language runtime is not installed: 'node/node.exe' is missing"), row)

    def test_memory_roots_uses_the_same_owners_as_the_bound_handlers(self):
        self.boot()
        self.assertIs(self.built.overview, self.built.handlers["map.overview"].__self__)
        self.assertIs(self.built.presence, self.built.handlers["activity.list"].__self__)
        tree = ast.parse(inspect.getsource(runtime._boot))
        assignment = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                          and any(isinstance(target, ast.Attribute) and target.attr == "memory_roots_reader"
                                  for target in node.targets))
        sizing, room, fleet = mock.Mock(), mock.Mock(), mock.Mock()
        reader = eval(compile(ast.Expression(body=assignment.value), runtime.__file__, "eval"),
                      {"mem_stage1": sizing, "room": room, "fleet": fleet, "code": self.built})
        self.assertIs(reader(), sizing.read.return_value)
        sizing.read.assert_called_once_with(room, fleet, self.built.languages,
                                            overview=self.built.overview, presence=self.built.presence)

    def test_a_stop_closes_the_semantic_workers_and_the_language_servers_before_the_listener(self):
        self.boot()
        names = [name for name, _ in runtime.RELEASE]
        for name in ("codeboard", "languages"):
            self.assertLess(names.index(name), names.index("srv"))
        with mock.patch.object(self.held["codeboard"], "close") as workers, \
                mock.patch.object(self.held["languages"], "close") as servers:
            self.assertTrue(runtime._release(threading.Event(), self.held))
        workers.assert_called_once_with()
        servers.assert_called_once_with()

    def test_boot_hands_the_bound_server_the_handlers_and_both_listeners_the_shares(self):
        src = inspect.getsource(runtime._boot)                       # source pin, as test_runtime's BootWiring: nothing boots a room
        made = src.index("code = codeboard_services(log, store)")
        held = src.index('held["codeboard"], held["languages"] = code.semantic, code.languages')
        self.assertLess(src.index('held["srv"] = srv'), made)
        self.assertLess(made, held)
        self.assertLess(held, src.index("srv.codeboard, room.codeboard, srv.shares = code.handlers, code.tool, code.shares"))
        self.assertIn('args=("codeboard_lsp", 60, sweep_caches, store, stop)', src)
        self.assertLess(held, src.index("remote.start(store, room, seating, srv.shares)"))

    def test_existing_maintenance_callback_sweeps_both_vendor_tailers(self):
        # Compile only the actual callback, so this exercises its wiring without booting a daemon.
        tree = ast.parse(inspect.getsource(runtime._boot))
        callback = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "sweep_caches")
        scope = {name: mock.Mock() for name in ("code", "adapter", "codex")}
        exec(compile(ast.Module(body=[callback], type_ignores=[]), runtime.__file__, "exec"), scope)
        scope["sweep_caches"]()
        scope["code"].languages.sweep.assert_called_once_with()
        scope["code"].presence.sweep.assert_called_once_with()
        scope["adapter"].ClaudeAdapter.TAILER.sweep.assert_called_once_with()
        scope["codex"].CodexAdapter.TAILER.sweep.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
