"""P52-14: POST /api/codeboard over a real listener and a temporary database. Never state\\room.db."""
import base64
import contextlib
import io
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import config, db, runtime, server
from room.server import make_server
from room.store import Store
from room.tests.test_codeboard_runtime import checkout

ARC = "HARNESS_demo"


def board(ident="board-a"):
    return {"schema": 1, "id": ident, "project": {"arc": ARC, "repo": "demo"}, "title": "Notes", "target": {"kind": "plan"},
            "pins": {}, "blocks": [{"id": "m1", "kind": "markdown", "text": "Hello"}], "lenses": []}


class CodeboardRoute(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)       # git's objects are read-only on Windows
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        for patch in (mock.patch.object(config, "ATTACHMENTS", self.dir / "attachments"),
                      mock.patch.object(runtime, "CODEBOARD_RUNTIME", self.dir / "runtime"),
                      mock.patch("room.server.arcid.project", lambda arc: {"repo_root": "C:/demo"} if arc == ARC else None)):
            patch.start()
            self.addCleanup(patch.stop)
        log = db.Log(self.dir / "state" / "room.db")
        self.addCleanup(log.close)
        store = Store()
        self.srv = make_server(store, "tok", port=0)
        built = runtime.codeboard_services(log, store)
        self.srv.codeboard, self.srv.shares = built.handlers, built.shares
        self.url = self.srv.origin = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def post(self, body, headers=None):
        sent = {"Content-Type": "application/json", "X-Room-Token": "tok", "Origin": self.url} if headers is None else headers
        req = urllib.request.Request(self.url + "/api/codeboard", data=json.dumps(body).encode(), headers=sent, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def call(self, name, args, arc=ARC):
        return self.post({"call": name, "arc": arc, "args": args})

    def test_a_board_is_created_edited_and_read_back_as_the_owner(self):
        status, made = self.call("board.create", {"requestId": "r1", "document": board()})
        self.assertEqual((status, made["version"], made["replayed"]), (200, 1, False), made)
        edit = {"requestId": "r2", "boardId": "board-a", "expectedVersion": 1, "ops": [{"op": "set_title", "title": "Edited"}]}
        status, out = self.call("board.mutate", edit)
        self.assertEqual((status, out["version"]), (200, 2), out)
        status, got = self.call("board.get", {"boardId": "board-a"})
        self.assertEqual((status, got["record"]["version"], got["record"]["document"]["title"]), (200, 2, "Edited"), got)
        self.assertEqual(got["record"]["actor"], {"kind": "human", "id": "jake"})
        status, stale = self.call("board.mutate", dict(edit, requestId="r3"))
        self.assertEqual((status, stale["error"], stale["currentVersion"]), (409, "conflict", 2), stale)

    def test_a_refused_call_keeps_the_contracts_error_body_under_its_own_status(self):
        for name, args, status, code in (("board.get", {"boardId": "nobody"}, 404, "not_found"),
                                         ("board.get", {"boardId": "nobody", "actor": "x"}, 400, "invalid"),
                                         ("board.erase", {}, 400, "invalid")):
            got, out = self.call(name, args)
            self.assertEqual((got, out["error"]), (status, code), out)

    def test_the_overview_and_the_structural_compare_are_reached(self):
        repo, base, head = checkout(self.dir)
        with mock.patch("room.server.arcid.project", lambda arc: {"repo_root": str(repo)}):
            status, overview = self.call("map.overview", {})
            self.assertEqual((status, overview["document"]["pins"]), (200, {"head": head}), overview)
            status, compared = self.call("compare.structural", {"base": base, "head": head})
        self.assertEqual((status, [entry["path"] for entry in compared["files"]]), (200, ["extra.py"]), compared)

    def test_the_envelope_takes_exactly_call_arc_and_args_and_a_project_with_a_repo(self):
        good = {"call": "board.list", "arc": ARC, "args": {}}
        self.assertEqual(self.post(good)[0], 200)
        status, out = self.post(dict(good, actor={"kind": "chair", "id": "engi1"}))
        self.assertEqual(status, 400)
        self.assertIn("actor", out["detail"])
        for body in ({"call": "board.list", "arc": ARC}, [good], dict(good, call=1), dict(good, arc="")):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post(dict(good, arc="HARNESS_other"))[0], 404)
        self.srv.codeboard = None
        self.assertEqual(self.post(good)[0], 503)

    def test_only_the_page_reaches_it(self):
        good = {"call": "board.list", "arc": ARC, "args": {}}
        for headers in ({"Origin": self.url}, {"X-Room-Token": "tok"}, {"X-Room-Token": "tok", "Origin": "http://127.0.0.1:1"}):
            self.assertEqual(self.post(good, headers)[0], 403, headers)

    def get(self, path, method="GET"):
        """With no token and no Origin, as anyone holding a link would ask."""
        try:
            with urllib.request.urlopen(urllib.request.Request(self.url + path, method=method), timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()

    def test_a_published_share_opens_by_its_handle_alone_until_it_is_revoked(self):
        self.call("board.create", {"requestId": "r1", "document": board()})
        status, made = self.call("share.publish", {"requestId": "r2", "boardId": "board-a", "version": 1})
        self.assertEqual(status, 200, made)
        url = made["share"]["url"]
        status, headers, page = self.get(url)
        self.assertEqual((status, headers["Referrer-Policy"]), (200, "no-referrer"))
        self.assertNotIn(b"room-token", page)
        self.assertEqual(json.loads(self.get(url + "/payload")[2])["document"]["id"], "board-a")
        self.assertEqual(self.get(url, "HEAD")[::2], (200, b""))
        self.assertEqual(self.get("/share/_assets/room.css")[0], 200)
        self.call("share.revoke", {"requestId": "r3", "shareId": made["share"]["id"]})
        self.assertEqual((self.get(url)[0], self.get(url + "/payload")[0]), (404, 404))

    def test_a_share_link_is_never_written_to_the_log(self):
        handler = server.Handler.__new__(server.Handler)
        for target in ("/share/the-secret-handle/payload", "http://host/share/the-secret-handle"):
            handler.command, handler.path = "POST", target
            with contextlib.redirect_stderr(io.StringIO()) as said:
                handler._log(404)
            self.assertIn("POST /share/... 404", said.getvalue(), target)
            self.assertNotIn("the-secret-handle", said.getvalue(), target)

    def test_only_a_call_that_carries_a_file_may_be_larger_than_an_ordinary_post(self):
        data = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"p" * config.BODY_MAX_BYTES).decode()
        args = {"requestId": "r1", "name": "shot.png", "mediaType": "image/png", "base64": data}
        status, out = self.call("asset.put", args)
        self.assertEqual((status, out["asset"]["size"]), (200, config.BODY_MAX_BYTES + 8), out)
        status, out = self.call("board.list", {"query": "q" * config.BODY_MAX_BYTES})
        self.assertEqual(status, 413, out)
        self.assertIn("board.list", out["detail"])


if __name__ == "__main__":
    unittest.main()
