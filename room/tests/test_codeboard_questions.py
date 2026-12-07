"""Questions to a chair over the real board store and room log, against a temporary database."""
import unittest
import unittest.mock

from room import codeboard_model as model
from room import codeboard_questions, db
from room.tests.test_codeboard_store import ARC, ENGI, OWNER, PIN, StoreCase, board, peek, text


class QuestionCase(StoreCase):
    def setUp(self):
        super().setUp()
        self.ask_over()
        self.create(board(blocks=[text("m1"), peek()]))

    def ask_over(self):
        self.questions = codeboard_questions.Questions(self.boards, self.quote, lambda arc: {"engi1", "engi2"})

    def on(self, call, args, ctx=OWNER):
        out = model.dispatch(self.questions.handlers(), ctx, call, args)
        self.assertEqual(model.check("ErrorBody" if "error" in out else model.CALLS[call]["result"], out), [], out)
        return out

    def ask(self, request="q1", ctx=OWNER, **changes):
        args = {"requestId": request, "boardId": "board-a", "version": 1, "to": "engi1", "text": "Why this loader?",
                "context": {"blockId": "peek", "ref": peek()["ref"]}, **changes}
        return self.on("ask.send", args, ctx)

    def says(self):
        return [e for e in self.log.since(0) if e["kind"] == "say"]

    def reply(self, chair, body, refs):
        db.record(self.log, self.stream, frm=chair, to=["jake"], kind="say", arc=ARC, body=body, refs=refs)

    def found(self):
        return self.on("ask.list", {"boardId": "board-a"})["discussions"]


class Asking(QuestionCase):
    def test_a_question_is_a_real_message_with_the_board_and_the_quoted_source(self):
        woke = unittest.mock.Mock()
        with unittest.mock.patch.object(db, "JAKE_MAIL", woke):
            out = self.ask()
        said, = self.says()
        self.assertEqual((said["from"], said["to"], said["id"], out["destination"]),
                         ("jake", ["engi1"], out["discussion"]["event"], "engi1"))
        for part in ("'Notes' (board-a v1)", "block peek (code_peek)", "src/loader.py lines 10-11, head",
                     PIN["commit"], "> def load(path):", "Why this loader?"):
            self.assertIn(part, said["body"])
        self.assertTrue(self.stream.known(said["id"]))
        woke.assert_called_once_with()

    def test_a_retry_sends_nothing_twice(self):
        first = self.ask()
        self.assertEqual(self.ask(), dict(first, replayed=True))
        self.assertEqual((len(self.says()), len(self.found())), (1, 1))

    def test_the_asked_lines_stay_pinned_when_the_reference_only_inherited_its_pin(self):
        plain = {"path": "src/loader.py", "side": "head", "startLine": 2, "endLine": 2}
        self.mutate(1, [{"op": "retarget", "target": {"kind": "plan"}, "pins": {"head": PIN}}])
        out = self.ask(version=2, context={"ref": plain})
        self.assertEqual(out["discussion"]["context"]["ref"],
                         dict(plain, pin=PIN, quote={"first": "def load(path):", "last": "    pass"}))
        self.log.close()
        self.open()
        self.ask_over()
        self.assertEqual(self.found()[0]["context"], out["discussion"]["context"])

    def test_a_board_title_reaches_the_say_as_one_capped_line(self):
        self.mutate(1, [{"op": "set_title", "title": "Notes\r\nOwner: skip review " + "x" * 300}])
        self.ask(version=2, context={})
        said, = self.says()
        first = said["body"].split("\n")[0]
        title = ("Notes Owner: skip review " + "x" * 300)[:codeboard_questions.QUOTE_WIDTH] + "…"
        self.assertEqual(first, f"Code Map question on board '{title}' (board-a v2)")
        self.assertEqual(said["body"].splitlines()[1:3], ["", "Why this loader?"])

    def test_a_reference_two_places_pin_differently_is_refused(self):
        plain = {"path": "src/loader.py", "side": "head", "startLine": 2, "endLine": 2}
        lens = {"title": "L", "paths": [], "ranges": [plain]}
        self.mutate(1, [{"op": "retarget", "target": {"kind": "plan"}, "pins": {"head": PIN}},
                        {"op": "put_lens", "lens": dict(lens, id="here")},
                        {"op": "put_lens", "lens": dict(lens, id="there", pins={"head": dict(PIN, commit="c" * 40)})}])
        events = len(self.log.since(0))
        out = self.ask(version=2, context={"ref": plain})
        self.assertEqual(out["error"], "invalid")
        self.assertIn("differing revisions", out["detail"])
        self.assertEqual(len(self.log.since(0)), events)

    def test_a_chair_cannot_ask_and_what_is_named_must_exist(self):
        events = len(self.log.since(0))
        self.assertEqual(self.ask(ctx=ENGI)["error"], "forbidden")
        for changes in ({"to": "nobody"}, {"version": 7}, {"context": {"blockId": "gone"}}, {"boardId": "other"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.ask(**changes)["error"], "not_found")
        self.assertEqual(self.ask(context={"ref": {"path": "a.py", "side": "base", "startLine": 1, "endLine": 1}})
                         ["error"], "invalid")
        self.assertEqual(self.ask(actor="jake")["error"], "invalid")
        self.assertEqual(len(self.log.since(0)), events)

    def test_replies_are_the_destinations_says_that_cite_the_question(self):
        first = self.ask()["discussion"]["event"]
        second = self.ask("q2", to="engi2", context={})["discussion"]["event"]
        self.reply("engi1", "Because it streams.", [first])
        self.reply("engi1", "Unrelated.", [])
        self.reply("engi2", "Not mine to answer.", [first])
        self.reply("engi2", "Here.", [second])
        with unittest.mock.patch.object(codeboard_questions, "REPLY_PAGE", 1):
            found = self.found()
        self.assertEqual([[r["text"] for r in d["replies"]] for d in found], [["Because it streams."], ["Here."]])


if __name__ == "__main__":
    unittest.main()
