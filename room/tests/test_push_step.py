"""P46-5 (c): room/push_step.py, the Create Room flow's first-push step, driven by the create_flow runner with a scripted Steward link and a
real git repo in a temporary folder (machine and user git config off). No broker, network or room is touched.

    python -m unittest room.tests.test_push_step
"""
import os
import pathlib
import re
import subprocess
import tempfile
import types
import unittest
from unittest import mock

from pushbroker import policy
from room import create_flow, push_step, steward, steward_link

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
STRANGER = "9" * 40


def isolated(args, **kw):
    return subprocess.run(args, env=ENV, **kw)


class Link:
    """A scripted Steward link: `heads` answers the remote reads in order (the last one repeats), `pushes` the push calls, `accounts` the account list."""

    def __init__(self, heads, pushes=(), accounts=()):
        self.heads, self.pushes, self.accounts, self.calls = list(heads), list(pushes), list(accounts), []

    def __call__(self, room_id, endpoint, body=None, receipt_id=None):
        self.calls.append((room_id, endpoint, body, receipt_id))
        script = {"remote": self.heads, "accounts": self.accounts}.get(endpoint, self.pushes)
        item = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(item, Exception):
            raise item
        return item

    def sent(self):
        return [call for call in self.calls if call[1] == "push"]


ABSENT = (200, {"status": "absent", "destination": "acme/widgets", "ref": "refs/heads/main"}, "r")


def head(oid):
    return 200, {"status": "head", "oid": oid, "destination": "acme/widgets", "ref": "refs/heads/main"}, "r"


SUBMITTED = (200, {"outcome": "submitted", "status": "pending", "attempt_id": "a" * 32}, "r")
APPROVAL = (409, {"error": "refused", "detail": "broker refused: approval pending; resubmit after the tap; attempt " + "b" * 32}, "r")      # the real shape (server._error): kind in error, text in detail


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.root = self.tmp / "proj"
        self.root.mkdir()
        self.git("init", "--initial-branch=main")
        self.commit("one")
        self.store = create_flow.Store(self.tmp / "creates")

    def git(self, *args):
        result = isolated(["git", "-C", str(self.root), *args], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def commit(self, name):
        (self.root / name).write_text(name + "\n", encoding="utf-8")
        self.git("add", name)
        self.git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-m", name)
        return self.git("rev-parse", "HEAD")

    def flow(self, link, room_id="newroom", **extra):
        form = {"project_dir": str(self.root), "owner": "Acme", "repo": "Widgets", **extra}
        record = create_flow.new_record(self.store, form, ("push",))
        if room_id:
            record["room_id"] = room_id
            self.store.save(record)
        step = push_step.PushStep(call=link, run=isolated)
        return record["create_id"], create_flow.Flow(self.store, {"push": step}, record["create_id"])

    def rec(self, create_id):
        return self.store.load(create_id)["steps"][0]


class FirstPush(Base):
    def test_an_empty_remote_gets_one_expect_absent_submission_then_waits_and_finishes_when_the_head_is_the_tip(self):
        tip = self.git("rev-parse", "HEAD")
        link = Link([ABSENT, ABSENT, ABSENT, head(tip)], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("not finished", rec["reason"])
        self.assertIn("attempt " + "a" * 12, rec["reason"])              # orch 996902: the wait names the attempt and says it is not resubmitted
        self.assertIn("not resubmitted", rec["reason"])
        (room, endpoint, body, receipt), = link.sent()
        self.assertEqual((room, body), ("newroom", {"owner": "acme", "repo": "widgets", "commit_oid": tip, "expect": {"absent": True}}))
        self.assertRegex(receipt, r"[0-9a-f]{32}\Z")
        self.assertEqual(rec["intent"], {"owner": "acme", "repo": "widgets", "tip": tip})
        flow.advance()                                       # the watch's tick: a read only, nothing is sent again
        self.assertEqual(len(link.sent()), 1)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["echo"]["remote"]), ("done", "head"))
        self.assertEqual(len(link.sent()), 1)

    def test_a_remote_that_already_has_the_tip_is_kept_and_nothing_is_sent(self):
        tip = self.git("rev-parse", "HEAD")
        link = Link([head(tip)])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["reason"]), ("kept", "already pushed"))
        self.assertEqual(link.sent(), [])

    def test_an_ancestor_head_is_submitted_against_that_head(self):
        first = self.git("rev-parse", "HEAD")
        tip = self.commit("two")
        link = Link([head(first), head(first)], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        (_, _, body, _), = link.sent()
        self.assertEqual((body["commit_oid"], body["expect"]), (tip, {"head": first}))

    def test_a_head_that_is_not_an_ancestor_is_refused_by_name_and_nothing_is_sent(self):
        link = Link([head(STRANGER), head(STRANGER)])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("not an ancestor", rec["reason"])
        self.assertIn("nothing was forced", rec["reason"])
        self.assertEqual(link.sent(), [])

    def test_the_head_moving_to_something_else_after_the_push_fails(self):
        link = Link([ABSENT, ABSENT, head(STRANGER)], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("moved to", rec["reason"])


class Tap(Base):
    def test_a_refusal_for_the_missing_tap_waits_with_a_prompt_and_the_next_run_resubmits_under_a_new_receipt(self):
        link = Link([ABSENT], [APPROVAL, SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["reason"], rec["prompt"]), ("waiting", "approval pending: tap, then Resume", push_step.PROMPT))
        self.assertIsNone(rec["applied"])                    # again=True: the runner cleared it, the intent stays
        self.assertIsNotNone(rec["intent"])
        self.assertEqual(len(link.sent()), 1)
        flow.advance()                                       # an ordinary advance (the watch's tick) never resubmits before the tap's Resume
        self.assertEqual(len(link.sent()), 1)
        flow.advance(resume=True)
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["applied"]["outcome"]), ("waiting", "submitted"))
        first, second = link.sent()
        self.assertNotEqual(first[3], second[3])
        self.assertEqual(first[2], second[2])

    def test_the_watch_sends_no_second_push_while_the_tap_is_owed_and_ends_naming_the_prompt(self):
        """revw 988515: the watch advances without resume, and a waiting step with a prompt must not be applied again by it."""
        link = Link([ABSENT], [APPROVAL, SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        create_flow._WATCHES[create_id] = 1
        said = []
        create_flow._watch(lambda cid: flow, self.store, create_id, 1, said.append, 60, 1, lambda s: None, lambda: 0)
        self.assertEqual(len(link.sent()), 1)
        self.assertEqual(self.store.load(create_id)["watch"]["state"], "ended")
        self.assertIn("named prompt", self.store.load(create_id)["watch"]["why"])
        flow.advance(resume=True)                            # The owner's Resume after the tap is the one thing that resubmits
        self.assertEqual(len(link.sent()), 2)

    def test_another_refusals_own_text_reaches_the_step_not_the_bare_kind(self):          # qc_a/Fable 996341 F1
        link = Link([ABSENT], [(409, {"error": "refused", "detail": "broker refused: repo is bound to another destination"}, "r")])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("bound to another destination", rec["reason"])
        self.assertNotIn("refused: refused", rec["reason"])

    def test_no_other_outcome_is_ever_applied_again(self):
        link = Link([ABSENT], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        for _ in range(3):
            flow.advance(resume=True)
        self.assertEqual(len(link.sent()), 1)


UNBOUND_READ = (409, {"error": "refused", "detail": "room is not bound to a repo yet; no push has been approved"}, "r")      # the broker's head read of a room whose first push was never tapped
NO_KEY_READ = (409, {"error": "refused", "detail": "owner has no enrolled credential"}, "r")
NO_KEY_PUSH = (409, {"error": "refused", "detail": "broker refused: owner has no enrolled credential; attempt " + "c" * 32}, "r")      # the submit's shape (steward_push._refuse)


class Readiness(Base):
    """P46-19 (orch 1020115, revw 1020272): the push step owns the broker's readiness, in the broker's own order: credential, then the ask and the
    tap, then the binding. A new room is unbound until the tap, so the head read that comes first must not stop the submit that raises the ask."""

    def test_the_two_broker_texts_the_step_matches_are_the_ones_the_broker_source_raises(self):
        """orch 1020226: the match keys on the broker's exact text, so a drift in either file fails here, not silently in a live Create."""
        source = (pathlib.Path(policy.__file__).parent / "grants.py").read_text(encoding="utf-8")
        for constant, text in ((push_step.UNBOUND, "room is not bound to a repo yet; no push has been approved"),
                               (push_step.NO_CREDENTIAL, "owner has no enrolled credential"), (push_step.APPROVAL, "approval pending")):
            self.assertEqual(constant, text)
            self.assertIn(f'Refused("{text}', source)
        self.assertEqual(UNBOUND_READ[1]["detail"], push_step.UNBOUND)
        self.assertIn(push_step.NO_CREDENTIAL, NO_KEY_PUSH[1]["detail"])

    def test_the_reason_remote_head_makes_for_the_unbound_refusal_is_exactly_the_one_the_step_reads_as_absent(self):
        """revw 1020961: the step compares equal to the wrapped reason, so a change to remote_head's wording fails here and not silently live."""
        seen = push_step.remote_head(lambda *args, **kwargs: UNBOUND_READ, "newroom", "acme", "widgets")
        self.assertEqual((seen["status"], seen["reason"]), ("refused", push_step.UNBOUND_READ))
        self.assertEqual(push_step.UNBOUND_READ, "the room answered 409: room is not bound to a repo yet; no push has been approved")

    def test_an_unbound_room_submits_expect_absent_then_waits_on_the_tap_and_finishes_after_it(self):
        link = Link([UNBOUND_READ, UNBOUND_READ, UNBOUND_READ, ABSENT], [APPROVAL, SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["reason"], rec["prompt"]), ("waiting", "approval pending: tap, then Resume", push_step.PROMPT))
        (_, _, body, _), = link.sent()
        self.assertEqual(body["expect"], {"absent": True})
        flow.advance(resume=True)                            # the tap bound the room: the head reads now answer
        first, second = link.sent()
        self.assertEqual(second[2], first[2])
        self.assertNotEqual(first[3], second[3])
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["applied"]["outcome"]), ("waiting", "submitted"))

    def test_only_the_exact_unbound_text_reads_as_absent_every_other_refusal_keeps_its_text_and_fails(self):
        for detail in ("room is bound to someone/else", "room not in registry", "branch not enrolled for this room", "invalid destination",
                       "room is not bound to a repo yet",                                              # the phrase's prefix alone
                       "something else: " + push_step.UNBOUND,                                         # a lookalike that contains the whole text
                       push_step.UNBOUND + "; also another thing"):                                    # the whole text plus more
            with self.subTest(detail=detail):
                link = Link([(409, {"error": "refused", "detail": detail}, "r")], [SUBMITTED])
                create_id, flow = self.flow(link)
                flow.advance()
                rec = self.rec(create_id)
                self.assertEqual(rec["state"], "failed")
                self.assertIn(detail, rec["reason"])
                self.assertEqual(link.sent(), [])

    def test_an_unbound_text_with_a_different_status_or_a_transport_error_is_not_absent(self):
        for answer in ((503, {"error": "unavailable", "detail": "room is not bound to a repo yet"}, "r"),
                       steward_link.StewardLinkError("unreachable", "room newroom is not running")):
            with self.subTest(answer=answer):
                link = Link([answer], [SUBMITTED])
                create_id, flow = self.flow(link)
                flow.advance()
                self.assertEqual((self.rec(create_id)["state"], link.sent()), ("waiting", []))

    def test_a_submit_refused_for_no_owner_credential_waits_on_j1_and_one_resume_resubmits_under_a_new_receipt(self):
        link = Link([UNBOUND_READ, UNBOUND_READ, UNBOUND_READ, UNBOUND_READ], [NO_KEY_PUSH, APPROVAL])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"]), ("waiting", push_step.J1))
        self.assertIn("no enrolled credential", rec["reason"])
        self.assertIsNone(rec["applied"])                    # again=True: the intent stays
        flow.advance()                                       # the watch's tick never resubmits while J1 is owed
        self.assertEqual(len(link.sent()), 1)
        flow.advance(resume=True)                            # The owner enrolled the key: the broker now asks for the tap
        first, second = link.sent()
        self.assertNotEqual(first[3], second[3])
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"]), ("waiting", push_step.PROMPT))

    def test_a_remote_head_read_refused_for_no_owner_credential_waits_on_j1_in_prepare_and_sends_nothing(self):
        link = Link([NO_KEY_READ])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"], rec["intent"]), ("waiting", push_step.J1, None))
        self.assertEqual(link.sent(), [])

    def test_a_key_that_goes_away_after_prepare_sends_nothing_and_one_resume_submits_once_it_is_back(self):
        link = Link([ABSENT, NO_KEY_READ, NO_KEY_READ, ABSENT], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"], link.sent()), ("waiting", push_step.J1, []))
        flow.advance(resume=True)
        self.assertEqual(len(link.sent()), 1)

    def test_a_readback_that_finds_the_key_missing_waits_on_j1_instead_of_failing(self):
        link = Link([ABSENT, ABSENT, NO_KEY_READ], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"]), ("waiting", push_step.J1))

    def test_a_200_failed_read_that_says_the_credential_is_not_enrolled_waits_on_j1_in_prepare_and_in_the_verdict(self):
        failed = (200, {"status": "failed", "reason": "credential not enrolled"}, "r")
        link = Link([failed])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"], rec["intent"]), ("waiting", push_step.J1, None))
        link = Link([ABSENT, ABSENT, failed], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertEqual((self.rec(create_id)["state"], self.rec(create_id)["prompt"]), ("waiting", push_step.J1))
        link = Link([(200, {"status": "failed", "reason": "timeout"}, "r")])      # any other unreadable head still waits with no prompt
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertEqual((self.rec(create_id)["state"], self.rec(create_id)["prompt"]), ("waiting", None))


class Stranded(Base):
    """f-r F2/F5 (qc_a 1022279, revw 1022634): an unbound readback must not strand an ambiguous or submitted push, and an `already` push whose head is
    gone must not read as submitted. Each ends failed by name; only the owner's Resume clears `applied`, re-reads and submits again under the lease."""

    LOST = steward_link.StewardLinkError("timeout", "room newroom gave no answer within 90 s (push response); the request was sent and may have acted")

    def resumed_once(self, link, create_id, flow):
        """A plain advance does nothing to a failed step; one Resume re-reads and submits again under a NEW receipt."""
        sent = len(link.sent())
        flow.advance()
        self.assertEqual(len(link.sent()), sent)
        flow.advance(resume=True)
        self.assertEqual(len(link.sent()), sent + 1)
        first, second = link.sent()[-2:]
        self.assertNotEqual(first[3], second[3])
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["applied"]["outcome"]), ("waiting", "submitted"))

    def test_an_ambiguous_first_submit_in_a_room_that_is_still_unbound_fails_by_name_and_one_resume_submits_again(self):
        link = Link([UNBOUND_READ, UNBOUND_READ, UNBOUND_READ, ABSENT], [self.LOST, SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["prompt"]), ("failed", None))
        self.assertIn("still not bound", rec["reason"])
        self.assertIn("earlier push did not land", rec["reason"])
        self.assertEqual(rec["echo"]["outcome"], "ambiguous")
        self.resumed_once(link, create_id, flow)

    def test_a_submitted_push_read_back_as_unbound_fails_by_name_and_one_resume_submits_again(self):
        link = Link([ABSENT, ABSENT, UNBOUND_READ, ABSENT], [SUBMITTED, SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["echo"]["outcome"]), ("failed", "submitted"))
        self.assertIn("still not bound", rec["reason"])
        self.resumed_once(link, create_id, flow)

    def test_an_ambiguous_or_submitted_push_with_a_genuinely_absent_head_still_waits_and_is_never_resubmitted(self):
        for pushes in ([self.LOST], [SUBMITTED]):
            with self.subTest(outcome=pushes[0]):
                link = Link([ABSENT], pushes)
                create_id, flow = self.flow(link)
                flow.advance()
                flow.advance(resume=True)
                self.assertEqual((self.rec(create_id)["state"], len(link.sent())), ("waiting", 1))

    def test_an_already_outcome_whose_head_is_gone_fails_by_name_instead_of_claiming_a_submission(self):
        tip = self.git("rev-parse", "HEAD")
        for label, readback in (("absent", ABSENT), ("unbound", UNBOUND_READ)):
            with self.subTest(readback=label):
                link = Link([ABSENT, head(tip), readback, ABSENT], [SUBMITTED])
                create_id, flow = self.flow(link)
                flow.advance()
                rec = self.rec(create_id)
                self.assertEqual((rec["state"], rec["echo"]["outcome"], link.sent()), ("failed", "already", []))
                self.assertIn("was the local tip when this step looked and is not now", rec["reason"])
                self.assertNotIn("submitted", rec["reason"])
                flow.advance(resume=True)                    # Resume re-reads: the head is absent, so it pushes under expect absent, never forced
                (_, _, body, _), = link.sent()
                self.assertEqual(body["expect"], {"absent": True})

    def test_the_tap_and_credential_waits_keep_their_priority_over_the_unbound_failure(self):
        for pushes, prompt in (([APPROVAL], push_step.PROMPT), ([NO_KEY_PUSH], push_step.J1)):
            with self.subTest(prompt=prompt):
                link = Link([UNBOUND_READ], pushes)
                create_id, flow = self.flow(link)
                flow.advance()
                rec = self.rec(create_id)
                self.assertEqual((rec["state"], rec["prompt"]), ("waiting", prompt))


LISTED = (200, {"accounts": [{"label": "acct1", "owner": "acme"}]}, "r")
OTHER_OWNER = (200, {"accounts": [{"label": "acct1", "owner": "other"}]}, "r")


class Account(Base):
    """orch 990315/990621: the dropdown's chosen account is rechecked against the broker's enrollment for the owner before anything is sent."""

    def accounts_read(self, link):
        return [call for call in link.calls if call[1] == "accounts"]

    def test_the_chosen_account_is_confirmed_for_the_owner_and_the_push_names_that_owner(self):
        link = Link([ABSENT], [SUBMITTED], [LISTED])
        create_id, flow = self.flow(link, account="acct1")
        flow.advance()
        self.assertEqual(self.rec(create_id)["state"], "waiting")
        (_, _, body, _), = link.sent()
        self.assertEqual(body["owner"], "acme")
        self.assertEqual({call[0] for call in self.accounts_read(link)}, {steward.ROOM_ID})       # the steward room's own push client lists them
        self.assertEqual(len(self.accounts_read(link)), 2)                                           # at prepare and again just before the submit

    def test_a_form_with_no_account_reads_no_list_and_claims_nothing(self):
        link = Link([ABSENT], [SUBMITTED])
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertEqual((self.accounts_read(link), len(link.sent())), ([], 1))

    def test_an_account_gone_or_now_another_owners_refuses_by_name_and_sends_nothing(self):
        for answer in (OTHER_OWNER, (200, {"accounts": []}, "r")):
            with self.subTest(answer=answer):
                link = Link([ABSENT], [SUBMITTED], [answer])
                create_id, flow = self.flow(link, account="acct1")
                flow.advance()
                rec = self.rec(create_id)
                self.assertEqual(rec["state"], "failed")
                self.assertIn("account_changed", rec["reason"])
                self.assertEqual(link.sent(), [])

    def test_an_unreadable_list_fails_closed_by_name(self):
        for answer in (steward_link.StewardLinkError("not-enrolled", "room steward is not enrolled"), (409, {"error": "x"}, "r"), (200, {}, "r")):
            with self.subTest(answer=answer):
                link = Link([ABSENT], [SUBMITTED], [answer])
                create_id, flow = self.flow(link, account="acct1")
                flow.advance()
                rec = self.rec(create_id)
                self.assertEqual(rec["state"], "failed")
                self.assertIn("account_unreadable", rec["reason"])
                self.assertEqual(link.sent(), [])

    def test_the_owner_matches_whatever_case_the_broker_enrolled_it_in_and_extra_keys_do_not_matter(self):      # Fable F8
        for row in ({"label": "acct1", "owner": "Acme"}, {"label": "acct1", "owner": "acme", "since": "x"}):
            with self.subTest(row=row):
                link = Link([ABSENT], [SUBMITTED], [(200, {"accounts": [row]}, "r")])
                create_id, flow = self.flow(link, account="acct1")
                flow.advance()
                self.assertEqual(self.rec(create_id)["state"], "waiting")
                self.assertEqual(len(link.sent()), 1)

    def test_an_enrollment_that_changes_between_prepare_and_the_submit_sends_nothing(self):
        link = Link([ABSENT], [SUBMITTED], [LISTED, OTHER_OWNER])
        create_id, flow = self.flow(link, account="acct1")
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("account_changed", rec["reason"])
        self.assertEqual(link.sent(), [])


class Client:
    """A stand-in for the Steward runtime's push client: what Client.accounts(actor) answers, or raises."""

    def __init__(self, rows=(), error=None):
        self.rows, self.error, self.actors = list(rows), error, []

    def accounts(self, actor):
        self.actors.append(actor)
        if self.error:
            raise self.error
        return self.rows


class AccountReader(Base):
    """orch 996969, revw 996926: the account list is read in-process through the Create host's own Steward push client, and fails closed by name
    (never an empty list, never another room's client) when nothing is bound, the runtime is not up, or the broker refuses."""

    def setUp(self):
        super().setUp()
        self.addCleanup(push_step.bind_accounts, None)

    def unavailable(self):
        with self.assertRaises(steward_link.StewardLinkError) as caught:
            push_step.step_call(steward.ROOM_ID, "accounts", {})
        self.assertEqual(caught.exception.kind, "unavailable")
        self.assertIn("account list unavailable", str(caught.exception))
        return str(caught.exception)

    def test_a_standalone_process_binds_nothing_and_the_read_is_unavailable_not_empty(self):
        push_step.bind_accounts(None)
        self.unavailable()
        problem = push_step.account_problem(push_step.step_call, {"account": "acct1"}, "acme")
        self.assertTrue(problem.startswith("account_unreadable:") and "account list unavailable" in problem, problem)

    def test_a_runtime_that_is_not_up_is_unavailable(self):
        push_step.bind_accounts(lambda: None)
        self.unavailable()

    def test_the_composed_host_reads_label_and_owner_through_its_own_client_as_the_steward(self):
        client = Client([{"label": "acct1", "owner": "acme"}])
        push_step.bind_accounts(lambda: client)
        self.assertEqual(push_step.step_call(steward.ROOM_ID, "accounts", {}), (200, {"accounts": [{"label": "acct1", "owner": "acme"}]}, ""))
        self.assertIsNone(push_step.account_problem(push_step.step_call, {"account": "acct1"}, "acme"))
        self.assertEqual(len(client.actors), 2)
        for actor in client.actors:
            self.assertEqual((actor["chair"], actor["generation"]), ("steward", 0))
            self.assertRegex(actor["session"], r"[0-9a-f]{32}\Z")

    def test_a_refusing_broker_is_unavailable_with_its_reason(self):
        push_step.bind_accounts(lambda: Client(error=policy.Refused("broker registration refused")))
        self.assertIn("broker registration refused", self.unavailable())

    def test_every_other_endpoint_still_goes_over_the_steward_link(self):
        with mock.patch.object(push_step.steward_link, "call", return_value=(200, {"status": "absent"}, "r")) as link:
            self.assertEqual(push_step.step_call("newroom", "remote", {"owner": "acme"}, "r1"), (200, {"status": "absent"}, "r"))
        link.assert_called_once_with("newroom", "remote", {"owner": "acme"}, "r1")

    def test_the_push_step_with_an_account_and_no_bound_client_fails_closed_and_sends_nothing(self):
        push_step.bind_accounts(None)
        link = Link([ABSENT], [SUBMITTED])
        route = lambda room, endpoint, body=None, receipt=None: (push_step.step_call(room, endpoint, body, receipt)
                                                                  if endpoint == "accounts" else link(room, endpoint, body, receipt))
        record = create_flow.new_record(self.store, {"project_dir": str(self.root), "owner": "Acme", "repo": "Widgets", "account": "acct1"}, ("push",))
        record["room_id"] = "newroom"
        self.store.save(record)
        create_flow.Flow(self.store, {"push": push_step.PushStep(call=route, run=isolated)}, record["create_id"]).advance()
        rec = self.store.load(record["create_id"])["steps"][0]
        self.assertEqual(rec["state"], "failed")
        self.assertIn("account_unreadable", rec["reason"])
        self.assertIn("unavailable", rec["reason"])
        self.assertEqual(link.sent(), [])


class Unknowns(Base):
    def test_a_timeout_after_the_request_left_is_ambiguous_and_never_resubmitted(self):
        lost = steward_link.StewardLinkError("timeout", "room newroom gave no answer within 90 s (push response); the request was sent and may have acted, never replayed automatically")
        link = Link([ABSENT], [lost])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual((rec["state"], rec["applied"]["outcome"]), ("waiting", "ambiguous"))
        self.assertIn("not resubmitted", rec["reason"])
        flow.advance()
        flow.advance(resume=True)
        self.assertEqual(len(link.sent()), 1)

    def test_a_connection_lost_after_the_request_began_to_leave_is_ambiguous_not_unsent(self):       # Fable F4
        lost = steward_link.StewardLinkError("unreachable", "room newroom did not answer (the request had begun to leave)")
        link = Link([ABSENT], [lost])
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertEqual(self.rec(create_id)["applied"]["outcome"], "ambiguous")
        flow.advance(resume=True)
        self.assertEqual(len(link.sent()), 1)

    def test_a_refused_remote_read_fails_naming_the_rooms_own_reason_and_no_push_client_still_waits(self):      # Fable F7, qc_a 996845
        link = Link([(409, {"error": "refused", "detail": "room is bound to another repository"}, "r")])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("bound to another repository", rec["reason"])
        self.assertEqual(link.sent(), [])
        link = Link([(503, {"error": "unavailable", "detail": "this room has no push client"}, "r")])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("no push client", rec["reason"])

    def test_remote_head_is_a_module_read_the_verify_step_shares_and_asks_the_room_for_the_owner_and_repo(self):
        asked = []

        def call(room_id, endpoint, body):
            asked.append((room_id, endpoint, body))
            return 200, {"status": "head", "oid": "c" * 40}, "r"
        self.assertEqual(push_step.remote_head(call, "newroom", "acme", "web"), {"status": "head", "oid": "c" * 40, "reason": None})
        self.assertEqual(asked, [("newroom", "remote", {"owner": "acme", "repo": "web"})])

    def test_an_ambiguous_answer_from_the_room_names_its_attempt_and_a_timeout_names_none(self):      # qc_a 997015
        link = Link([ABSENT], [(200, {"outcome": "ambiguous", "attempt_id": "d" * 32}, "r")])
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertIn("attempt " + "d" * 12, self.rec(create_id)["reason"])
        lost = steward_link.StewardLinkError("timeout", "room newroom gave no answer within 90 s (push response); the request was sent and may have acted")
        create_id, flow = self.flow(Link([ABSENT], [lost]))
        flow.advance()
        self.assertNotIn("attempt", self.rec(create_id)["reason"])

    def test_a_push_the_link_never_sent_is_a_named_failure(self):
        link = Link([ABSENT], [steward_link.StewardLinkError("unreachable", "room newroom is not running")])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "failed")
        self.assertIn("was not sent: unreachable", rec["reason"])

    def test_an_unreadable_remote_head_waits_without_recording_an_intent(self):
        link = Link([(200, {"status": "failed", "reason": "credential not enrolled"}, "r")])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("credential not enrolled", rec["reason"])
        self.assertIsNone(rec["intent"])
        self.assertEqual(link.sent(), [])

    def test_a_link_error_on_the_read_waits_by_kind(self):
        link = Link([steward_link.StewardLinkError("not-enrolled", "room newroom is not enrolled")])
        create_id, flow = self.flow(link)
        flow.advance()
        rec = self.rec(create_id)
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("not-enrolled", rec["reason"])

    def test_an_answer_with_no_outcome_is_refused(self):
        link = Link([ABSENT], [(200, {"outcome": "mystery"}, "r")])
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertEqual(self.rec(create_id)["state"], "failed")
        self.assertIn("no outcome", self.rec(create_id)["reason"])


class Refusals(Base):
    def test_a_form_that_names_no_github_repository_skips_the_step_and_sends_nothing(self):
        link = Link([ABSENT])
        record = create_flow.new_record(self.store, {"project_dir": str(self.root)}, ("push",))
        flow = create_flow.Flow(self.store, {"push": push_step.PushStep(call=link, run=isolated)}, record["create_id"])
        flow.advance()
        rec = self.store.load(record["create_id"])["steps"][0]
        self.assertEqual((rec["state"], rec["reason"]), ("skipped", "the form named no GitHub repository"))
        self.assertEqual(link.calls, [])

    def test_an_established_remote_skips_the_push_sends_nothing_and_claims_no_match_while_any_other_remote_record_does_not(self):
        """G120-2: the remote step adopted a repo that already had history and this create made no commit, so there is nothing to push."""
        for rows, skipped in (({"remote": {"echo": {"action": "established"}}}, True), ({"remote": {"echo": {"action": "created"}}}, False),
                              ({"remote": {"echo": {"action": "adopted"}}}, False), ({}, False)):
            with self.subTest(rows=rows):
                link = Link([ABSENT])
                ctx = types.SimpleNamespace(form={"project_dir": str(self.root), "owner": "Acme", "repo": "Widgets"}, room_id="newroom", create_id="c0ffee01",
                                            prior=rows.get)
                got = push_step.PushStep(call=link, run=isolated).prepare(ctx)
                self.assertEqual(getattr(got, "state", None) == "skipped", skipped)
                if skipped:
                    self.assertIn("not claimed here", got.reason)
                    self.assertEqual(link.calls, [])

    def test_no_room_id_means_the_registry_step_is_not_done(self):
        create_id, flow = self.flow(Link([ABSENT]), room_id=None)
        flow.advance()
        self.assertIn("registry step done first", self.rec(create_id)["reason"])

    def test_a_repo_with_no_local_main_commit_fails_by_name(self):
        self.git("checkout", "-b", "other")
        self.git("branch", "-D", "main")
        link = Link([ABSENT])
        create_id, flow = self.flow(link)
        flow.advance()
        self.assertIn("no commit to push", self.rec(create_id)["reason"])
        self.assertEqual(link.sent(), [])

    def test_a_bad_destination_is_refused(self):
        record = create_flow.new_record(self.store, {"project_dir": str(self.root), "owner": "a/b", "repo": "w"}, ("push",))
        record["room_id"] = "newroom"
        self.store.save(record)
        flow = create_flow.Flow(self.store, {"push": push_step.PushStep(call=Link([ABSENT]), run=isolated)}, record["create_id"])
        flow.advance()
        self.assertIn("must name a GitHub repository", self.store.load(record["create_id"])["steps"][0]["reason"])

    def test_the_step_sends_only_the_four_push_keys(self):
        link = Link([ABSENT, ABSENT], [SUBMITTED])
        _, flow = self.flow(link)
        flow.advance()
        (_, _, body, _), = link.sent()
        self.assertEqual(set(body), {"owner", "repo", "commit_oid", "expect"})
        self.assertTrue(re.fullmatch(r"[0-9a-f]{40}", body["commit_oid"]))


if __name__ == "__main__":
    unittest.main()
