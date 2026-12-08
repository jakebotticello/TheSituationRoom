"""P46-14 (G119): the trust step and its ~/.claude.json writer (room/trust_step.py). Every test writes a temp file; none reads or writes the real one.

    python -m unittest room.tests.test_trust_step
"""
import json
import os
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import create_flow, roomconfig, roster_seed, trust_step
from room.create_flow import Step, StepError

ROOT = "C:/projects/personal/newroom"
KEY = "hasTrustDialogAccepted"
IMPORTS = "hasClaudeMdExternalIncludesApproved"      # the external-@import prompt's key (public issue reports; the live walk is the proof)
BOTH = [KEY, IMPORTS]
CHROME = "hasCompletedClaudeInChromeOnboarding"      # top level: the Claude in Chrome intro (owner D2 room:1283400)
ONBOARD = "hasCompletedOnboarding"      # top level: the first-run screen; added only when absent
ECHOED = BOTH + [CHROME, ONBOARD]
SECRET = "SENTINEL-ACCOUNT-VALUE"
OLD = {"projects": {"C:/p/other": {KEY: False, "allowedTools": ["x"]}}, "oauthAccount": {"emailAddress": SECRET, "n": 1}, "numStartups": 7}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.path = self.dir / ".claude.json"

    def put(self, data=OLD):
        self.path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def get(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def only_the_file(self):
        self.assertEqual(os.listdir(self.dir), [".claude.json"])        # no temp file is left behind, whatever the outcome

    def refused(self, text, **kwargs):
        with self.assertRaises(trust_step.TrustRefused) as caught:
            trust_step.trust(ROOT, self.path, **kwargs)
        self.assertIn(text, str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertNotIn(str(self.dir), str(caught.exception))          # the message names ~/.claude.json, never the user's path
        return caught.exception


class Writer(Base):
    def test_it_sets_the_one_key_keeps_every_other_value_and_echoes_only_the_outcome_and_the_key_names(self):
        self.put()
        got = trust_step.trust(ROOT, self.path)
        self.assertEqual(got, {"trust": "set", "keys": ECHOED})
        after = self.get()
        self.assertEqual(after["projects"][ROOT], {KEY: True, IMPORTS: True})
        self.assertIs(after.pop(CHROME), True)
        self.assertIs(after.pop(ONBOARD), True)
        del after["projects"][ROOT]
        self.assertEqual(after, OLD)
        self.assertNotIn(SECRET, json.dumps(got))
        self.only_the_file()

    def test_a_file_that_already_holds_every_key_true_is_left_byte_for_byte_and_reads_already(self):
        self.put({"projects": {ROOT: {KEY: True, IMPORTS: True}}, CHROME: True, ONBOARD: True})
        before = self.path.read_bytes()
        self.assertEqual(trust_step.trust(ROOT, self.path), {"trust": "already", "keys": ECHOED})
        self.assertEqual(self.path.read_bytes(), before)
        self.only_the_file()

    def test_an_onboarding_value_the_person_already_has_is_kept_false_included_and_reads_trusted(self):
        self.put({"projects": {}, ONBOARD: False})
        self.assertEqual(trust_step.trust(ROOT, self.path)["trust"], "set")
        self.assertIs(self.get()[ONBOARD], False)
        self.assertIs(trust_step.read_trusted(ROOT, self.path), True)
        before = self.path.read_bytes()
        self.assertEqual(trust_step.trust(ROOT, self.path)["trust"], "already")
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_trusted_project_with_the_chrome_intro_key_absent_or_false_reads_untrusted_then_gets_it_and_nothing_else_moves(self):
        for label, flag in (("absent", {}), ("false", {CHROME: False})):
            with self.subTest(label):
                old = {"projects": {ROOT: {KEY: True, IMPORTS: True, "mcpServers": {"a": 1}}}, "vendorUnknown": {"n": 1}, **flag}
                self.put(old)
                self.assertIs(trust_step.read_trusted(ROOT, self.path), False)
                self.assertEqual(trust_step.trust(ROOT, self.path), {"trust": "set", "keys": ECHOED})
                after = self.get()
                self.assertIs(after[CHROME], True)
                self.assertEqual(after, {**old, CHROME: True, ONBOARD: True})
                self.assertIs(trust_step.read_trusted(ROOT, self.path), True)
                self.only_the_file()

    def test_an_entry_with_only_the_trust_key_true_gets_the_import_key_and_keeps_its_other_fields(self):
        self.put({"projects": {ROOT: {KEY: True, "mcpServers": {"a": 1}}}})
        self.assertEqual(trust_step.trust(ROOT, self.path)["trust"], "set")
        self.assertEqual(self.get(), {"projects": {ROOT: {KEY: True, IMPORTS: True, "mcpServers": {"a": 1}}}, CHROME: True, ONBOARD: True})

    def test_the_keys_are_exactly_these_two_and_no_warning_shown_key_is_written(self):
        self.assertEqual(list(trust_step.KEYS), BOTH)
        self.put()
        trust_step.trust(ROOT, self.path)
        self.assertEqual(sorted(self.get()["projects"][ROOT]), sorted(BOTH))

    def test_an_existing_entry_for_the_folder_keeps_its_other_fields_and_a_false_key_becomes_true(self):
        self.put({"projects": {ROOT: {KEY: False, "mcpServers": {"a": 1}}}})
        trust_step.trust(ROOT, self.path)
        self.assertEqual(self.get(), {"projects": {ROOT: {KEY: True, IMPORTS: True, "mcpServers": {"a": 1}}}, CHROME: True, ONBOARD: True})

    def test_a_file_with_no_projects_key_gets_one(self):
        self.put({"numStartups": 1})
        trust_step.trust(ROOT, self.path)
        self.assertEqual(self.get(), {"numStartups": 1, "projects": {ROOT: {KEY: True, IMPORTS: True}}, CHROME: True, ONBOARD: True})

    def test_a_missing_file_is_a_named_refusal_and_is_never_created(self):
        self.refused("is missing")
        self.assertEqual(os.listdir(self.dir), [])

    def test_a_file_that_is_not_the_expected_shape_is_refused_by_name_untouched_and_never_quoted(self):
        for label, content, text in (("malformed", '{"oauth": "' + SECRET + '", ', "not valid JSON"), ("a list", "[1, 2]", "does not hold a projects object"),
                                     ("projects is not an object", '{"projects": [1]}', "does not hold a projects object"),
                                     ("entry is not an object", json.dumps({"projects": {ROOT: 5}}), "entry for this folder is not an object"),
                                     ("not utf-8", b"\xff\xfe{}", "not valid JSON")):
            with self.subTest(label):
                self.path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
                before = self.path.read_bytes()
                self.refused(text)
                self.assertEqual(self.path.read_bytes(), before)
                self.only_the_file()

    def test_a_file_that_moves_before_the_replace_is_read_again_once_and_keeps_the_other_sessions_change(self):
        self.put()
        self.changes = 0
        real = trust_step._temp_copy

        def late(path, data, allow=1):
            temp = real(path, data)
            if self.changes < allow:
                self.changes += 1
                self.put({**self.get(), f"late{self.changes}": self.changes})
            return temp
        with mock.patch.object(trust_step, "_temp_copy", late):
            self.assertEqual(trust_step.trust(ROOT, self.path)["trust"], "set")
        after = self.get()
        self.assertEqual((after["late1"], after["projects"][ROOT][KEY], after["numStartups"]), (1, True, 7))
        self.only_the_file()

    def test_a_file_that_moves_on_the_retry_too_is_a_named_refusal_that_writes_nothing(self):
        self.put()
        self.changes = 0
        real = trust_step._temp_copy

        def late(path, data):
            temp = real(path, data)
            self.changes += 1
            self.put({**self.get(), f"late{self.changes}": self.changes})
            return temp
        with mock.patch.object(trust_step, "_temp_copy", late):
            self.refused("changed while it was being read")
        after = self.get()
        self.assertEqual((self.changes, after["late2"], ROOT in after["projects"]), (2, 2, False))      # the other session's file stands, with no trust key
        self.only_the_file()

    def test_a_replace_held_open_is_retried_then_a_named_refusal_that_leaves_the_file_and_no_temp(self):
        self.put()
        before = self.path.read_bytes()
        calls = []

        def held(temp, path):
            calls.append(1)
            raise PermissionError("held")
        with mock.patch.object(trust_step.time, "sleep"):
            self.refused("held open by another process", replace=held)
        self.assertEqual((len(calls), self.path.read_bytes()), (trust_step.REPLACE_TRIES, before))
        self.only_the_file()

    def test_a_replace_held_open_for_a_moment_succeeds_when_it_lets_go(self):
        self.put()
        calls = []

        def held_twice(temp, path):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError("held")
            return os.replace(temp, path)
        with mock.patch.object(trust_step.time, "sleep"):
            self.assertEqual(trust_step.trust(ROOT, self.path, replace=held_twice)["trust"], "set")
        self.only_the_file()

    def test_a_file_another_session_edits_while_the_replace_is_held_is_not_overwritten_it_is_read_again_once(self):
        """revw 1014727: the source is rechecked before EVERY replace attempt, so a hold of several retries cannot overwrite an edit made during it."""
        self.put()
        calls = []

        def held_then_edited(temp, path):
            calls.append(1)
            if len(calls) == 1:
                self.put({**self.get(), "late": 1})
                raise PermissionError("held")
            return os.replace(temp, path)
        with mock.patch.object(trust_step.time, "sleep"):
            self.assertEqual(trust_step.trust(ROOT, self.path, replace=held_then_edited)["trust"], "set")
        after = self.get()
        self.assertEqual((len(calls), after["late"], after["projects"][ROOT][KEY], after["numStartups"]), (2, 1, True, 7))
        self.only_the_file()

    def test_a_file_edited_during_every_held_attempt_is_a_named_refusal_and_the_other_sessions_file_stands(self):
        self.put()
        calls = []

        def held_and_edited(temp, path):
            calls.append(1)
            self.put({**self.get(), f"late{len(calls)}": len(calls)})
            raise PermissionError("held")
        with mock.patch.object(trust_step.time, "sleep"):
            self.refused("changed while it was being read", replace=held_and_edited)
        after = self.get()
        self.assertEqual((len(calls), after["late2"], ROOT in after["projects"]), (2, 2, False))        # one attempt per pass, then the recheck refuses
        self.only_the_file()

    def test_any_other_replace_failure_is_a_named_refusal_with_the_error_type_only(self):
        self.put()

        def broken(temp, path):
            raise OSError(5, f"disk {SECRET}")
        exc = self.refused("could not be replaced (OSError)", replace=broken)
        self.assertNotIn("disk", str(exc))
        self.only_the_file()

    def test_set_means_the_replace_completed_and_a_key_another_process_overwrites_straight_after_is_the_readbacks_to_name(self):
        self.put()

        def clobbered(temp, path):
            os.replace(temp, path)
            self.put({"projects": {}})
        self.assertEqual(trust_step.trust(ROOT, self.path, replace=clobbered)["trust"], "set")
        self.assertIs(trust_step.read_trusted(ROOT, self.path), False)

    def test_a_temp_copy_that_will_not_read_back_is_a_fixed_text_refusal_with_no_path_and_no_temp_left(self):
        """F2: the OSError text carries the temp path (the home folder), so only the type is named."""
        self.put()
        before = self.path.read_bytes()
        with mock.patch.object(pathlib.Path, "read_text", side_effect=PermissionError(13, f"denied {self.dir}")):
            self.refused("could not be read back (PermissionError)")
        self.assertEqual(self.path.read_bytes(), before)
        self.only_the_file()

    def stuck_unlink(self):
        real = pathlib.Path.unlink

        def stuck(path, missing_ok=False):
            if path.name.startswith(".claude-trust-"):
                raise PermissionError(13, f"locked {path}")
            return real(path, missing_ok=missing_ok)
        return mock.patch.object(pathlib.Path, "unlink", stuck)

    def test_a_cleanup_that_fails_is_named_beside_the_primary_refusal_which_stays_first_and_carries_no_path(self):
        self.put()
        calls = []

        def held(temp, path):
            calls.append(1)
            raise PermissionError("held")
        with mock.patch.object(trust_step.time, "sleep"), self.stuck_unlink():
            exc = self.refused("held open by another process; trust was not written", replace=held)
        self.assertTrue(str(exc).endswith(trust_step.RESIDUE))
        self.assertEqual(len([n for n in os.listdir(self.dir) if n.startswith(".claude-trust-")]), 1)       # the residue the message names is real

    def test_a_cleanup_that_fails_after_a_value_cannot_be_written_is_named_too(self):
        self.put('{"projects": {}, "note": "\\ud800' + SECRET + '"}')
        with self.stuck_unlink():
            exc = self.refused("could not be written (UnicodeEncodeError)")
        self.assertTrue(str(exc).endswith(trust_step.RESIDUE))

    def test_a_cleanup_that_fails_after_a_move_is_a_refusal_not_a_silent_second_pass(self):
        self.put()
        real = trust_step._temp_copy

        def late(path, data):
            temp = real(path, data)
            self.put({**self.get(), "late": 1})
            return temp
        with mock.patch.object(trust_step, "_temp_copy", late), self.stuck_unlink():
            exc = self.refused("changed while it was being read")
        self.assertTrue(str(exc).endswith(trust_step.RESIDUE))

    def test_a_new_file_that_does_not_read_back_as_the_old_one_plus_the_key_is_never_replaced_in(self):
        self.put()
        before = self.path.read_bytes()
        real = trust_step._temp_copy
        with mock.patch.object(trust_step, "_temp_copy", lambda path, data: real(path, {k: v for k, v in data.items() if k != "oauthAccount"})):
            self.refused("did not read back")
        self.assertEqual(self.path.read_bytes(), before)
        self.only_the_file()

    def test_a_value_that_cannot_be_written_back_is_named_by_type_and_never_quoted(self):
        self.put('{"projects": {}, "note": "\\ud800' + SECRET + '"}')
        before = self.path.read_bytes()
        self.refused("could not be written (UnicodeEncodeError)")
        self.assertEqual(self.path.read_bytes(), before)
        self.only_the_file()

    def test_the_config_dir_variable_moves_the_file_and_otherwise_it_is_the_home_one(self):
        self.assertEqual(trust_step.config_path({"CLAUDE_CONFIG_DIR": str(self.dir)}), self.path)
        self.assertEqual(trust_step.config_path({}, home=self.dir), self.path)

    def test_read_trusted_answers_true_false_or_none_and_never_raises_or_returns_a_value(self):
        self.assertIsNone(trust_step.read_trusted(ROOT, self.path))
        self.put()
        self.assertIs(trust_step.read_trusted(ROOT, self.path), False)
        trust_step.trust(ROOT, self.path)
        self.assertIs(trust_step.read_trusted(ROOT, self.path), True)
        self.put("{ not json")
        self.assertIsNone(trust_step.read_trusted(ROOT, self.path))


def git_says(out, code=0):
    return lambda *args, **kwargs: types.SimpleNamespace(returncode=code, stdout=out)


class GitRoot(Base):
    def test_the_root_is_the_string_git_prints_once_it_is_proved_to_be_the_folder_itself(self):
        folder = self.dir / "proj"
        folder.mkdir()
        printed = folder.as_posix()
        self.assertEqual(trust_step.git_root(str(folder), git_says(printed + "\n")), printed)

    def test_a_parent_repo_a_git_failure_an_empty_answer_and_a_missing_git_are_named_409s(self):
        folder = self.dir / "proj"
        folder.mkdir()

        def no_git(*args, **kwargs):
            raise FileNotFoundError("git")
        for label, run, text in (("parent", git_says(self.dir.as_posix()), "not its own git root"), ("exit 128", git_says("", 128), "not its own git root"),
                                 ("empty", git_says("\n"), "not its own git root"), ("no git", no_git, "FileNotFoundError")):
            with self.subTest(label), self.assertRaises(StepError) as caught:
                trust_step.git_root(str(folder), run)
            self.assertEqual(caught.exception.status, 409)
            self.assertIn(text, caught.exception.message)

    def test_git_is_read_as_utf_8_so_a_non_ascii_root_is_not_mojibake(self):
        seen = {}

        def run(*args, **kwargs):
            seen.update(kwargs)
            return types.SimpleNamespace(returncode=0, stdout=self.dir.as_posix())
        trust_step.git_root(str(self.dir), run)
        self.assertEqual((seen["encoding"], seen["errors"]), ("utf-8", "replace"))


class Flow(Base):
    """The scaffold row is written the way the real step leaves it: state, intent (what prepare classified) and applied (what scaffold.scaffold
    actually did). A bare state would not prove provenance (revw 1016669)."""

    def setUp(self):
        super().setUp()
        self.store = create_flow.Store(self.dir / "creates")
        self.project = self.dir / "proj"
        self.project.mkdir()
        self.root = self.project.as_posix()

    def stamp(self, create_id):
        (self.project / "canon").mkdir(exist_ok=True)
        (self.project / "canon" / "BOOT.md").write_text(f"---\ncreate: {create_id}\n---\nboot\n", encoding="utf-8")

    def flow(self, state="done", intent="new", applied="new", later=(), stamped=False, replace=os.replace, names=("scaffold", "trust"), form_extra=None):
        form = {"display_name": "B", "project_dir": str(self.project), **(form_extra or {})}
        record = create_flow.new_record(self.store, form, names)
        row = record["steps"][0]
        row.update(state=state, intent={"mode": intent} if intent else None, applied={"mode": applied} if applied else None)
        for name in later:
            next(r for r in record["steps"] if r["step"] == name)["state"] = "done"
        if stamped:
            self.stamp(record["create_id"])
        self.store.save(record)
        steps = {"scaffold": Step(), "trust": trust_step.TrustStep(path=self.path, run=git_says(self.root), replace=replace)}
        return create_flow.Flow(self.store, steps, record["create_id"])

    def step(self, flow, name="trust"):
        return next(r for r in flow.record()["steps"] if r["step"] == name)

    def test_a_folder_built_new_is_trusted_and_the_echo_has_the_outcome_and_key_names_only(self):
        self.put()
        flow = self.flow()
        flow.advance()
        step = self.step(flow)
        self.assertEqual((step["state"], step["echo"]), ("done", {"trust": "set", "keys": ECHOED}))
        self.assertEqual(self.get()["projects"][self.root], {KEY: True, IMPORTS: True})
        self.assertIs(self.get()["projects"][self.root][KEY], True)
        for text in (SECRET, self.root, str(self.dir)):
            self.assertNotIn(text, json.dumps(step["echo"]))

    def test_a_resume_of_this_creates_own_new_scaffold_is_trusted_only_when_BOOT_carries_its_id(self):
        self.put()
        flow = self.flow(intent="resume", stamped=True)
        flow.advance()
        self.assertEqual(self.step(flow)["state"], "done")

    def test_every_scaffold_outcome_is_trusted_new_resume_fill_kept_unproved_adopts_and_scaffold_false(self):
        """The owner 1036014 "Always trust the repo" (after D1 1035832): trust no longer reads the scaffold row's mode, intent or stamp, so a new build,
        a resume (stamped or not), a fill (done or kept), a crash-adopted record, a kept record with no intent and a skipped scaffold (scaffold
        false) all trust the same root; a typed canon_foundation changes nothing."""
        cases = (("new", {}), ("resume stamped", {"intent": "resume", "stamped": True}), ("resume unstamped", {"intent": "resume"}),
                 ("fill done", {"intent": "fill", "applied": "adopt"}), ("fill kept", {"state": "kept", "intent": "fill", "applied": "adopt"}),
                 ("fill, typed canon_foundation", {"intent": "fill", "applied": "adopt", "form_extra": {"canon_foundation": "C:/elsewhere/foundation"}}),
                 ("crash adopted fill", {"intent": "fill", "applied": "fill"}), ("kept by prepare, no intent", {"state": "kept", "intent": None, "applied": None}),
                 ("scaffold false (skipped)", {"state": "skipped", "intent": None, "applied": None}))
        for label, kwargs in cases:
            with self.subTest(label):
                self.put()
                flow = self.flow(**kwargs)
                flow.advance()
                step = self.step(flow)
                self.assertEqual((step["state"], step["echo"]), ("done", {"trust": "set", "keys": ECHOED}))
                self.assertEqual(self.get()["projects"][self.root], {KEY: True, IMPORTS: True})

    def test_a_paused_create_touches_the_claude_file_not_at_all_until_it_is_resumed(self):
        """P49-27: start_now false waits before trust, the task step's own test, so an absent file stays absent, a present one is byte-identical,
        and nothing after trust has run; the Resume (start_now true) then writes the trust."""
        for present in (False, True):
            with self.subTest(present=present):
                self.path.unlink(missing_ok=True)
                if present:
                    self.put()
                before = self.path.read_bytes() if present else None
                flow = self.flow(form_extra={"start_now": False})
                flow.advance()
                step = self.step(flow)
                self.assertEqual(step["state"], "waiting")
                self.assertIn("start-now is off", step["reason"])
                self.assertEqual(self.path.exists(), present)
                self.assertEqual(self.path.read_bytes() if present else None, before)
        record = flow.record()                                   # the present case's record: Resume sets start_now true
        record["form"]["start_now"] = True
        self.store.save(record)
        flow.advance()
        self.assertEqual((self.step(flow)["state"], self.get()["projects"][self.root][KEY]), ("done", True))

    def seeded(self, *vendors, raw=None):
        """A flow whose registry row points at a room home with a roster seed: the OC on vendors[0], one ENG per further vendor, or `raw` text."""
        home = self.dir / "home"
        home.mkdir(exist_ok=True)
        if raw is None:
            cfg = roomconfig.current()
            chairs = roster_seed.build(str(self.project), [], cfg, oc_vendor=vendors[0])
            chairs.update({f"eng{n}": roomconfig.Chair(vendor=v, workspace=None, roles=("ENG",)) for n, v in enumerate(vendors[1:], 2)})
            roster_seed.write(home, chairs, str(self.project), cfg)
        else:
            (home / roster_seed.SEED_FILE).write_text(raw, encoding="utf-8")
        flow = self.flow(names=("scaffold", "registry", "trust"))
        record = flow.record()
        record["steps"][1].update(state="done", applied={"entry": {"room_home": str(home), "project_dir": str(self.project)}})
        self.store.save(record)
        return flow

    def test_a_room_with_no_claude_seat_is_skipped_and_the_claude_file_is_not_touched(self):
        """A Codex-only PC has no ~/.claude.json, and the missing-file refusal stopped its room at trust."""
        for present in (False, True):
            with self.subTest(present=present):
                if present:
                    self.put()
                before = self.path.read_bytes() if present else None
                flow = self.seeded("codex", "codex")
                flow.advance()
                step = self.step(flow)
                self.assertEqual(step["state"], "skipped")
                self.assertIn("no seat of this room runs on Claude", step["reason"])
                self.assertEqual(self.path.read_bytes() if self.path.exists() else None, before)

    def test_one_claude_seat_or_a_roster_that_will_not_read_keeps_the_trust_step_and_its_refusal(self):
        for label, vendors, raw in (("claude OC", ("claude",), None), ("codex OC, one Claude seat", ("codex", "claude"), None),
                                    ("unreadable seed", (), "{nope")):
            with self.subTest(label):
                self.path.unlink(missing_ok=True)
                flow = self.seeded(*vendors, raw=raw)
                flow.advance()
                step = self.step(flow)
                self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
                self.assertIn("is missing", step["reason"])
                self.put()
                flow.advance(resume=True)
                self.assertEqual(self.step(flow)["state"], "done")

    def test_a_failed_scaffold_never_reaches_trust_and_the_file_is_not_read(self):
        flow = self.flow(state="failed")
        flow.advance()
        self.assertEqual(self.step(flow)["state"], "pending")
        self.assertFalse(self.path.exists())

    def test_a_record_whose_task_boot_or_seats_step_has_advanced_skips_trust_with_a_truthful_reason(self):
        """F6: a Resume of a pre-trust record inserts trust as pending before steps that are already final; a late write clears nothing."""
        for name in trust_step.LATER:
            with self.subTest(name):
                self.put()
                flow = self.flow(later=(name,), names=("scaffold", "trust", "task", "boot", "seats"))
                flow.advance()
                step = self.step(flow)
                self.assertEqual(step["state"], "skipped")
                self.assertIn("already advanced", step["reason"])
                self.assertNotIn(self.root, json.dumps(self.get()))

    def test_a_refusal_fails_the_step_by_name_with_a_409_and_a_resume_trusts_once_the_file_is_there(self):
        flow = self.flow()
        flow.advance()
        step = self.step(flow)
        self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
        self.assertIn("is missing", step["reason"])
        self.put()
        flow.advance(resume=True)
        self.assertEqual(self.step(flow)["state"], "done")
        self.assertIs(self.get()["projects"][self.root][KEY], True)

    def test_a_folder_that_is_not_its_own_git_root_fails_before_the_file_is_read(self):
        flow = self.flow()
        flow.steps["trust"] = trust_step.TrustStep(path=self.path, run=git_says(self.dir.as_posix()))
        flow.advance()
        step = self.step(flow)
        self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
        self.assertFalse(self.path.exists())

    def test_a_write_another_process_overwrites_straight_after_the_replace_fails_the_step_by_the_readback(self):
        """F3: apply says set (the replace completed) and the readback, not a second read in the writer, names the missing key."""
        self.put()

        def clobbered(temp, path):
            os.replace(temp, path)
            self.put({"projects": {}})
        flow = self.flow(replace=clobbered)
        flow.advance()
        step = self.step(flow)
        self.assertEqual((step["state"], step["echo"]), ("failed", {"status": 409}))
        self.assertIn("not in ~/.claude.json after the write", step["reason"])
        self.assertNotIn("not written", step["reason"])

    def test_the_verdict_is_green_only_when_the_key_reads_back(self):
        step = trust_step.TrustStep(path=self.path)
        applied = {"trust": "set", "keys": [KEY]}
        self.assertEqual(step.verdict(None, {"root": ROOT}, applied, {"trusted": True}).state, "done")
        self.assertEqual(step.verdict(None, {"root": ROOT}, applied, {"trusted": False}).state, "failed")
        got = step.verdict(None, {"root": ROOT}, applied, {"trusted": None})
        self.assertEqual((got.state, got.echo), ("failed", {"status": 409}))
        self.assertIn("not proved", got.reason)


