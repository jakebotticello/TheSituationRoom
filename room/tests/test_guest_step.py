"""P46-8: room/guest_step.py, the Create Room flow's guest step, run by the real create_flow runner over a temp record store with the
Steward link replaced by a fake room (the real add/read routes are pinned in test_steward_guest).

    python -m unittest room.tests.test_guest_step
"""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import create_flow, guest_step, steward_link

PROMPT = 'Run /boot tsar, then join TSaR as guest `cowork` in room `newroom`: call the tsar `join` tool with room "newroom" and guest "cowork".'
THREAD = "01a106c9-00ec-7511-a354-eb94cabc9083"


class FakeRoom:
    """The target room's side of the link: add (once per name), invite and the guests read."""

    def __init__(self):
        self.rows, self.calls = {}, []
        self.pending = self.error = self.read_error = self.refusal = self.refuse_next = None
        self.recorded = {}                    # receipt -> the refusal the room recorded on it: it replays on that receipt forever
        self.complete = True

    def __call__(self, room_id, endpoint, body=None, receipt_id=None, **kw):
        self.calls.append((endpoint, body, receipt_id))
        if endpoint == "read":
            if self.read_error:
                raise self.read_error
            return 200, {"data": {"guests": [dict(r) for r in self.rows.values()], "complete": self.complete}}, receipt_id
        if body["op"] == "invite":
            return 200, {"outcome": "invited", "name": body["name"], "prompt": PROMPT}, receipt_id
        if self.error:
            raise self.error
        if self.pending:
            return 409, {"error": "refused", "detail": "pending: receipt abcdef12 has an intent and no outcome; nothing is re-run"}, receipt_id
        if receipt_id in self.recorded:
            return 409, {"error": "refused", "detail": f"refused (receipt {receipt_id[:8]}, recorded): {self.recorded[receipt_id]}"}, receipt_id
        if self.refuse_next:
            self.recorded[receipt_id], self.refuse_next = self.refuse_next, None
            return 409, {"error": "refused", "detail": self.recorded[receipt_id]}, receipt_id
        if self.refusal:
            return 409, {"error": "refused", "detail": self.refusal}, receipt_id
        if body["name"] in self.rows:
            return 409, {"error": "refused", "detail": "guest not added: cowork is already a guest (a revoked name is never reused)"}, receipt_id
        self.rows[body["name"]] = {"name": body["name"], "revoked": False, "wake": "self_armed", "joined": False,
                                   "added_by": "steward:" + receipt_id}
        return 200, {"outcome": "added", "name": body["name"], "receipt": receipt_id}, receipt_id

    def add(self, name="cowork", **row):
        self.rows[name] = {"name": name, "revoked": False, "wake": "self_armed", "joined": False, "added_by": "jake", **row}

    def adds(self):
        return [c for c in self.calls if c[0] == "guest" and c[1]["op"] == "add"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = create_flow.Store(pathlib.Path(tmp.name))
        self.room = FakeRoom()
        patch = mock.patch.object(steward_link, "call", self.room)
        patch.start()
        self.addCleanup(patch.stop)

    def flow(self, **form):
        record = create_flow.new_record(self.store, form, ["guest"])
        record["room_id"] = "newroom"
        self.store.save(record)
        return create_flow.Flow(self.store, {"guest": guest_step.GuestStep()}, record["create_id"])

    def step(self, flow, **kw):
        return flow.advance(**kw)["steps"][0]


class Run(Base):
    def test_no_guest_in_the_form_is_skipped_and_calls_nothing(self):
        step = self.step(self.flow())
        self.assertEqual((step["state"], self.room.calls), ("skipped", []))

    def test_a_bad_name_or_thread_fails_by_name_before_any_call(self):
        for form, word in (({"guest": "Cow"}, "guest is"), ({"guest": 7}, "guest is"), ({"guest": "cowork", "guest_thread": "x"}, "guest_thread")):
            with self.subTest(form=form):
                step = self.step(self.flow(**form))
                self.assertEqual(step["state"], "failed")
                self.assertIn(word, step["reason"])
        self.assertEqual(self.room.calls, [])

    def test_the_add_goes_once_with_the_derived_receipt_and_the_step_waits_with_the_prompt_in_the_echo_and_no_prompt_id(self):
        flow = self.flow(guest="cowork")
        step = self.step(flow)
        receipt = guest_step.receipt_of(flow.create_id)
        self.assertEqual(self.room.adds(), [("guest", {"op": "add", "name": "cowork"}, receipt)])
        self.assertEqual((step["state"], step["prompt"]), ("waiting", None), "no prompt id: the watch keeps polling")
        self.assertEqual(step["echo"], {"guest": "cowork", "joined": False, "join_prompt": PROMPT})
        self.assertRegex(receipt, r"^[0-9a-f]{32}$")
        self.step(flow)
        self.assertEqual(len(self.room.adds()), 1, "a poll never adds again")

    def test_a_form_thread_is_appended_to_the_prompt(self):
        step = self.step(self.flow(guest="cowork", guest_thread=THREAD))
        self.assertEqual(step["echo"]["join_prompt"], PROMPT + f' Pass thread "{THREAD}" to join.')

    def test_done_only_when_the_guest_joined_and_the_room_armed_its_wake(self):
        flow = self.flow(guest="cowork")
        self.step(flow)
        self.room.rows["cowork"].update(joined=True, wake="codex_queue")
        step = self.step(flow)
        self.assertEqual((step["state"], step["echo"]), ("done", {"guest": "cowork", "joined": True, "wake": "codex_queue"}))

    def test_a_joined_guest_whose_wake_is_not_armed_waits_with_the_rooms_reason_and_is_never_done(self):
        flow = self.flow(guest="cowork")
        self.step(flow)
        for wake in ("self_armed", "none"):
            self.room.rows["cowork"].update(joined=True, wake=wake, unarmed_why="no thread was given")
            step = self.step(flow)
            self.assertEqual(step["state"], "waiting", wake)
            self.assertIn("no thread was given", step["reason"])
        self.room.rows["cowork"].update(wake="claude_remote")
        self.assertEqual(self.step(flow)["state"], "done")

    def test_a_row_that_never_joined_is_never_green_even_with_an_armed_looking_wake(self):
        flow = self.flow(guest="cowork")
        self.step(flow)
        self.room.rows["cowork"].update(joined=False, wake="codex_queue")
        self.assertEqual(self.step(flow)["state"], "waiting")

    def test_a_revoked_guest_fails(self):
        flow = self.flow(guest="cowork")
        self.step(flow)
        self.room.rows["cowork"]["revoked"] = True
        self.assertEqual(self.step(flow)["state"], "failed")


class Reconcile(Base):
    def test_a_preexisting_guest_is_refused_by_the_room_and_is_never_this_steps_success(self):
        self.room.add("cowork", joined=True, wake="codex_queue")
        step = self.step(self.flow(guest="cowork"))
        self.assertEqual(step["state"], "failed")
        self.assertIn("did not add guest cowork", step["reason"])

    def test_a_foreign_row_found_on_a_crash_readback_fails_and_only_an_explicit_adopt_takes_it(self):
        flow = self.flow(guest="cowork")
        record = flow.record()
        record["steps"][0].update(state="running", intent={"room_id": "newroom", "name": "cowork", "thread": None,
                                                           "receipt": guest_step.receipt_of(flow.create_id)})
        self.store.save(record)
        self.room.add("cowork", joined=True, wake="codex_queue")
        step = self.step(flow)
        self.assertEqual(step["state"], "failed")
        self.assertEqual(self.room.adds(), [], "the intent was read back first; nothing was added over it")
        self.assertEqual(self.step(flow, resume=True, adopt=True)["state"], "kept")

    def test_a_crash_after_the_add_adopts_this_creates_own_row_without_adding_again(self):
        flow = self.flow(guest="cowork")
        receipt = guest_step.receipt_of(flow.create_id)
        record = flow.record()
        record["steps"][0].update(state="running", intent={"room_id": "newroom", "name": "cowork", "thread": None, "receipt": receipt})
        self.store.save(record)
        self.room.add("cowork", joined=True, wake="codex_queue", added_by="steward:" + receipt)
        step = self.step(flow)
        self.assertEqual((step["state"], step["reason"]), ("kept", "adopted after an interrupted run"))
        self.assertEqual(self.room.adds(), [])

    def test_a_pending_add_with_no_guest_fails_by_name_and_never_adds_again(self):
        self.room.pending = True
        flow = self.flow(guest="cowork")
        step = self.step(flow)
        self.assertEqual(step["state"], "failed")
        self.assertIn("pending with no outcome", step["reason"])
        self.assertEqual(len(self.room.adds()), 1)

    def test_a_refused_guest_name_containing_pending_keeps_its_real_reason_and_is_not_read_as_a_pending_add(self):
        self.room.refusal = "guest not added: pending1 is a seat"
        step = self.step(self.flow(guest="pending1"))
        self.assertEqual(step["state"], "failed")
        self.assertIn("did not add guest pending1: guest not added: pending1 is a seat", step["reason"])
        self.assertNotIn("pending with no outcome", step["reason"])

    def test_a_recorded_refusal_is_retried_by_a_resume_under_a_salted_receipt_and_a_live_guest_is_never_added_again(self):
        self.room.refuse_next = "guest not added: the token file or registry could not be written"
        flow = self.flow(guest="cowork")
        base, salted = guest_step.receipt_of(flow.create_id), guest_step.receipt_of(flow.create_id, 1)
        self.assertEqual(self.step(flow)["state"], "failed")
        self.assertEqual(self.step(flow)["state"], "failed", "a watch tick never retries a failed step")
        self.assertEqual([c[2] for c in self.room.adds()], [base])
        self.assertNotEqual(salted, base)
        self.assertEqual(self.step(flow, resume=True)["state"], "waiting")
        self.assertEqual([c[2] for c in self.room.adds()], [base, salted])
        self.assertEqual(self.room.rows["cowork"]["added_by"], "steward:" + salted)
        self.assertEqual(self.step(flow, resume=True)["state"], "waiting")
        self.assertEqual(len(self.room.adds()), 2, "a live, not yet joined guest is not a refusal: Resume adds nothing")
        self.room.rows["cowork"].update(joined=True, wake="codex_queue")
        self.assertEqual(self.step(flow)["state"], "done", "the verdict reads the salted receipt as this create's own")

    def test_a_salted_add_that_is_pending_keeps_its_receipt_and_a_new_resume_never_issues_a_second_salt(self):
        self.room.refuse_next = "guest not added: the token file or registry could not be written"
        flow = self.flow(guest="cowork")
        base, salted = guest_step.receipt_of(flow.create_id), guest_step.receipt_of(flow.create_id, 1)
        self.step(flow)
        self.room.pending = True
        step = self.step(flow, resume=True)
        self.assertEqual(step["state"], "failed")
        self.assertIn("pending with no outcome", step["reason"])
        self.assertEqual(self.step(flow, resume=True)["state"], "failed")
        self.assertEqual([c[2] for c in self.room.adds()], [base, salted, salted], "the pending receipt is reused, never a salt 2")
        self.room.pending = None
        self.assertEqual(self.step(flow, resume=True)["state"], "waiting")
        self.assertEqual([c[2] for c in self.room.adds()], [base, salted, salted, salted])
        self.assertEqual(self.room.rows["cowork"]["added_by"], "steward:" + salted)

    def test_a_salted_retry_the_room_refuses_again_is_salted_again_on_the_next_resume(self):
        self.room.refuse_next = "guest not added: x"
        flow = self.flow(guest="cowork")
        self.step(flow)
        self.room.refuse_next = "guest not added: y"
        self.assertEqual(self.step(flow, resume=True)["state"], "failed")
        self.assertEqual(self.step(flow, resume=True)["state"], "waiting")
        self.assertEqual([c[2] for c in self.room.adds()], [guest_step.receipt_of(flow.create_id, n) for n in (0, 1, 2)])

    def test_a_resume_after_a_recorded_refusal_does_not_salt_while_the_guest_list_is_unreadable(self):
        self.room.refuse_next = "guest not added: x"
        flow = self.flow(guest="cowork")
        self.assertEqual(self.step(flow)["state"], "failed")
        self.room.read_error = steward_link.StewardLinkError("timeout", "no answer")
        step = self.step(flow, resume=True)
        self.assertEqual((step["state"], len(self.room.adds())), ("failed", 1))
        self.assertIn("could not be read", step["reason"])
        self.room.read_error = None
        self.assertEqual(self.step(flow, resume=True)["state"], "waiting")
        self.assertEqual(len(self.room.adds()), 2)

    def test_a_preexisting_guest_is_never_met_by_a_second_add_on_resume_and_only_adopt_takes_it(self):
        self.room.add("cowork", joined=True, wake="codex_queue")
        flow = self.flow(guest="cowork")
        self.assertEqual(self.step(flow)["state"], "failed")
        self.assertEqual(self.step(flow, resume=True)["state"], "failed")
        self.assertEqual(len(self.room.adds()), 1, "a foreign row is read back and refused, never added over")
        self.assertEqual(self.step(flow, resume=True, adopt=True)["state"], "kept")

    def test_a_failed_call_keeps_the_base_receipt_even_on_a_resume(self):
        self.room.error = steward_link.StewardLinkError("unreachable", "room newroom is not running")
        flow = self.flow(guest="cowork")
        self.step(flow)
        self.room.error = None
        self.step(flow, resume=True)
        self.assertEqual({c[2] for c in self.room.adds()}, {guest_step.receipt_of(flow.create_id)})

    def test_a_pending_add_whose_guest_exists_is_read_back_as_this_creates_own(self):
        self.room.pending = True
        flow = self.flow(guest="cowork")
        self.room.add("cowork", joined=True, wake="codex_queue", added_by="steward:" + guest_step.receipt_of(flow.create_id))
        self.assertEqual(self.step(flow)["state"], "done")

    def test_a_link_that_did_not_go_waits_and_adds_again_with_the_same_receipt_next_pass(self):
        self.room.error = steward_link.StewardLinkError("unreachable", "room newroom is not running")
        flow = self.flow(guest="cowork")
        step = self.step(flow)
        self.assertEqual((step["state"], step["prompt"]), ("waiting", None))
        self.assertIn("unreachable", step["reason"])
        self.room.error = None
        self.step(flow)
        receipts = {c[2] for c in self.room.adds()}
        self.assertEqual((len(self.room.adds()), receipts), (2, {guest_step.receipt_of(flow.create_id)}))

    def test_a_crash_with_an_unreadable_guest_list_adds_nothing_and_fails_by_name_until_a_resume_reads_again(self):
        flow = self.flow(guest="cowork")
        record = flow.record()
        record["steps"][0].update(state="running", intent={"room_id": "newroom", "name": "cowork", "thread": None,
                                                           "receipt": guest_step.receipt_of(flow.create_id)})
        self.store.save(record)
        self.room.read_error = steward_link.StewardLinkError("timeout", "no answer")
        step = self.step(flow)
        self.assertEqual(step["state"], "failed")
        self.assertIn("could not be read", step["reason"])
        self.assertEqual(self.room.adds(), [], "an unread list is never taken for no guest: no add")
        self.room.read_error = None
        self.assertEqual(self.step(flow, resume=True)["state"], "waiting")
        self.assertEqual(len(self.room.adds()), 1)

    def test_a_cut_or_failed_guest_list_is_unknown_never_done_or_no_guest(self):
        flow = self.flow(guest="cowork")
        self.step(flow)
        self.room.rows["cowork"].update(joined=True, wake="codex_queue")
        self.room.complete = False
        step = self.step(flow)
        self.assertEqual(step["state"], "waiting")
        self.assertIn("not served whole", step["reason"])
        self.room.complete, self.room.read_error = True, steward_link.StewardLinkError("timeout", "no answer")
        self.assertEqual(self.step(flow)["state"], "waiting")
        self.room.read_error = None
        self.assertEqual(self.step(flow)["state"], "done")


if __name__ == "__main__":
    unittest.main()
