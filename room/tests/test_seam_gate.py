"""The focused-test-run gate (oc g184 room:171705; REV room:170328, 171690, 171698): an ENG chair's exact nonce command on a
worktree the Desk bound to it is allowed once the room has recorded it, and everything else stays an @VAL ask.

    python -m unittest room.tests.test_seam_gate
"""
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import approve, config, db, roles, seam_gate
from room.store import Store

NONCE = "a" * 32
OTHER = "b" * 32
VAL_VERDICT = {"class": "test run", "disposition": "escalate", "to": "@VAL", "rule": "rules.toml #9", "why": "a test run"}


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(os.path.realpath(self._tmp.name))
        self.repo = self.tmp / "repo"
        for d in ("tools", "_scratch/wt/x", "_scratch/wt/y", "_scratch/desk/seam_receipts"):
            (self.repo / d).mkdir(parents=True)
        (self.repo / "tools" / "seam_run.py").write_text("x\n", encoding="utf-8")
        self.owners = {"_scratch/wt/x": "eng"}
        for patch in (mock.patch.object(config, "REPO", self.repo),
                      mock.patch.object(config, "SOURCE_ROOT", self.repo),
                      mock.patch.object(seam_gate.worktrees, "bound", side_effect=lambda repo: dict(self.owners))):
            patch.start()
            self.addCleanup(patch.stop)

    def P(self, *parts):
        return self.repo.joinpath(*parts).as_posix()

    def cmd(self, nonce=NONCE, wt="x", modules="room.tests.test_a", helper=None, pre=None):
        pre = pre if pre is not None else f"SEAM_WT={self.P('_scratch', 'wt', wt)} SEAM_RUN_ID={nonce}"
        return f"{pre} python {helper or self.P('tools', 'seam_run.py')} {modules}"

    def cand(self, command, chair="eng", held=("ENG",), tool="Bash"):
        return seam_gate.candidate(tool, {"command": command}, str(self.repo), chair, held)


class Candidate(Base):
    def test_the_exact_grammar_from_the_owner_is_a_candidate(self):
        for command in (self.cmd(), self.cmd(modules="room.tests.test_a room.tests.test_b"),
                        self.cmd(modules=" ".join(f"room.tests.t{i}" for i in range(10))),
                        f"python tools/seam_run.py room.tests.test_a".replace(
                            "python", f"SEAM_WT={self.P('_scratch', 'wt', 'x')} SEAM_RUN_ID={NONCE} python")):
            with self.subTest(command=command):
                cand, why = self.cand(command)
                self.assertIsNone(why)
                self.assertEqual((cand["wt"], cand["nonce"]), ("x", NONCE))

    def test_the_module_list_is_kept_in_order(self):
        cand, _ = self.cand(self.cmd(modules="room.tests.b room.tests.a"))
        self.assertEqual(cand["modules"], ["room.tests.b", "room.tests.a"])

    def test_anything_outside_the_grammar_is_not_a_candidate(self):
        c = self.cmd
        for command in (
                c(modules="room.tests.a; calc"), c(modules="room.tests.a && calc"), c(modules="room.tests.a | grep x"),
                c(modules="room.tests.a > x.out 2>&1"), c(modules="room.tests.a 2>&1"), c(modules="room.tests.a `calc`"),
                c(modules="room.tests.a $(calc)"), c() + "\ncalc",
                c(nonce="a" * 31), c(nonce="a" * 33), c(nonce="A" * 32), c(nonce="g" * 32), c(nonce=""),
                c(pre=f"SEAM_RUN_ID={NONCE} SEAM_WT={self.P('_scratch', 'wt', 'x')}"),                    # order
                c(pre=f"SEAM_WT={self.P('_scratch', 'wt', 'x')} SEAM_RUN_ID={NONCE} SEAM_RUN_ID={OTHER}"),  # two nonces
                c(pre=f"SEAM_WT={self.P('_scratch', 'wt', 'x')}"),                                         # no nonce
                c(pre=f"SEAM_RUN_ID={NONCE}"),                                                              # no SEAM_WT
                c(pre=f"SEAM_WT={self.P('_scratch', 'wt', 'x')} ROOM_HOME=C:/x SEAM_RUN_ID={NONCE}"),
                c(modules=""), c(modules=" ".join(f"room.tests.t{i}" for i in range(11))),
                c(modules="room.tests.a room.tests.a"), c(modules="discover -s room/tests"), c(modules="-v room.tests.a"),
                c(modules="room.tests.a -v"), c(modules="room.tests.a.Case.test"), c(modules="tests.a"),
                c(helper=self.P("_scratch", "seam_run.py")), c(helper="tools/other.py"),
                c(helper=self.P("tools", "seam_run.py") + "x")):
            with self.subTest(command=command):
                cand, why = self.cand(command)
                self.assertIsNone(cand, command)
                self.assertTrue(why)

    def test_python_must_be_the_one_on_path(self):
        for verb in ("./python.exe", "C:/Python313/python.exe", "python3", "py", "'python'"):
            with self.subTest(verb=verb):
                command = self.cmd().replace(" python ", f" {verb} ")
                self.assertIsNone(self.cand(command)[0])
        self.assertIsNotNone(self.cand(self.cmd().replace(" python ", " python.exe "))[0])

    def test_only_a_bash_call_from_an_eng_chair(self):
        self.assertIsNone(self.cand(self.cmd(), tool="PowerShell")[0])
        for held in ((), ("QCA",), ("REV",), ("DESK",), ("VAL",)):
            with self.subTest(held=held):
                self.assertIsNone(self.cand(self.cmd(), held=held)[0])
        self.assertIsNone(self.cand(self.cmd(), chair=None)[0])

    def test_the_worktree_must_be_the_one_bound_to_this_chair(self):
        for owners, command in (({"_scratch/wt/x": "other"}, self.cmd()),                      # another chair's
                                ({}, self.cmd()),                                               # unbound
                                ({"_scratch/wt/y": "eng"}, self.cmd()),                         # a different one's
                                ({"_scratch/wt/x": "eng"}, self.cmd(wt="y")),
                                ({"_scratch/wt/z": "eng"}, self.cmd(wt="z")),                   # not a directory
                                ({".": "eng"}, self.cmd().replace(self.P("_scratch", "wt", "x"), self.P()))):   # main
            with self.subTest(owners=owners, command=command):
                self.owners = owners
                self.assertIsNone(self.cand(command)[0])
        self.owners = {"_scratch/wt/X": "eng"}
        self.assertIsNotNone(self.cand(self.cmd())[0], "the Desk's key case is not the resolver's")
        (self.repo / "_scratch" / "wt" / "x" / "sub").mkdir()
        self.owners = {"_scratch/wt/x/sub": "eng"}
        self.assertIsNone(self.cand(self.cmd().replace("wt/x ", "wt/x/sub "))[0])              # below a worktree
        self.assertIsNone(self.cand(self.cmd().replace(self.P("_scratch", "wt", "x"), self.tmp.as_posix()))[0])

    def test_an_unreadable_worktree_record_is_not_a_candidate(self):
        with mock.patch.object(seam_gate.worktrees, "bound", side_effect=seam_gate.worktrees.WorktreeError("no git")):
            cand, why = self.cand(self.cmd())
        self.assertIsNone(cand)
        self.assertIn("unreadable", why)


class LedgerRows(Base):
    def setUp(self):
        super().setUp()
        self.ledger = seam_gate.Ledger(self.tmp / "seam_runs.json")

    def issue(self, nonce=NONCE, wt="x", chair="eng", via="auto", tuid="t1"):
        return self.ledger.issue({"wt": wt, "modules": ["room.tests.a"], "nonce": nonce}, chair, tuid, via)

    def rows(self):
        return json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"]

    def test_an_issue_is_one_open_row(self):
        self.assertEqual(self.issue(), (True, None))
        row = self.rows()[NONCE]
        self.assertEqual((row["chair"], row["wt"], row["state"], row["via"], row["tool_use_id"]),
                         ("eng", "x", "open", "auto", "t1"))

    def test_a_nonce_is_never_issued_twice(self):
        self.issue()
        for via in ("auto", "val"):
            with self.subTest(via=via):
                ok, why = self.issue(via=via, tuid="t2")
                self.assertFalse(ok)
                self.assertIn("already issued", why)
        self.assertEqual(self.rows()[NONCE]["tool_use_id"], "t1")

    def test_an_auto_issue_waits_for_the_last_run_to_be_reported(self):
        self.issue()
        for state in ("open", "no_receipt"):
            self.ledger.close(NONCE, state)
            with self.subTest(state=state):
                ok, why = self.issue(OTHER, tuid="t2")
                self.assertFalse(ok)
                self.assertIn(state, why)
        self.ledger.close(NONCE, "reported")
        self.assertEqual(self.issue(OTHER, tuid="t2"), (True, None))

    def test_a_stale_open_row_is_never_voided_by_age(self):
        self.issue()
        with mock.patch.object(seam_gate, "_now", return_value="2099-01-01T00:00:00+00:00"):
            self.assertFalse(self.issue(OTHER, tuid="t2")[0])

    def test_a_val_approved_run_is_recorded_whatever_the_last_state_and_then_clears_the_hold(self):
        self.issue()
        self.ledger.close(NONCE, "no_receipt")
        self.assertEqual(self.issue(OTHER, via="val", tuid="t2"), (True, None))
        self.assertFalse(self.issue("c" * 32, tuid="t3")[0], "the VAL run is the newest row, and it is still open")
        self.ledger.close(OTHER, "reported")
        self.assertEqual(self.issue("c" * 32, tuid="t3"), (True, None))

    def test_each_chair_and_worktree_has_its_own_last_run(self):
        self.issue()
        self.assertEqual(self.issue(OTHER, wt="y", tuid="t2"), (True, None))
        self.assertEqual(self.issue("c" * 32, chair="eng2", tuid="t3"), (True, None))

    def test_take_hands_a_row_back_once_and_only_for_its_call(self):
        self.issue()
        self.assertIsNone(self.ledger.take("nope"))
        self.assertEqual(self.ledger.take("t1")["nonce"], NONCE)
        self.assertIsNone(self.ledger.take("t1"))

    def test_the_ledger_keeps_the_newest_KEEP_reported_rows_and_never_prunes_a_hold(self):
        with mock.patch.object(seam_gate, "KEEP", 3):
            self.issue(f"{9:032x}", wt="y", via="val", tuid="held")       # another chair's open row: a hold
            for i in range(5):
                self.issue(f"{i:032x}", via="val", tuid=f"t{i}")
                self.ledger.close(f"{i:032x}", "reported")
            self.issue(f"{8:032x}", via="val", tuid="last")               # the prune runs on this issue
        self.assertEqual(sorted(self.rows()), sorted([f"{i:032x}" for i in (2, 3, 4, 8, 9)]))

    def test_an_unreadable_ledger_refuses_and_is_left_alone(self):
        self.issue()
        path = self.tmp / "seam_runs.json"
        for junk in ("{", "[1]", ""):
            path.write_text(junk, encoding="utf-8")
            for via in ("auto", "val"):
                with self.subTest(junk=junk, via=via), self.assertRaises((OSError, ValueError)):
                    self.issue(OTHER, via=via, tuid="t2")
            self.assertEqual(path.read_text(encoding="utf-8"), junk)

    def test_a_missing_ledger_is_a_first_run(self):
        self.assertEqual(self.issue(), (True, None))

    def test_a_run_with_no_tool_use_id_is_refused_and_leaves_no_row(self):
        for tuid in (None, ""):
            for via in ("auto", "val"):
                with self.subTest(tuid=tuid, via=via):
                    ok, why = self.issue(tuid=tuid, via=via)
                    self.assertFalse(ok)
                    self.assertIn("tool_use_id", why)
        self.assertFalse((self.tmp / "seam_runs.json").exists())

    def test_last_open_is_this_chairs_newest_row_on_this_worktree_and_only_when_open(self):
        self.assertIsNone(self.ledger.last_open("eng", "x"))
        self.issue()
        self.assertEqual(self.ledger.last_open("eng", "x")["nonce"], NONCE)
        self.assertIsNone(self.ledger.last_open("eng", "y"))
        self.assertIsNone(self.ledger.last_open("other", "x"))
        for state in ("reported", "no_receipt"):
            self.ledger.close(NONCE, state)
            self.assertIsNone(self.ledger.last_open("eng", "x"), state)

    def test_a_failed_write_raises_and_leaves_the_file_alone(self):
        self.issue()
        before = (self.tmp / "seam_runs.json").read_text(encoding="utf-8")
        with mock.patch.object(seam_gate.jsonstore, "write_atomic", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.issue(OTHER, via="val", tuid="t2")
        self.assertEqual((self.tmp / "seam_runs.json").read_text(encoding="utf-8"), before)
        self.assertIsNone(self.ledger.take("t2"))


class Receipt(Base):
    def setUp(self):
        super().setUp()
        self.row = {"nonce": NONCE, "wt": "x", "modules": ["room.tests.a"], "issued_at": "2026-10-02T12:00:00+00:00"}

    def write(self, **over):
        body = {"nonce": NONCE, "wt": "x", "modules": ["room.tests.a"], "ran": 3, "failures": 0, "errors": 0, "skipped": 0,
                "ok": True, "ran_at": "2026-10-02T12:00:05+00:00"}
        body.update(over)
        (self.repo / "_scratch" / "desk" / "seam_receipts" / f"{NONCE}.json").write_text(json.dumps(body), encoding="utf-8")

    def test_a_matching_receipt_is_valid(self):
        self.write()
        receipt, why = seam_gate.check(self.row)
        self.assertIsNone(why)
        self.assertEqual(receipt["ran"], 3)

    def test_each_mismatch_is_named(self):
        for over in ({"nonce": OTHER}, {"wt": "y"}, {"modules": ["room.tests.b"]}, {"modules": []},
                     {"ran_at": "2026-10-02T11:59:59+00:00"}, {"ran_at": "soon"}, {"ran_at": None}):
            with self.subTest(over=over):
                self.write(**over)
                self.assertTrue(seam_gate.check(self.row)[1])

    def test_a_missing_or_garbled_receipt_is_named(self):
        self.assertIn("no readable receipt", seam_gate.check(self.row)[1])
        (self.repo / "_scratch" / "desk" / "seam_receipts" / f"{NONCE}.json").write_text("[1]", encoding="utf-8")
        self.assertIn("not an object", seam_gate.check(self.row)[1])
        (self.repo / "_scratch" / "desk" / "seam_receipts" / f"{NONCE}.json").write_text("{", encoding="utf-8")
        self.assertIn("no readable receipt", seam_gate.check(self.row)[1])


class Spy:
    def __init__(self, verdict=VAL_VERDICT, roles=("ENG",)):
        self.verdict, self._roles = verdict, roles

    def evaluate(self, tool, tool_input, cwd, workspace=None, chair=None, context=None):
        return dict(self.verdict)

    def roles(self, chair):
        return self._roles

    def hold_s(self):
        return 1


class Through(Base):
    """approve.decide and saw_post with the gate in place; the ask itself is patched out (the ladder has its own tests)."""

    def setUp(self):
        super().setUp()
        self.events = []
        log = db.Log(self.tmp / "room.db")
        self.addCleanup(log.close)
        self.room = types.SimpleNamespace(_arc=lambda chair: "A", arc="A", log=log, store=Store())
        original_record = db.record

        def capture_record(*a, **kw):
            self.events.append((a, kw))
            return original_record(*a, **kw)

        record = mock.patch.object(approve.db, "record", side_effect=capture_record)
        record.start()
        self.addCleanup(record.stop)
        self.a = approve.Approvals(self.room, rules=Spy())
        self.a.seams = seam_gate.Ledger(self.tmp / "seam_runs.json")
        self.asked = []
        escalate = mock.patch.object(self.a, "_escalate", side_effect=self._escalate)
        escalate.start()
        self.addCleanup(escalate.stop)
        self.answer = ("L2 (@VAL)", "deny", "ROOM: VAL denied.", "room:ask")

    def _escalate(self, chair, tool, tool_input, verdict, hold_key=None, pending=None):
        self.asked.append(verdict["why"])
        return self.answer

    def decide(self, command=None, tuid="t1", chair="eng"):
        return self.a.decide(chair, {"tool_name": "Bash", "tool_input": {"command": command or self.cmd()},
                                     "tool_use_id": tuid, "cwd": str(self.repo)})

    def test_an_exact_run_by_the_owner_is_allowed_without_an_ask_and_recorded_first(self):
        d = self.decide()
        self.assertEqual((d["decision"], d["rung"], d["rule"], d["class"]), ("allow", "L1", "SEAM_GATE", "seam gate"))
        self.assertEqual(self.asked, [])
        self.assertEqual(json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"][NONCE]["state"], "open")
        self.assertTrue(any(kw.get("meta", {}).get("rule") == "SEAM_GATE" for _, kw in self.events if kw),
                        "the allow is logged like a ROUTINE one")

    def test_the_gate_follows_the_source_root_when_the_code_root_is_an_installed_copy(self):
        installed = self.tmp / "installed"          # an installed room's code root: no tools/ and no _scratch
        installed.mkdir()
        bound, fingerprinted = [], []
        with mock.patch.object(config, "REPO", installed), \
                mock.patch.object(seam_gate.worktrees, "bound", side_effect=lambda r: bound.append(r) or dict(self.owners)), \
                mock.patch.object(approve, "tree_fingerprint", side_effect=lambda t: fingerprinted.append(t) or "fp"):
            self.assertEqual(self.decide()["decision"], "allow")
            self.assertEqual(seam_gate.receipts_dir(), self.repo / "_scratch" / "desk" / "seam_receipts")
            self.a._val_key("eng", "g1", {"session_id": "s"}, {"cwd": str(self.repo)}, "Bash",
                            {"command": self.cmd()}, VAL_VERDICT, {"wt": "x"})
        self.assertEqual(bound, [str(self.repo)], "the worktree-ownership lookup")
        self.assertEqual(fingerprinted, [os.path.join(str(self.repo), "_scratch", "wt", "x")], "the grant-retry fingerprint")

    def test_a_refused_candidate_goes_to_VAL_with_the_gate_reason(self):
        self.decide()                                                       # the first run is open
        d = self.decide(self.cmd(nonce=OTHER), tuid="t2")
        self.assertEqual(d["decision"], "deny")
        self.assertEqual(len(self.asked), 1)
        self.assertIn("[seam gate: this worktree's last run is open, not reported]", self.asked[0])

    def test_committing_builder_alias_keeps_auto_and_val_nonce_tracking(self):
        self.a.rules = Spy(roles=("engi", "Desk"))
        self.assertEqual(self.decide()["decision"], "allow")
        self.answer = ("L2 (@VAL)", "allow", "VAL approved", "room:ask")
        self.assertEqual(self.decide(self.cmd(nonce=OTHER), tuid="t2")["decision"], "allow")
        rows = json.loads((self.tmp / "seam_runs.json").read_text())["rows"]
        self.assertEqual((rows[NONCE]["via"], rows[OTHER]["via"]), ("auto", "val"))

    def test_changed_build_behavior_owner_controls_the_actual_approval_gate(self):
        table = {key: dict(row, behaviors=tuple(f for f in row["behaviors"] if f != "builds"))
                 for key, row in roles.ROLE_TABLE.items()}
        table["REV"]["behaviors"] += ("builds",)
        with mock.patch.object(roles, "ROLE_TABLE", table):
            self.a.rules = Spy(roles=("engi",))
            self.assertEqual(self.decide(tuid="old")["decision"], "deny")
            self.a.rules = Spy(roles=("revw", "Desk"))
            self.assertEqual(self.decide(tuid="new")["decision"], "allow")
        self.assertIn(NONCE, json.loads((self.tmp / "seam_runs.json").read_text())["rows"])

    def test_anything_that_is_not_a_candidate_is_the_ordinary_VAL_ask(self):
        for command in (self.cmd(modules="room.tests.a > x.out 2>&1"), self.cmd(modules="room.tests.a | grep x"),
                        "python tools/seam_run.py room.tests.a"):
            with self.subTest(command=command):
                self.asked.clear()
                self.assertEqual(self.decide(command, tuid=f"u{len(command)}")["decision"], "deny")
                self.assertEqual(self.asked, ["a test run"])
        self.assertFalse((self.tmp / "seam_runs.json").exists(), "nothing was recorded")

    def test_a_non_eng_chair_or_another_verdict_is_untouched(self):
        self.a.rules = Spy(roles=("QCA",))
        self.assertEqual(self.decide()["decision"], "deny")
        self.assertEqual(self.asked, ["a test run"])
        for verdict in (dict(VAL_VERDICT, to="@OC"), dict(VAL_VERDICT, **{"class": "other"}),
                        dict(VAL_VERDICT, disposition="deny"), dict(VAL_VERDICT, disposition="allow")):
            with self.subTest(verdict=verdict):
                self.a.rules, self.asked[:] = Spy(verdict), []
                self.decide(tuid="v" + str(len(str(verdict))))
                self.assertFalse((self.tmp / "seam_runs.json").exists())

    def test_a_ledger_error_leaves_the_ask(self):
        with mock.patch.object(self.a.seams, "issue", side_effect=OSError("disk")):
            d = self.decide()
        self.assertEqual(d["decision"], "deny")
        self.assertIn("seam gate error: OSError: disk", self.asked[0])

    def test_asking_VAL_writes_nothing_and_a_deny_or_timeout_leaves_no_row(self):
        self.decide()                                                       # row 1, open
        for answer in (("L2 (@VAL)", "deny", "VAL denied", "room:ask"), ("L4", "deny", "no answer", "room:ask")):
            self.answer = answer
            self.decide(self.cmd(nonce=OTHER), tuid="t2")
        self.assertEqual(sorted(json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"]), [NONCE])

    def test_a_val_approved_run_gets_its_row_after_the_approval(self):
        self.decide()
        self.answer = ("L2 (@VAL)", "allow", "ROOM: val approved ask room:ask.", "room:ask")
        d = self.decide(self.cmd(nonce=OTHER), tuid="t2")
        self.assertEqual((d["decision"], d["rung"]), ("allow", "L2 (@VAL)"))
        rows = json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"]
        self.assertEqual((rows[OTHER]["via"], rows[OTHER]["state"], rows[OTHER]["tool_use_id"]), ("val", "open", "t2"))

    def test_a_val_approved_run_the_room_cannot_record_is_denied_loudly(self):
        self.answer = ("L2 (@VAL)", "allow", "ROOM: val approved ask room:ask.", "room:ask")
        with mock.patch.object(self.a.seams, "issue", side_effect=[(False, "x"), OSError("disk")]):
            d = self.decide()
        self.assertEqual(d["decision"], "deny")
        self.assertIn("could not record it (OSError: disk)", d["reason"])
        self.decide(tuid="t9")                                              # same nonce, now really issued once by auto
        self.answer = ("L2 (@VAL)", "allow", "ROOM: val approved ask room:ask.", "room:ask")
        d = self.decide(tuid="t10")                                         # a reused nonce is denied after the approval
        self.assertEqual(d["decision"], "deny")
        self.assertIn("already issued", d["reason"])

    def write_receipt(self, **over):
        body = {"nonce": NONCE, "wt": "x", "modules": ["room.tests.test_a"], "ran": 4, "failures": 0, "errors": 0,
                "skipped": 1, "ok": True, "ran_at": seam_gate._now()}
        body.update(over)
        (self.repo / "_scratch" / "desk" / "seam_receipts" / f"{NONCE}.json").write_text(json.dumps(body), encoding="utf-8")

    def result_events(self):
        return [kw for _, kw in self.events if kw and kw.get("meta", {}).get("event") == "seam_run_result"]

    def test_a_valid_receipt_closes_the_row_and_logs_one_system_line_that_wakes_nobody(self):
        self.decide()
        self.write_receipt()
        self.a.saw_post("eng", "t1")
        (ev,) = self.result_events()
        self.assertEqual((ev["kind"], ev["to"], ev["frm"]), ("system", ["room"], "room"))
        self.assertTrue(ev["meta"]["valid"])
        self.assertIn("ran 4, failures 0, errors 0, skipped 1, ok True", ev["body"])
        self.assertEqual(json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"][NONCE]["state"],
                         "reported")
        self.assertEqual(self.decide(self.cmd(nonce=OTHER), tuid="t2")["decision"], "allow", "the hold is cleared")
        self.a.saw_post("eng", "t1")
        self.assertEqual(len(self.result_events()), 1, "once per run")

    def test_the_result_row_shows_the_head_and_file_hashes_and_an_old_receipt_says_it_has_none(self):
        """VAL's condition (note 166964, oc 199175): a recorded green is tied to the bytes it ran on."""
        self.decide()
        self.write_receipt(head="a" * 40, files={"room/a.py": "b" * 64, "new.py": "c" * 64})
        self.a.saw_post("eng", "t1")
        (ev,) = self.result_events()
        self.assertIn("HEAD aaaaaaaaaaaa, 2 paths: new.py=cccccccc, room/a.py=bbbbbbbb", ev["body"])
        self.assertEqual(ev["meta"]["receipt"]["files"]["room/a.py"], "b" * 64, "the whole hash rides in meta")
        self.assertEqual(seam_gate.bytes_line({"ran": 1}), "no HEAD or file hashes recorded")

    def test_the_result_line_names_the_failing_tests_outside_its_cut_and_a_long_list_keeps_whole_ids(self):
        """oc#276: VAL reads the names off the room's own line; the receipt in meta keeps every one."""
        for ids, name in ((["m.C.a", "m.C.b (p=1)"], "short"), ([f"room.tests.test_mod.Class.test_{n:03d}" + "x" * 90
                                                                for n in range(50)], "long")):
            with self.subTest(name):
                self.a.seams = seam_gate.Ledger(self.tmp / f"{name}.json")
                self.decide(tuid=name)
                self.write_receipt(failures=len(ids), ok=False, failed=ids)
                self.a.saw_post("eng", name)
                ev = self.result_events()[-1]
                self.assertEqual(ev["meta"]["receipt"]["failed"], ids, "the receipt keeps the whole list")
                if name == "short":
                    self.assertTrue(ev["body"].endswith(f" failed ids (2): m.C.a; m.C.b (p=1)"))
                else:
                    head, _, tail = ev["body"].partition(f" failed ids ({len(ids)}): ")
                    shown = tail.split("; +")[0].split("; ")
                    self.assertLessEqual(len(shown), 40)
                    self.assertLessEqual(sum(len(i) for i in shown), 4000)
                    self.assertTrue(set(shown) <= set(ids) and all(i == ids[n] for n, i in enumerate(shown)), "whole ids, in order")
                    self.assertTrue(tail.endswith(f"; +{len(ids) - len(shown)} more; full list in receipt meta"))
                    self.assertGreater(len(ev["body"]), 1900)

    def test_a_legacy_or_invalid_receipt_adds_no_failed_ids(self):
        self.decide()
        self.write_receipt()                                                # no `failed` key: an older seam_run
        self.a.saw_post("eng", "t1")
        self.assertNotIn("failed ids", self.result_events()[-1]["body"])
        self.a.seams = seam_gate.Ledger(self.tmp / "inv.json")              # an invalid receipt names nothing
        self.decide(tuid="t3")
        self.write_receipt(wt="y", failed=["m.C.a"])
        self.a.saw_post("eng", "t3")
        self.assertNotIn("failed ids", self.result_events()[-1]["body"])

    def test_a_wrong_receipt_holds_the_next_run_at_VAL(self):
        for n, over in enumerate(({"modules": ["room.tests.other"]}, {"wt": "y"})):
            with self.subTest(over=over):
                nonce = f"{n + 1:032x}"
                self.a.seams = seam_gate.Ledger(self.tmp / f"s{n}.json")
                command = self.cmd(nonce=nonce, modules="room.tests.test_a")
                self.assertEqual(self.decide(command, tuid=f"r{n}")["decision"], "allow")
                body = {"nonce": nonce, "wt": "x", "modules": ["room.tests.test_a"], "ran": 1, "failures": 0, "errors": 0,
                        "skipped": 0, "ok": True, "ran_at": seam_gate._now(), **over}
                (self.repo / "_scratch" / "desk" / "seam_receipts" / f"{nonce}.json").write_text(json.dumps(body))
                self.a.saw_post("eng", f"r{n}")
                ev = self.result_events()[-1]
                self.assertFalse(ev["meta"]["valid"])
                self.assertIn("NO VALID RECEIPT", ev["body"])
                self.asked.clear()
                self.assertEqual(self.decide(self.cmd(nonce=f"{n + 9:032x}"), tuid=f"s{n}")["decision"], "deny")
                self.assertIn("no_receipt", self.asked[0])

    def test_a_red_run_that_fires_no_posttool_is_reported_and_cleared_at_the_chairs_next_run(self):
        self.decide()                                                       # allowed, row open, and no saw_post ever comes
        self.write_receipt(failures=2, ok=False)
        d = self.decide(self.cmd(nonce=OTHER), tuid="t2")
        self.assertEqual((d["decision"], d["rule"]), ("allow", "SEAM_GATE"))
        self.assertEqual(self.asked, [])
        (ev,) = self.result_events()
        self.assertTrue(ev["meta"]["valid"] and ev["meta"]["late"])
        self.assertIn("(recovered late)", ev["body"])
        self.assertIn("failures 2, errors 0, skipped 1, ok False", ev["body"])
        rows = json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"]
        self.assertEqual((rows[NONCE]["state"], rows[OTHER]["state"]), ("reported", "open"))

    def test_a_stranded_run_with_no_valid_receipt_stays_a_hold_and_logs_nothing(self):
        self.decide()
        for over in (None, {"modules": ["room.tests.other"]}):
            with self.subTest(over=over):
                if over:
                    self.write_receipt(**over)
                self.asked.clear()
                self.assertEqual(self.decide(self.cmd(nonce=OTHER), tuid="t2")["decision"], "deny")
                self.assertIn("last run is open", self.asked[0])
                self.assertEqual(self.result_events(), [])

    def test_a_val_approved_run_is_still_recorded_when_the_auto_issue_raised(self):
        self.answer = ("L2 (@VAL)", "allow", "ROOM: val approved ask room:ask.", "room:ask")
        with mock.patch.object(self.a.seams, "issue", side_effect=[OSError("disk"), (True, None)]) as issue:
            d = self.decide()
        self.assertEqual(d["decision"], "allow")
        self.assertEqual([c.args[3] for c in issue.call_args_list], ["auto", "val"])

    def state(self, nonce=NONCE):
        return json.loads((self.tmp / "seam_runs.json").read_text(encoding="utf-8"))["rows"][nonce]["state"]

    def test_a_receipt_still_missing_at_posttool_leaves_the_row_open_and_silent_until_the_poller_finds_it(self):
        """P54-9: a backgrounded run fires PostToolUse when the harness moves it, 70-82 s before seam_run writes the receipt."""
        self.decide()
        self.a.saw_post("eng", "t1")
        self.assertEqual((self.result_events(), self.state()), ([], "open"))
        self.a.seam_recover()                                               # still no receipt, still inside the grace
        self.assertEqual((self.result_events(), self.state()), ([], "open"))
        self.write_receipt()
        self.a.seam_recover()
        (ev,) = self.result_events()
        self.assertTrue(ev["meta"]["valid"] and ev["meta"]["late"])
        self.assertIn("seam run result (recovered late)", ev["body"])
        self.assertEqual(self.state(), "reported")
        self.a.seam_recover()
        self.assertEqual(len(self.result_events()), 1, "once per run")
        self.assertEqual(self.decide(self.cmd(nonce=OTHER), tuid="t2")["decision"], "allow", "the hold is cleared")

    def test_a_no_receipt_row_whose_valid_receipt_landed_later_is_recovered(self):
        """The two P54-7 rows (1a926809, 14e0616f): closed no_receipt before the receipt existed."""
        self.decide()
        self.a.seams.close(NONCE, "no_receipt")
        self.a.seam_recover()
        self.assertEqual((self.result_events(), self.state()), ([], "no_receipt"), "no receipt: left alone, nothing logged")
        self.write_receipt()
        self.a.seam_recover()
        self.assertEqual(self.state(), "reported")
        (ev,) = self.result_events()
        self.assertTrue(ev["meta"]["valid"] and ev["meta"]["late"])

    def test_an_open_row_with_no_receipt_closes_no_receipt_once_when_the_grace_is_over(self):
        self.decide()
        self.a.saw_post("eng", "t1")
        with mock.patch.object(seam_gate, "GRACE_S", 0):
            self.a.seam_recover()
            self.a.seam_recover()
        (ev,) = self.result_events()
        self.assertFalse(ev["meta"]["valid"])
        self.assertIn("NO VALID RECEIPT", ev["body"])
        self.assertNotIn("recovered late", ev["body"])
        self.assertEqual(self.state(), "no_receipt")

    def test_a_row_with_an_unreadable_stamp_is_past_its_grace(self):
        self.assertEqual(seam_gate.age_s({"issued_at": "soon"}), float("inf"))
        self.assertEqual(seam_gate.age_s({}), float("inf"))
        self.assertLess(seam_gate.age_s({"issued_at": seam_gate._now()}), seam_gate.GRACE_S)

    def test_the_poller_takes_no_receipt_the_posttool_path_would_refuse(self):
        for n, over in enumerate(({"modules": ["room.tests.other"]}, {"wt": "y"}, {"nonce": OTHER},
                                  {"ran_at": "2000-01-01T00:00:00+00:00"}, {"ran_at": "soon"})):
            with self.subTest(over=over):
                self.a.seams = seam_gate.Ledger(self.tmp / f"p{n}.json")
                nonce = f"{n + 1:032x}"
                self.assertEqual(self.decide(self.cmd(nonce=nonce, modules="room.tests.test_a"), tuid=f"p{n}")["decision"], "allow")
                body = {"nonce": nonce, "wt": "x", "modules": ["room.tests.test_a"], "ran": 1, "failures": 0, "errors": 0,
                        "skipped": 0, "ok": True, "ran_at": seam_gate._now(), **over}
                (self.repo / "_scratch" / "desk" / "seam_receipts" / f"{nonce}.json").write_text(json.dumps(body))
                before = len(self.result_events())
                self.a.seam_recover()
                self.assertEqual(len(self.result_events()), before)
                self.assertEqual(json.loads((self.tmp / f"p{n}.json").read_text(encoding="utf-8"))["rows"][nonce]["state"], "open")

    def test_a_ledger_that_cannot_be_read_is_a_named_error_and_a_missing_one_is_no_runs(self):
        self.a.seam_recover()                                               # no ledger file: nothing to do, nothing raised
        self.assertEqual(self.result_events(), [])
        path = self.tmp / "seam_runs.json"
        for junk in ("{", "[1]", "", json.dumps({"rows": []}), json.dumps({"rows": {"k": {"nonce": 1}}}),
                     json.dumps({"rows": {"k": {"nonce": "n", "wt": "x", "state": "lost"}}}),
                     json.dumps({"rows": {"k": {"nonce": 1, "wt": "x", "state": "reported"}}})):      # a reported row is read too
            path.write_text(junk, encoding="utf-8")
            with self.subTest(junk=junk), self.assertRaisesRegex(ValueError, "the seam ledger cannot be read"):
                self.a.seam_recover()
            self.assertEqual(path.read_text(encoding="utf-8"), junk, "the ledger is left as it was")

    def test_an_open_or_no_receipt_row_missing_a_field_closing_reads_raises_by_name_not_a_bare_keyerror(self):
        whole = {"nonce": NONCE, "wt": "x", "state": "open", "chair": "eng", "tool_use_id": "t1", "via": "auto",
                 "issued_at": seam_gate._now(), "modules": ["room.tests.test_a"]}
        path = self.tmp / "seam_runs.json"
        for state in ("open", "no_receipt"):
            for field, bad in (("chair", None), ("tool_use_id", None), ("via", None), ("issued_at", None), ("modules", None),
                               ("chair", 7), ("modules", "room.tests.test_a"), ("issued_at", 5)):
                with self.subTest(state=state, field=field, bad=bad):
                    row = {**whole, "state": state}
                    if bad is None:
                        del row[field]
                    else:
                        row[field] = bad
                    path.write_text(json.dumps({"rows": {NONCE: row}}), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, f"the seam ledger cannot be read: row {NONCE} has no usable {field}"):
                        self.a.seam_recover()
        path.write_text(json.dumps({"rows": {NONCE: {"nonce": NONCE, "wt": "x", "state": "reported"}}}), encoding="utf-8")
        self.a.seam_recover()                                               # a reported row is done: it needs no recovery fields
        path.write_text(json.dumps({"rows": {NONCE: whole}}), encoding="utf-8")
        self.a.seam_recover()                                               # a whole open row inside its grace is fine
        self.assertEqual(self.result_events(), [])

    def test_a_post_for_another_chair_or_an_unknown_call_does_nothing(self):
        self.decide()
        self.write_receipt()
        self.a.saw_post("other", "t1")
        self.assertEqual(self.result_events(), [])
        self.a.saw_post("eng", "nope")
        self.assertEqual(self.result_events(), [])

    def cmd(self, **kw):
        return super().cmd(**dict({"modules": "room.tests.test_a"}, **kw))


if __name__ == "__main__":
    unittest.main()
