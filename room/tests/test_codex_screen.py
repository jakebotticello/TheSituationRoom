"""G52: a Codex chair's read-only Screen, in the files the stream chairs' Screen uses."""
import contextlib
import io
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from room import codex, feed, stream_view


def item(kind, **kw):
    return {"item": dict(type=kind, id="i1", **kw), "turnId": "t1"}


class Text(unittest.TestCase):
    def text(self, method, params):
        return codex.screen_text("cx1", method, params, 3)

    def test_a_started_command_and_its_finish_are_two_lines(self):
        start = self.text("item/started", item("commandExecution", command="git status"))
        self.assertIn("commandExecution", start)
        self.assertIn("git status", start)
        done = self.text("item/completed", item("commandExecution", command="git status", status="completed", exitCode=0))
        self.assertIn("completed exit 0", done)

    def test_the_chairs_words_and_the_users_turn_show(self):
        self.assertEqual(self.text("item/completed", item("agentMessage", text=" hello ")), "hello\n")
        self.assertIn("▶ do it", self.text("item/completed", item("userMessage", content=[{"type": "text", "text": "do it"}])))

    def test_a_turn_boundary_and_a_failure_show_and_a_failure_is_red(self):
        self.assertIn("turn started", self.text("turn/started", {"turn": {"id": "t1"}}))
        bad = self.text("error", {"error": {"message": "boom"}, "willRetry": False})
        self.assertIn("boom", bad)
        self.assertIn(stream_view.RED, bad)

    def test_what_the_log_does_not_hold_shows_nothing(self):
        self.assertIsNone(self.text("item/agentMessage/delta", {"delta": "x"}))
        self.assertIsNone(self.text("item/started", item("reasoning")))

    def test_mail_to_oc_is_not_the_chairs_screen(self):
        row = {"to": ["@OC"], "kind": "say", "body": "x", "meta": {"event": "recovery"}}
        with mock.patch.object(codex, "room_events", return_value=[row]):
            self.assertIsNone(self.text("whatever", {}))


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_the_screen_lands_in_the_generation_dir_and_reads_back(self):
        view = codex.open_screen("cx1", 3, chairs=self.tmp.name)
        self.assertEqual(pathlib.Path(view.dir), pathlib.Path(self.tmp.name) / "cx1" / "g3")
        codex.show_screen(view, "cx1", "item/completed", item("agentMessage", text="hi"), 3)
        chunk = feed.read(view.dir, None)
        self.assertIn(b"hi", __import__("base64").b64decode(chunk["data"]))

    def test_a_failing_view_is_one_loud_line_and_never_raises(self):
        view = SimpleNamespace(show=mock.Mock(side_effect=OSError("disk")))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            codex.show_screen(view, "cx1", "item/completed", item("agentMessage", text="hi"), 3)
        self.assertIn("dropped a item/completed", out.getvalue())

    def test_a_screen_that_cannot_open_is_none_with_a_loud_line(self):
        out = io.StringIO()
        with mock.patch.object(codex.stream_view, "View", side_effect=OSError("denied")), contextlib.redirect_stdout(out):
            self.assertIsNone(codex.open_screen("cx1", 3, chairs=self.tmp.name))
        self.assertIn("could not open", out.getvalue())


class Pane(unittest.TestCase):
    def test_a_codex_chair_answers_as_a_read_only_pane_and_keys_are_refused(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        view = codex.open_screen("cx1", 3, chairs=tmp.name)
        ref = SimpleNamespace(handle=SimpleNamespace(screen=view), generation=3)

        class Occ:
            def ref(self, chair, role="current"):
                return ref if chair == "cx1" else None

            @contextlib.contextmanager
            def current_ref(self, chair, generation, act):
                yield ref

            def chair_lock(self, chair):
                return contextlib.nullcontext()

        pane = feed.pane_of(Occ(), "cx1")
        self.assertEqual((pane["dir"], pane["generation"]), (str(view.dir), 3))
        self.assertEqual(feed.pane_at(Occ(), "cx1", 3)["dir"], str(view.dir))
        with mock.patch.object(feed.shim, "keys", side_effect=AssertionError("typed into a Codex chair")):
            with self.assertRaises(feed.FeedError) as cm:
                feed.keys(Occ(), "cx1", 3, "x")
        self.assertIn("read-only", str(cm.exception))
        with self.assertRaises(feed.FeedError):
            feed.pane_of(Occ(), "nobody")


if __name__ == "__main__":
    unittest.main()
