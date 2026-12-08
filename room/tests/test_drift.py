"""P13-6, the handoff drift review (room/drift.py; oc room:119420, 119492; cxs2 room:119417): an OC's handoff is checked
against its cited sources by a reviewer from the other vendor BEFORE it files, the verdicts go in the rendered document,
a quote must be literally in its source, and every failure files the document unverified. Fake reviewers only: no
live model call.

    python -m unittest room.tests.test_drift
"""
import io
import json
import pathlib
import shutil
import subprocess
import threading
import unittest
from unittest import mock

from room import board, config, drift, ledger, mcp, models, roomconfig
from room.occupancy import Principal
from room.store import Store
from room.tests import codex_pin, test_requests

_FULL = mock.patch.object(config, "CODEX_PIN", {"exe": "C:/codex/codex.exe"})      # full review mode (P49-8): a default Codex build is pinned


def setUpModule():
    _FULL.start()


def tearDownModule():
    _FULL.stop()

ARC = test_requests.ARC


class Pure(unittest.TestCase):
    def test_refs_are_room_ids_and_shas_never_words_or_counts(self):
        self.assertEqual(drift.refs_in("room:12 defaced 1549 then accd632, room:12 again and deadbeef"),
                         ["room:12", "accd632"])

    def test_claims_are_this_generations_live_notes_and_the_next_lines_that_cite(self):
        note = lambda i, chair="oc", g=3, none=False, sup=(), retire=False: {
            "id": f"room:{i}", "chair": chair, "generation": g, "none": none, "ruling": f"r{i}",
            "refs": [f"room:{i - 1}"], "supersedes": list(sup), "retire": retire}
        p = {"notes": [note(5), note(6, g=2), note(7, chair="cc1"), note(8, none=True), note(9), note(10, sup=["room:9"])]}
        got = drift.claims(p, "oc", 3, "land accd632 first\nno refs here\nthen room:40")
        self.assertEqual([(c["where"], c["refs"]) for c in got],
                         [("room:5", ["room:4"]), ("room:10", ["room:9"]), ("next", ["accd632"]), ("next", ["room:40"])])

    def test_claims_cover_only_rows_after_the_previous_handoffs_mark_and_never_a_tombstone(self):
        """Owner room:134064: the fact-check reads this chair's rows written this generation, after its previous handoff's
        high-water mark; older rows and other chairs' rows are never re-checked."""
        note = lambda i, chair="oc", retire=False: {"id": f"room:{i}", "chair": chair, "generation": 3, "none": False,
                                                    "ruling": f"r{i}", "refs": [], "supersedes": [], "retire": retire}
        p = {"notes": [note(5), note(12), note(13, chair="cc1"), note(14, retire=True)]}
        got = drift.claims(p, "oc", 3, "", after=10)
        self.assertEqual([c["where"] for c in got], ["room:12"])
        self.assertEqual([c["where"] for c in drift.claims(p, "oc", 3, "")], ["room:5", "room:12"], "no mark: all of its own")

    def test_a_quote_not_in_its_source_drops_to_unsupported(self):
        cl = [{"where": "next", "text": "P9-1 landed", "refs": ["room:1", "room:2"]},
              {"where": "next", "text": "it was delivered", "refs": ["room:3"]},
              {"where": "next", "text": "no row", "refs": ["room:1"]}]
        src = {"room:1": "dsk to room (say):\nP9-1 landed as abc1234", "room:2": "oc to room (say):\nP9-1 is not landed",
               "room:3": "x1 to room (say):\nit was requested"}                          # sources() opens each with its header
        rows = [{"claim": 1, "source": "room:1", "verdict": "checked", "quote": "P9-1 landed as abc1234"},
                {"claim": 1, "source": "room:2", "verdict": "contradicted", "quote": "P9-1 is not landed"},
                {"claim": 2, "source": "room:3", "verdict": "checked", "quote": "it was delivered"},    # invented
                {"claim": 2, "source": "room:3", "verdict": "checked", "quote": "was"},                 # in it, too short
                {"claim": 3, "source": "room:9", "verdict": "checked", "quote": "x"},                   # not its ref
                {"claim": 7, "source": "room:1", "verdict": "checked", "quote": "P9-1"}]               # no such claim
        got = drift.judge(cl, src, rows)
        self.assertEqual([(c["verdict"], c["source"]) for c in got],
                         [("contradicted", "room:2"), ("unsupported", "room:3"), ("unsupported", None)])
        self.assertEqual(got[1]["quote"], "", "an invented quote never reaches the document")

    def test_a_quote_of_the_rooms_header_or_cut_marker_is_not_evidence(self):
        """cc1#5: sources() builds a header line and a cut marker around the source's own text; quoting either is unsupported."""
        cl = [{"where": "next", "text": "oc said it landed", "refs": ["room:1", "abc1234f"]}]
        src = {"room:1": "oc to eng_cc5 (say):\nthe body says nothing of that", "abc1234f": "commit abc1234f0000\nthe diff\n[cut at 99 bytes]"}
        for source, quote in (("room:1", "oc to eng_cc5 (say):"), ("abc1234f", "commit abc1234f0000"), ("abc1234f", "[cut at 99 bytes]"),
                              ("room:1", "oc to eng_cc5 (say):\nthe body says")):
            with self.subTest(quote=quote):
                got = drift.judge(cl, src, [{"claim": 1, "source": source, "verdict": "checked", "quote": quote}])
                self.assertEqual((got[0]["verdict"], got[0]["quote"]), ("unsupported", ""))
        got = drift.judge(cl, src, [{"claim": 1, "source": "room:1", "verdict": "checked", "quote": "the body says nothing"}])
        self.assertEqual(got[0]["verdict"], "checked", "the source's own text still proves a claim")

    def test_sources_read_the_store_and_git_and_say_what_they_could_not(self):
        store = Store()
        store.upsert_event({"id": "room:5", "ts": "t", "arc": ARC, "from": "x1", "to": ["room"], "kind": "say",
                            "subject": "", "body": "the body", "refs": [], "meta": {},
                            "source": {"type": "room", "rowid": 5}})
        git = lambda *a: "commit abc1234f\nthe diff" if a[-1] == "abc1234f" else None
        got = drift.sources(store, ["room:5", "room:999999", "abc1234f", "0123abc", "relay:x"], git)
        self.assertEqual(got["room:5"], "x1 to room (say):\nthe body")
        self.assertEqual(got["abc1234f"], "commit abc1234f\nthe diff")
        self.assertEqual([got["room:999999"], got["0123abc"], got["relay:x"]], [None, None, None])
        with mock.patch.object(config, "DRIFT_SOURCE_BYTES", 10):
            self.assertIn("[cut at 10 bytes]", drift.sources(store, ["abc1234f"], git)["abc1234f"])
        with mock.patch.object(config, "DRIFT_PROMPT_BYTES", 20):
            self.assertIsNone(drift.sources(store, ["abc1234f"], git)["abc1234f"], "past the prompt budget")

    def test_the_rendered_review_keeps_the_document_under_its_cap(self):
        big = lambda i: {"id": f"room:{i}", "chair": "oc", "generation": 1, "none": False, "ruling": "r" * 400,
                         "why": "w", "refs": [f"room:{i}"], "supersedes": [], "from": "oc", "ts": "t", "canon": None,
                         "retire": False, "roles": []}
        rows = [{"item": f"oc#{i}", "lede": "l" * 400, "state": "tobuild", "owner": "oc", "evidence": "room:1",
                 "next": "n" * 400, "touched": set(), "at": i} for i in range(80)]
        p = {"arc": ARC, "cursor": 1, "notes": [big(i) for i in range(80)], "rows": rows}
        lines = [f"- contradicted · room:{i} · " + "c" * 400 for i in range(80)]
        text = ledger.render(p, "oc", 1, "n" * config.NEXT_BYTES, drift=("## Drift review (x, advisory)", lines))
        self.assertLessEqual(len(text.encode("utf-8")), config.HANDOFF_BYTES)
        self.assertIn("review lines omitted", text)
        self.assertLess(text.index("## Drift review"), text.index("## Notes this generation"))


class Limited(unittest.TestCase):
    """P49-8: with no default Codex build pinned the handoff check runs on claude, another underlying model, and the heading says so."""
    CLAIM = {"verdict": "checked", "where": "next", "text": "t", "source": None, "quote": ""}

    def test_the_reviewer_is_claude_on_another_base_when_no_codex_build_is_pinned(self):
        with mock.patch.object(config, "CODEX_PIN", {}):
            self.assertEqual(drift.reviewer_for("no_such_chair"), ("claude", config.DRIFT_MODELS["claude"]))      # the author's claude default is opus

    def test_a_codex_only_machine_is_reviewed_by_codex_on_another_base_even_with_a_pin(self):
        with mock.patch.object(config, "CODEX_PIN", {"exe": "C:/codex/codex.exe"}), mock.patch.object(config, "VENDORS", "codex"):
            vendor, model = drift.reviewer_for("no_such_chair")
        self.assertEqual((vendor, model), ("codex", models.reviewer_model("codex", models.fallback("codex"))))

    def test_the_heading_is_labelled_limited_only_for_a_limited_review(self):
        head, _ = drift.section({"reviewer": "claude claude-sonnet-5-5", "limited": True, "claims": [self.CLAIM]})
        self.assertIn("advisory, LIMITED: same vendor, different model", head)
        head, _ = drift.section({"reviewer": "codex gpt-6.1-sol", "limited": False, "claims": [self.CLAIM]})
        self.assertNotIn("LIMITED", head)


class Runners(unittest.TestCase):
    def test_git_reads_a_huge_commit_only_to_the_source_bound(self):
        """cxqc room:120354, oc room:120371: past DRIFT_SOURCE_BYTES git is stopped, never read whole."""
        class Proc:
            def __init__(self, out, rc=0):
                self.stdout, self.rc, self.killed = io.BytesIO(out), rc, False

            def kill(self):
                self.killed = True

            def wait(self):
                return 1 if self.killed else self.rc
        procs = []

        def popen(out, rc=0):
            return lambda *a, **kw: procs.append(Proc(out, rc)) or procs[-1]
        git = drift.git_in(".")
        with mock.patch.object(config, "DRIFT_SOURCE_BYTES", 10):
            with mock.patch.object(drift.subprocess, "Popen", popen(b"x" * 10_000)):
                self.assertEqual(git("show", "abc1234f"), "x" * 11, "one byte past the bound, no more")
            self.assertTrue(procs[-1].killed)
            with mock.patch.object(drift.subprocess, "Popen", popen(b"small")):
                self.assertEqual(git("show", "abc1234f"), "small")
            self.assertFalse(procs[-1].killed)
            with mock.patch.object(drift.subprocess, "Popen", popen(b"", rc=128)):
                self.assertIsNone(git("show", "0123abc"))

    def test_codex_with_no_pinned_build_is_a_named_review_error_and_runs_nothing(self):
        ran = []
        with mock.patch.dict(drift.codex.MANIFEST, {"exe": None}), self.assertRaisesRegex(drift.ReviewError, "no Codex build is pinned"):
            drift.run_codex("m", "p", 1, run=lambda *a, **k: ran.append(a))
        self.assertEqual(ran, [])

    def test_codex_runs_the_probed_command_with_the_prompt_on_stdin(self):
        codex_pin.use(self)
        seen = {}

        def run(argv, **kw):
            seen.update(argv=argv, input=kw["input"], timeout=kw["timeout"],
                        schema=json.loads(pathlib.Path(argv[argv.index("--output-schema") + 1]).read_text("utf-8")))
            rows = json.dumps({"rows": [{"claim": 1, "source": "room:1", "verdict": "checked", "quote": "q"}]})
            out = "\n".join([json.dumps({"type": "thread.started"}), "not json",
                             json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": rows}}),
                             json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1}})])
            return subprocess.CompletedProcess(argv, 0, out, "")
        got = drift.run_codex("gpt-6-sol", "PROMPT", 42, run=run)
        self.assertEqual(got, [{"claim": 1, "source": "room:1", "verdict": "checked", "quote": "q"}])
        a = seen["argv"]
        self.assertEqual(a[0], drift.codex.MANIFEST["exe"])
        for flag in ("--skip-git-repo-check", "--ignore-user-config", "--ephemeral", "--json"):
            self.assertIn(flag, a)
        self.assertEqual((a[a.index("-s") + 1], a[a.index("-m") + 1], a[-1]), ("read-only", "gpt-6-sol", "-"))
        self.assertEqual((seen["input"], seen["timeout"], seen["schema"]), ("PROMPT", 42, drift.SCHEMA))

    def test_codex_failures_say_why(self):
        codex_pin.use(self)
        fail = lambda argv, **kw: subprocess.CompletedProcess(argv, 2, "", "boom")
        with self.assertRaisesRegex(drift.ReviewError, "codex exec exited 2: boom"):
            drift.run_codex("m", "p", 1, run=fail)
        silent = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, json.dumps({"type": "turn.completed"}), "")
        with self.assertRaisesRegex(drift.ReviewError, "no answer"):
            drift.run_codex("m", "p", 1, run=silent)

    def test_claude_runs_with_no_tools_and_reads_the_structured_output(self):
        seen = {}

        def run(argv, **kw):
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, json.dumps({"is_error": False, "result": "",
                                                                     "structured_output": {"rows": []}}), "")
        with mock.patch.object(drift.cli_path, "find", return_value="claude.exe"):
            self.assertEqual(drift.run_claude("claude-sonnet-5-5", "p", 5, run=run), [])
        a = seen["argv"]
        self.assertEqual((a[a.index("--tools") + 1], a[a.index("--model") + 1]), ("", "claude-sonnet-5-5"))
        for flag in ("-p", "--safe-mode", "--strict-mcp-config", "--no-session-persistence"):
            self.assertIn(flag, a)


class Release(test_requests.Rig):
    def test_the_activation_hook_runs_off_the_chair_lock(self):
        """VAL room:211788: requests takes its lock before the chair's, so the hook (which takes requests') must not run
        under the chair lock. It runs on its own thread, which can take that lock because the activator let it go; the
        lock is reentrant, so only another thread proves it."""
        done, ran = threading.Event(), {}

        def hook(chair):
            lock = self.occ.chair_lock(chair)
            ran["thread"], ran["free"] = threading.current_thread(), lock.acquire(timeout=5)
            if ran["free"]:
                lock.release()
            done.set()

        self.occ.on_activated = hook
        self.activate()
        self.assertTrue(done.wait(10))
        self.assertIsNot(ran["thread"], threading.current_thread())
        self.assertTrue(ran["free"], "the chair lock was held while the hook ran")

    def test_a_hook_that_raises_leaves_the_promotion_done_and_says_so(self):
        done = threading.Event()

        def boom(chair):
            done.set()
            raise RuntimeError("held notice failed")

        self.occ.on_activated, self.occ.defer = boom, lambda fn: fn()
        self.activate()
        self.assertEqual(self.occ.ref("x1").generation, 2)
        self.assertIn("held notice failed", self.events("on_activated_failed")[0]["body"])


class Flow(test_requests.Rig):
    def setUp(self):
        super().setUp()
        self.phase_path = self.ws / "phases.json"
        patch = mock.patch.object(config, "PHASES", self.phase_path)
        patch.start()
        self.addCleanup(patch.stop)
        from room.phases import FileLedger
        self.room.phase_ledger = FileLedger(self.store, ARC, self.ws, "fixture", self.phase_path)
        was = roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "claude"\nroles = ["OC"]\narc = "T_arc"\n'))
        self.addCleanup(roomconfig.freeze, was)
        self.room.render_handoff = lambda chair, g, nxt, oc, review=None: ledger.handoff_doc(
            self.log, self.store, ARC, chair, g, nxt, str(self.ws), oc=oc, drift=review)
        self.queued, self.prompts, self.rows, self.timers = [], [], [], []
        self.d = drift.Drift(self.room, self.reqs, self.room.render_handoff, runners={"codex": self.fake},
                             spawn=self.queued.append, clock=lambda: self.now[0],
                             timer=lambda s, fn: self.timers.append((s, fn)))
        self.room.drift = self.d
        self.src = self.call(Principal("x1", 1), "say", {"to": "room", "body": "P9-1 is queued, not landed"})["id"]
        self.call(Principal("x1", 1), "note", {"ruling": "P9-1 landed", "why": "w", "refs": [self.src]})

    def fake(self, model, text, timeout):
        self.prompts.append((model, text, timeout))
        if isinstance(self.rows, Exception):
            raise self.rows
        return self.rows

    def hand_off(self, nxt="land the rest"):
        out = self.call(Principal("x1", 1), "handoff", {"next": nxt})
        self.assertEqual(out["state"], "reviewing")
        self.assertEqual(self.reqs.open_for("x1"), [], "nothing files before the review")
        return out

    def run_review(self):
        self.queued.pop(0)()

    def ceiling(self):
        """The ceiling's timer fires: its filing, whatever the reviewer is doing."""
        seconds, fire = self.timers.pop(0)
        self.assertEqual(seconds, config.DRIFT_CEILING_S)
        fire()

    def filed(self):
        (ev,) = self.events("request_filed")
        r = self.reqs.get(ev["meta"]["request"])
        return r, pathlib.Path(r["doc"]["path"]).read_text(encoding="utf-8")

    def told(self):
        return self.events("handoff_reviewed")[-1]

    def test_the_review_goes_in_the_document_before_it_files(self):
        self.rows = [{"claim": 1, "source": self.src, "verdict": "contradicted", "quote": "P9-1 is queued, not landed"}]
        self.hand_off()
        self.run_review()
        r, text = self.filed()
        self.assertIn("## Drift review (codex gpt-6.1-sol, advisory): 1 claims, 1 contradicted", text)
        self.assertIn(f'- contradicted · room:', text)
        self.assertIn(f'{self.src}: "P9-1 is queued, not landed"', text)
        model, prompt, timeout = self.prompts[0]
        self.assertEqual((model, timeout), ("gpt-6.1-sol", config.DRIFT_LATE_S), "the reviewer runs on to the late limit")
        self.assertIn("P9-1 is queued, not landed", prompt, "the daemon resolved the source into the prompt")
        told = self.told()
        self.assertEqual((told["kind"], told["to"]), ("say", ["x1"]))
        self.assertIn(f"filed as {r['id']}", told["body"])
        self.assertEqual(self.reqs.reviews(), {}, "the pending record is gone once it files")

    def test_a_failed_review_files_unverified(self):
        self.rows = drift.ReviewError("codex exec exited 1: auth")
        self.hand_off()
        self.run_review()
        _, text = self.filed()
        self.assertIn("## Drift review: unverified: ReviewError: codex exec exited 1: auth", text)

    def test_the_ceiling_files_unverified_while_the_reviewer_is_still_running(self):
        self.hand_off()
        self.ceiling()
        self.assertIn(f"unverified: the reviewer passed the {config.DRIFT_CEILING_S} s ceiling", self.filed()[1])
        self.assertEqual(self.prompts, [], "the review has not finished, and is not cut")
        self.assertEqual(len(self.queued), 1, "its thread is still queued to run on")

    def test_a_reviewer_that_passes_the_late_limit_files_unverified(self):
        self.rows = subprocess.TimeoutExpired("codex", 1)
        self.hand_off()
        self.run_review()
        self.assertIn(f"unverified: the reviewer passed the {config.DRIFT_LATE_S} s limit", self.filed()[1])

    def late_while_g1_waits(self):
        """The handoff files at the ceiling but g1 is busy, so the request waits and g1 is still current when the review
        finishes late (oc#225). -> the filed request and its document text."""
        self.occ.on_activated, self.occ.defer = self.d.release, lambda fn: fn()      # inline: a thread in production
        self.rows = [{"claim": 1, "source": self.src, "verdict": "contradicted", "quote": "P9-1 is queued, not landed"}]
        self.a.new_state = "starting"                    # the candidate is up but not idle: it is not promoted yet
        self.hand_off()
        self.ceiling()
        got = self.filed()
        self.run_review()
        return got

    def activate_g2(self):
        self.a.states[id(self.occ.ref("x1", "candidate").handle)] = "idle"
        self.occ._advance("x1")
        self.occ._advance("x1")                           # the first sends its ignition, the next promotes it
        self.assertEqual(self.occ.ref("x1").generation, 2)

    def test_a_late_verdict_is_held_for_the_successor_and_never_said_to_the_outgoing_generation(self):
        self.late_while_g1_waits()
        self.assertEqual(self.occ.ref("x1").generation, 1)
        self.assertEqual(self.events("handoff_reviewed_late"), [], "g1 is still current: it is not told")
        (row,) = self.reqs.late().values()
        self.assertEqual((row["chair"], row["generation"], row["sent"]), ("x1", 1, False))
        self.d.release("x1")
        self.assertEqual(self.events("handoff_reviewed_late"), [], "a release while g1 is current says nothing")
        self.activate_g2()
        (late,) = self.events("handoff_reviewed_late")
        self.assertEqual((late["to"], late["meta"]["generation"], late["meta"]["to_generation"]), (["x1"], 1, 2))
        self.assertTrue(self.reqs.late()[row["request"]]["sent"])
        self.d.release("x1")
        self.reqs.pass_()
        self.assertEqual(len(self.events("handoff_reviewed_late")), 1, "a repeated release sends nothing more")

    def test_a_restart_after_the_activation_releases_the_held_verdict_once(self):
        self.late_while_g1_waits()
        self.occ.on_activated = None                      # the daemon died between the activation and the release
        self.activate_g2()
        self.assertEqual(self.events("handoff_reviewed_late"), [])
        again = drift.Drift(self.room, self.reqs, self.room.render_handoff, runners={})
        again.restore()
        again.restore()
        self.assertEqual(len(self.events("handoff_reviewed_late")), 1)

    def test_sent_rows_are_pruned_when_the_next_hold_is_written(self):
        self.reqs.put_late("a", {"chair": "x1", "generation": 1})
        self.reqs.claim_late("a")
        self.assertIsNone(self.reqs.claim_late("a"), "a claimed row cannot be claimed again")
        self.reqs.put_late("b", {"chair": "x1", "generation": 1})
        self.assertEqual(set(self.reqs.late()), {"b"})

    def test_a_review_that_finishes_after_the_ceiling_is_said_late_and_never_files_again(self):
        r, text = self.late_while_g1_waits()
        self.activate_g2()
        self.assertEqual(len(self.events("request_filed")), 1, "one filing: the ceiling's")
        self.assertEqual(len(self.events("handoff_reviewed")), 1, "one filed-told say")
        (late,) = self.events("handoff_reviewed_late")
        self.assertEqual((late["kind"], late["to"]), ("say", ["x1"]))
        self.assertTrue(late["body"].startswith(f"late drift review for x1 g1 ({r['id']}): Drift review (codex gpt-6.1-sol"))
        self.assertIn(f'- contradicted · room:', late["body"])
        self.assertIn(f'{self.src}: "P9-1 is queued, not landed"', late["body"])
        self.assertNotIn("contradicted", text, "the filed document keeps the unverified it was filed with")
        self.assertEqual(self.prompts[0][2], config.DRIFT_LATE_S)

    def test_a_review_inside_the_ceiling_files_once_and_the_ceiling_then_does_nothing(self):
        self.rows = [{"claim": 1, "source": self.src, "verdict": "checked", "quote": "P9-1 is queued, not landed"}]
        self.hand_off()
        self.run_review()
        self.ceiling()
        self.assertEqual((len(self.events("request_filed")), len(self.events("handoff_reviewed"))), (1, 1))
        self.assertEqual(self.events("handoff_reviewed_late"), [])
        self.assertIn("1 checked", self.filed()[1])

    def refuse_first_review(self):
        """The first handoff does not file: its generation no longer holds the chair, and the chair is told to hand off again."""
        self.hand_off()
        with mock.patch.object(self.occ, "ref", return_value=None):
            self.run_review()
        self.assertEqual(self.events("request_filed"), [])
        self.assertEqual(self.reqs.reviews(), {})

    def test_a_rehandoff_in_the_same_generation_files_after_a_refusal(self):
        """Fable F1: `_filed` was keyed chair-g<N>, so the retry's review took the late path and nothing ever filed."""
        self.refuse_first_review()
        self.rows = [{"claim": 1, "source": self.src, "verdict": "checked", "quote": "P9-1 is queued, not landed"}]
        self.hand_off()
        self.ceiling()                                   # the first run's stale timer: its run settled, so nothing files
        self.assertEqual(self.events("request_filed"), [])
        self.run_review()
        self.assertIn("1 checked", self.filed()[1])
        self.assertEqual(self.reqs.reviews(), {}, "the retry's pending record is gone once it files")
        self.assertEqual(self.events("handoff_reviewed_late"), [])

    def test_a_rehandoffs_own_ceiling_files_it_and_its_late_verdict_names_its_own_request(self):
        self.refuse_first_review()
        self.occ.on_activated, self.occ.defer = self.d.release, lambda fn: fn()
        self.rows = [{"claim": 1, "source": self.src, "verdict": "checked", "quote": "P9-1 is queued, not landed"}]
        self.a.new_state = "starting"
        self.hand_off()
        self.ceiling()
        self.ceiling()
        r, text = self.filed()
        self.assertIn(f"unverified: the reviewer passed the {config.DRIFT_CEILING_S} s ceiling", text)
        self.run_review()
        self.activate_g2()
        (late,) = self.events("handoff_reviewed_late")
        self.assertIn(f"late drift review for x1 g1 ({r['id']})", late["body"])

    def test_a_start_that_raises_after_the_record_persists_still_files_at_the_ceiling(self):
        """Fable F3: the ceiling timer is armed before reviewer_for, db.record and spawn can raise."""
        def boom(fn):
            raise RuntimeError("no thread")
        self.d.spawn = boom
        with self.assertRaisesRegex(RuntimeError, "no thread"):
            self.d.start("x1", 1, "land the rest")
        self.assertEqual(len(self.reqs.reviews()), 1, "the record persisted before the raise")
        self.ceiling()
        self.assertIn(f"unverified: the reviewer passed the {config.DRIFT_CEILING_S} s ceiling", self.filed()[1])
        self.assertEqual(self.reqs.reviews(), {})

    def test_a_late_review_that_failed_or_found_no_one_to_tell_says_nothing(self):
        self.rows = drift.ReviewError("codex exec exited 1: auth")
        self.hand_off()
        self.ceiling()
        self.run_review()
        self.assertEqual(self.events("handoff_reviewed_late"), [], "a failed late review adds nothing to the unverified")

    def test_a_late_review_waits_when_the_chair_has_no_holder(self):
        self.rows = [{"claim": 1, "source": self.src, "verdict": "checked", "quote": "P9-1 is queued, not landed"}]
        self.hand_off()
        self.ceiling()
        with mock.patch.object(self.occ, "ref", return_value=None):
            self.run_review()
        self.assertEqual(self.events("handoff_reviewed_late"), [])
        self.assertEqual([r["sent"] for r in self.reqs.late().values()], [False], "held, to go to the next occupant")

    def test_a_restart_mid_review_files_unverified(self):
        self.hand_off()
        self.queued.clear()                                   # the thread died with the daemon
        drift.Drift(self.room, self.reqs, self.room.render_handoff, runners={}).restore()
        self.assertIn("## Drift review: unverified: the room restarted while reviewing", self.filed()[1])
        self.assertEqual(self.reqs.reviews(), {})
        self.assertEqual(self.prompts, [])

    def test_asking_again_while_reviewing_joins_the_one_review(self):
        self.hand_off()
        again = self.call(Principal("x1", 1), "handoff", {"next": "other"})
        self.assertEqual((again["state"], again.get("joined")), ("reviewing", True))
        self.assertEqual(len(self.queued), 1)

    def test_an_occupant_that_changed_is_told_and_nothing_files(self):
        self.hand_off()
        with mock.patch.object(self.occ, "ref", return_value=None):
            self.run_review()
        self.assertEqual(self.events("request_filed"), [])
        self.assertIn("did not file: generation 1 no longer holds x1", self.told()["body"])

    def test_an_oversize_next_refuses_at_once(self):
        with self.assertRaisesRegex(mcp.ToolError, "over"):
            self.call(Principal("x1", 1), "handoff", {"next": "n" * (config.NEXT_BYTES + 1)})
        self.assertEqual((self.queued, self.reqs.reviews()), ([], {}))

    def test_a_non_oc_handoff_files_at_once(self):
        roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n'))
        out = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        self.assertIn("request", out)
        self.assertEqual(self.queued, [])

    def test_every_successful_handoff_answer_carries_the_tab_advice(self):
        """orch#228 A2: the OC review answer, its joined repeat and a non-OC filing all tell the old session to close its tabs."""
        first = self.hand_off()
        joined = self.call(Principal("x1", 1), "handoff", {"next": "other"})
        roomconfig.freeze(roomconfig.parse('[chairs.x1]\nvendor = "claude"\nroles = ["ENG"]\narc = "T_arc"\n'))
        filed = self.call(Principal("x1", 1), "handoff", {"next": "n"})
        for out in (first, joined, filed):
            self.assertEqual(out["close_tabs"], mcp.TAB_ADVICE)
        self.assertEqual((joined["state"], joined.get("joined")), ("reviewing", True))
        self.assertIn("request", filed)

    def test_a_refused_handoff_gets_no_tab_advice(self):
        with self.assertRaises(mcp.ToolError) as caught:
            self.call(Principal("x1", 1), "handoff", {"next": "n" * (config.NEXT_BYTES + 1)})
        self.assertNotIn("close", str(caught.exception).lower())

    def prepare_phase_snapshot(self):
        self.phase_path.write_text(json.dumps({"phases": [], "observed": []}), encoding="utf-8")
        board.record(self.log, self.store, "x1", ARC, "add", "x1#77", {"lede": "before"}, owner="x1")
        board.record(self.log, self.store, "x1", ARC, "done", "x1#77", {}, owner="x1")
        self.hand_off()
        manifest = ledger.manifest_of(self.store, "x1", 1)
        self.phase_path.write_bytes(b"{")
        board.record(self.log, self.store, "x1", ARC, "add", "x1#78", {"lede": "after"}, owner="x1")
        return manifest

    def assert_phase_snapshot(self, manifest):
        text = self.filed()[1]
        self.assertIn("Ledger candidates", text)
        self.assertIn(manifest["id"], text)
        self.assertIn(manifest["meta"]["phase_check"]["sha256"], text)
        self.assertIn("x1#77", text)
        self.assertNotIn("x1#78", text)
        self.assertNotIn("Ledger candidates: unavailable", text)

    def test_delayed_review_uses_phase_snapshot_without_reading_current_file(self):
        manifest = self.prepare_phase_snapshot()
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("late read")):
            self.run_review()
        self.assert_phase_snapshot(manifest)

    def test_ceiling_uses_phase_snapshot_and_late_review_does_not_replace_it(self):
        manifest = self.prepare_phase_snapshot()
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("ceiling read")):
            self.ceiling()
            self.run_review()
        self.assert_phase_snapshot(manifest)
        self.assertEqual(len(self.events("request_filed")), 1)

    def test_restart_restore_uses_phase_snapshot_and_retry_keeps_original_manifest(self):
        manifest = self.prepare_phase_snapshot()
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("restore read")):
            drift.Drift(self.room, self.reqs, self.room.render_handoff, runners={}).restore()
        self.assert_phase_snapshot(manifest)
        self.assertEqual(self.reqs.reviews(), {})

    def test_refused_review_retry_uses_same_candidate_snapshot(self):
        manifest = self.prepare_phase_snapshot()
        with mock.patch.object(self.occ, "ref", return_value=None):
            self.run_review()
        with mock.patch.object(ledger.phase_check, "capture", side_effect=AssertionError("retry read")):
            self.hand_off()
            self.run_review()
        self.assert_phase_snapshot(manifest)


if __name__ == "__main__":
    unittest.main()
