"""GET /api/projectmap?view=diff and POST /api/diff/comment (oc#148), over a real git repo with a real linked worktree.
The owner's note on one added line reaches the chair the Desk bound to that worktree, as a plain say carrying file:line and the
quoted line. Every refusal writes nothing: no bound chair, a chair no longer seated, a stale snapshot, a line that is not
an added line, an unhandled key, a worktree git does not list, and a request without the room's Origin.
"""
import json
import pathlib
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from room import db, mcp, roomconfig, server, worktrees
from room.server import make_server
from room.store import Store

ARC = "T_arc"
SEATED = '[chairs.c2]\nvendor = "claude"\nroles = ["ENG"]\n'


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


class DiffComment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.repo, self.wt = root / "repo", root / "wt one"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "b.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "first")
        git(self.repo, "worktree", "add", "-q", "--detach", str(self.wt))
        (self.wt / "b.py").write_text("one\ntwo\nnew A\nthree\n", encoding="utf-8")      # new A is line 3
        self.name = next(p for p in worktrees.projectmap.dirs(self.repo) if p.endswith("wt one"))
        for patcher in (mock.patch.object(worktrees, "PATH", root / "owners.json"),
                        mock.patch.object(worktrees, "root", return_value=worktrees.resolve.real(str(root))),       # `wt one` sits directly under it
                        mock.patch.object(server.arcid, "project", return_value={"repo_root": str(self.repo)})):
            patcher.start()
            self.addCleanup(patcher.stop)
        was = roomconfig.freeze(roomconfig.parse(SEATED))
        self.addCleanup(roomconfig.freeze, was)
        self.store = Store()
        self.log = db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.srv = make_server(self.store, "tok", port=0, room=mcp.Room(self.store, self.log, ARC))
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def call(self, path, body=None, origin=True):
        headers = {"Content-Type": "application/json", "X-Room-Token": "tok", **({"Origin": self.url} if origin else {})}
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET", headers=headers,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def diff(self):
        q = urllib.parse.urlencode({"view": "diff", "arc": ARC, "worktree": self.name})
        return self.call("/api/projectmap?" + q)

    def comment(self, **over):
        status, view = self.diff()
        body = {"arc": ARC, "worktree": self.name, "file": "b.py", "line": 3, "snapshot": view["snapshot"], "body": "why?"}
        return self.call("/api/diff/comment", {**body, **over})

    def bind(self, chair="c2"):
        worktrees.bind(self.repo, self.name, chair, "dsk")

    def test_the_diff_view_names_the_bound_chair_or_none(self):
        status, out = self.diff()
        self.assertEqual((status, out["chair"], [f["path"] for f in out["files"]]), (200, None, ["b.py"]))
        self.bind()
        self.assertEqual(self.diff()[1]["chair"], "c2")

    def test_a_comment_reaches_the_bound_chair_with_file_line_and_the_quoted_line(self):
        self.bind()
        status, out = self.comment()
        self.assertEqual((status, out["to"], out["kind"], out["file"], out["line"]), (200, ["c2"], "say", "b.py", 3))
        (ev,) = self.log.since(0)
        self.assertEqual((ev["from"], ev["to"], ev["id"]), ("jake", ["c2"], out["id"]))
        self.assertEqual(ev["body"], f"Diff comment on {self.name}\nb.py:3\n> new A\n\nwhy?")

    def test_a_worktree_with_no_bound_chair_is_refused_and_nothing_is_written(self):
        status, out = self.comment()
        self.assertEqual(status, 409)
        self.assertIn("no chair is bound", out["detail"])
        self.assertEqual(self.log.since(0), [])

    def test_a_chair_no_longer_seated_is_refused(self):
        self.bind()
        roomconfig.freeze(roomconfig.parse('[chairs.c9]\nvendor = "claude"\nroles = ["ENG"]\n'))
        status, out = self.comment()
        self.assertEqual(status, 409)
        self.assertIn("no longer a seated chair", out["detail"])
        self.assertEqual(self.log.since(0), [])

    def test_a_stale_snapshot_is_refused(self):
        self.bind()
        status, view = self.diff()
        (self.wt / "b.py").write_text("one\ntwo\nnew A\nthree\nnew B\n", encoding="utf-8")     # the diff moved on
        status, out = self.call("/api/diff/comment", {"arc": ARC, "worktree": self.name, "file": "b.py", "line": 3,
                                                       "snapshot": view["snapshot"], "body": "why?"})
        self.assertEqual(status, 409)
        self.assertIn("diff changed", out["detail"])
        self.assertEqual(self.log.since(0), [])

    def test_a_line_that_is_not_an_added_line_is_refused(self):
        self.bind()
        for file, line in (("b.py", 2), ("b.py", 1), ("b.py", 99), ("other.py", 3)):     # context, context, absent, other file
            with self.subTest(file=file, line=line):
                status, out = self.comment(file=file, line=line)
                self.assertEqual(status, 400)
                self.assertIn("not an added line", out["detail"])
        self.assertEqual(self.log.since(0), [])

    def test_an_unhandled_key_and_a_bad_shape_are_400_by_name(self):
        self.bind()
        for over, word in (({"chair": "c9"}, "chair"), ({"line": "3"}, "line"), ({"line": True}, "line"),
                           ({"body": "  "}, "body"), ({"snapshot": ""}, "snapshot")):
            with self.subTest(over=over):
                status, out = self.comment(**over)
                self.assertEqual(status, 400)
                self.assertIn(word, out["detail"])
        self.assertEqual(self.log.since(0), [])

    def test_a_worktree_git_does_not_list_is_refused(self):
        status, out = self.comment(worktree="nowhere")
        self.assertEqual(status, 400)
        self.assertIn("not a worktree", out["detail"])

    def test_a_post_without_the_rooms_origin_is_refused(self):
        self.bind()
        status, view = self.diff()
        status, out = self.call("/api/diff/comment", {"arc": ARC, "worktree": self.name, "file": "b.py", "line": 3,
                                                       "snapshot": view["snapshot"], "body": "why?"}, origin=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.log.since(0), [])


if __name__ == "__main__":
    unittest.main()
