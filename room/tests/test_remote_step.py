"""P46-5 (b): room/remote_step.py, the Create Room flow's remote step, driven by the create_flow runner with a scripted gh and a scripted
Steward link. No gh is run, no network, no broker and no room is touched.

    python -m unittest room.tests.test_remote_step
"""
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import create_flow, gh_remote, remote_step, resolve, steward, steward_link

EMPTY = {"name": "acme/widgets", "empty": True, "private": True}
READY = (200, {"status": "absent", "destination": "acme/widgets", "ref": "refs/heads/main"}, "r")


def repo(description="", **over):
    return {**EMPTY, "description": description, **over}


class FakeGh:
    """Each script is a list; the last item repeats. An exception in a script is raised."""

    def __init__(self, logins=("acme",), kind="User", views=(None,), create=None):
        self.scripts = {"login": list(logins), "view": list(views)}
        self.kind, self.create_error, self.calls = kind, create, []

    def _next(self, key):
        script = self.scripts[key]
        item = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(item, BaseException):
            raise item
        return item

    def login(self):
        self.calls.append("login")
        return self._next("login")

    def owner_type(self, owner):
        self.calls.append("owner_type")
        return self.kind

    def view(self, owner, repo):
        self.calls.append("view")
        return self._next("view")

    def create(self, owner, repo, create_id):
        self.calls.append(("create", owner, repo, create_id))
        if self.create_error:
            raise self.create_error

    def created(self):
        return [call for call in self.calls if isinstance(call, tuple)]


class Link:
    def __init__(self, *answers, accounts=()):
        self.answers, self.accounts, self.calls = list(answers), list(accounts), []

    def __call__(self, room_id, endpoint, body=None, receipt_id=None):
        self.calls.append((room_id, endpoint, body))
        script = self.accounts if endpoint == "accounts" else self.answers
        item = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(item, BaseException):
            raise item
        return item


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = create_flow.Store(pathlib.Path(tmp.name) / "creates")

    def flow(self, gh, link=None, confirm="acme", owner="Acme", room_id="newroom", account=None):
        form = {"owner": owner, "repo": "Widgets", **({"account": account} if account else {})}
        if confirm is not None:
            form["gh_confirm"] = {"login": confirm}
        record = create_flow.new_record(self.store, form, ("remote",))
        record["room_id"] = room_id
        self.store.save(record)
        self.create_id = record["create_id"]
        self.link = link or Link(READY)
        step = remote_step.RemoteStep(gh=gh, call=self.link)
        return create_flow.Flow(self.store, {"remote": step}, self.create_id)

    def rec(self):
        return self.store.load(self.create_id)["steps"][0]

    def stamp(self):
        return gh_remote.stamp(self.create_id)


class Client(unittest.TestCase):
    def test_the_lazy_client_gets_a_neutral_folder_and_the_products_own_gh_login_folder(self):
        with mock.patch("room.remote_step.create_flow.creates_dir", return_value=pathlib.Path("C:/machine/creates")), \
                mock.patch("room.gh_remote.machine_config.load", return_value={}), mock.patch("room.remote_step.gh_remote.Gh") as built:
            client = remote_step.RemoteStep().gh
        self.assertIs(client, built.return_value)
        self.assertEqual(built.call_args.kwargs, {"cwd": str(pathlib.Path("C:/machine")), "config_dir": str(resolve.gh_config_dir()), "account": None})


class Create(Base):
    def test_a_new_repo_is_created_once_after_g2_is_read_again_then_checked_and_gh_readback_alone_passes_it(self):
        gh = FakeGh(views=(None, None))
        flow = self.flow(gh)
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance()
        rec = self.rec()
        self.assertEqual((rec["state"], rec["reason"]), ("done", None))
        self.assertEqual(gh.created(), [("create", "acme", "widgets", self.create_id)])
        self.assertEqual(gh.calls, ["login", "view", "login", ("create", "acme", "widgets", self.create_id), "view"])      # G2 again just before G4
        self.assertEqual(rec["echo"], {"gh": "found", "account": "acme", "credential": "stored", "repo": "acme/widgets", "action": "created",
                                       "visibility": "private", "empty": True, "org": False})
        self.assertEqual(self.link.calls, [])              # a form with no account (tsarwalk3's) reads no account list, and no broker route is ever asked

    def test_an_organization_owner_proceeds_only_on_the_exact_login_confirmation(self):
        gh = FakeGh(logins=("octo",), kind="Organization", views=(None,))
        flow = self.flow(gh, confirm="octo", owner="Acme")
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance()
        rec = self.rec()
        self.assertEqual((rec["state"], rec["echo"]["org"], rec["echo"]["account"]), ("done", True, "octo"))
        gh = FakeGh(logins=("octo",), kind="Organization")
        self.flow(gh, confirm="someone-else", owner="Acme").advance()
        self.assertEqual(self.rec()["state"], "failed")
        self.assertEqual(gh.created(), [])


LISTED = (200, {"accounts": [{"label": "acct1", "owner": "acme"}]}, "r")
OTHER_OWNER = (200, {"accounts": [{"label": "acct1", "owner": "other"}]}, "r")


class Account(Base):
    """orch 990315/990621: the dropdown's chosen account is rechecked against the broker's enrollment before gh is asked anything."""

    def test_the_chosen_account_is_read_at_prepare_and_again_before_the_create_and_the_create_goes_ahead(self):
        gh = FakeGh(views=(None, None))
        flow = self.flow(gh, Link(READY, accounts=[LISTED]), account="acct1")
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance()
        self.assertEqual(self.rec()["state"], "done")
        self.assertEqual(len(gh.created()), 1)
        reads = [call for call in self.link.calls if call[1] == "accounts"]
        self.assertEqual(len(reads), 2)
        self.assertEqual({call[0] for call in reads}, {steward.ROOM_ID})

    def test_a_changed_or_unreadable_account_list_refuses_by_name_before_gh_is_asked_anything(self):
        for answer, name in ((OTHER_OWNER, "account_changed"), ((200, {"accounts": []}, "r"), "account_changed"),
                             (steward_link.StewardLinkError("not-enrolled", "x"), "account_unreadable"), ((409, {"error": "x"}, "r"), "account_unreadable")):
            with self.subTest(answer=answer):
                gh = FakeGh()
                self.flow(gh, Link(READY, accounts=[answer]), account="acct1").advance()
                self.assertEqual(self.rec()["state"], "failed")
                self.assertIn(name, self.rec()["reason"])
                self.assertEqual(gh.calls, [])

    def test_an_enrollment_that_changes_before_the_create_stops_it(self):
        gh = FakeGh(views=(None,))
        self.flow(gh, Link(READY, accounts=[LISTED, OTHER_OWNER]), account="acct1").advance()
        self.assertEqual(self.rec()["state"], "failed")
        self.assertIn("account_changed", self.rec()["reason"])
        self.assertEqual(gh.created(), [])


class Authorization(Base):
    def test_no_confirmation_on_the_form_fails_by_name_and_creates_nothing(self):
        gh = FakeGh()
        self.flow(gh, confirm=None).advance()
        self.assertIn("confirm_missing", self.rec()["reason"])
        self.assertIn("acme", self.rec()["reason"])
        self.assertEqual(gh.created(), [])

    def test_a_confirmation_for_another_account_fails_and_creates_nothing(self):
        gh = FakeGh(logins=("acme",))
        self.flow(gh, confirm="other").advance()
        self.assertIn("confirm_missing", self.rec()["reason"])
        self.assertIn("'other'", self.rec()["reason"])
        self.assertEqual(gh.created(), [])

    def test_a_personal_owner_that_is_not_the_login_fails_by_name_and_no_account_is_switched(self):
        gh = FakeGh(logins=("acme",), kind="User")
        self.flow(gh, owner="someoneelse").advance()
        self.assertIn("owner_not_login", self.rec()["reason"])
        self.assertIn("someoneelse", self.rec()["reason"])
        self.assertEqual(gh.created(), [])

    def test_a_login_that_changes_before_the_create_stops_it(self):
        gh = FakeGh(logins=("acme", "intruder"), views=(None,))
        self.flow(gh).advance()
        rec = self.rec()
        self.assertEqual(rec["state"], "failed")
        self.assertIn("changed from acme to intruder", rec["reason"])
        self.assertEqual(gh.created(), [])


class Existing(Base):
    def test_a_repo_already_made_by_this_create_is_kept_without_a_second_create(self):
        gh = FakeGh(views=(None,))
        flow = self.flow(gh)
        gh.scripts["view"] = [repo(self.stamp())]
        flow.advance()
        rec = self.rec()
        self.assertEqual((rec["state"], rec["reason"]), ("kept", "already created by this create"))
        self.assertEqual(gh.created(), [])

    def test_an_unstamped_empty_repo_fails_by_name_and_an_explicit_adopt_uses_it_as_it_is(self):
        gh = FakeGh(views=(repo("my own description"),))
        flow = self.flow(gh)
        flow.advance()
        self.assertIn("repo_exists_unstamped", self.rec()["reason"])
        self.assertIn("adopt", self.rec()["reason"])
        flow.advance(resume=True, adopt=True)
        rec = self.rec()
        self.assertEqual((rec["state"], rec["echo"]["action"]), ("kept", "adopted"))
        self.assertEqual(gh.created(), [])

    def test_a_repo_with_history_is_never_adopted(self):
        gh = FakeGh(views=(repo("x", empty=False),))
        flow = self.flow(gh)
        flow.advance()
        flow.advance(resume=True, adopt=True)
        self.assertIn("repo_exists_with_history", self.rec()["reason"])
        self.assertEqual(gh.created(), [])

    def test_a_public_repo_is_never_adopted(self):
        gh = FakeGh(views=(repo("x", private=False),))
        flow = self.flow(gh)
        flow.advance(adopt=True)
        self.assertIn("repo_not_private", self.rec()["reason"])


class Established(Base):
    """G120-2: a private, non-empty repo is adopted (nothing created) only when the git step shows this folder's origin AND its history were both
    already there. prepare is read directly, with the git step's record as ctx.prior gives it."""

    EXISTING = {"origin": {"action": "kept", "url": "git@github-acme:acme/widgets.git"}, "root_commit": {"action": "kept-existing", "ours": False}}

    def prepare(self, gh, git_echo=EXISTING, git_state="kept", **repo_over):
        rows = {"git": {"state": git_state, "echo": git_echo}} if git_echo is not None else {}
        ctx = types.SimpleNamespace(form={"owner": "Acme", "repo": "Widgets", "gh_confirm": {"login": "acme"}}, room_id="newroom", create_id="c0ffee01",
                                    adopt=False, prior=rows.get)
        return remote_step.RemoteStep(gh=gh, call=Link(READY)).prepare(ctx)

    def test_an_established_private_repo_is_kept_by_prepare_alone_nothing_created_and_empty_false(self):
        gh = FakeGh(views=(repo("my own description", empty=False),))
        got = self.prepare(gh)
        self.assertEqual((got.state, got.echo["action"], got.echo["empty"]), ("kept", "established", False))
        self.assertEqual(gh.created(), [])

    def test_each_condition_is_needed_a_fresh_scaffolds_own_origin_or_root_commit_no_git_record_a_public_repo(self):
        for name, echo, over in (("origin set by this create", {**self.EXISTING, "origin": {"action": "set", "url": "x"}}, {}),
                                 ("root commit made by this create", {**self.EXISTING, "root_commit": {"action": "made", "ours": True}}, {}),
                                 ("this create's stamped root, kept", {**self.EXISTING, "root_commit": {"action": "kept", "ours": True}}, {}),
                                 ("no git record", None, {}), ("public", self.EXISTING, {"private": False})):
            with self.subTest(name):
                got = self.prepare(FakeGh(views=(repo("x", empty=False, **over),)), git_echo=echo)
                self.assertEqual(got.state, "failed")
                self.assertIn("repo_exists_with_history", got.reason)           # today's refusal, unchanged

    def test_an_empty_or_missing_repo_keeps_todays_rules_even_with_an_existing_origin(self):
        self.assertEqual(self.prepare(FakeGh(views=(repo("someone else's"),))).state, "failed")           # empty, unstamped: still wants an adopt Resume
        gh = FakeGh(views=(None,))
        self.assertEqual(self.prepare(gh)["action"], "create")                                            # missing: the intent to create, as ever
        self.assertEqual(gh.created(), [])


class Errors(Base):
    def test_gh_missing_and_not_logged_in_fail_by_name(self):
        for name in ("gh_missing", "gh_not_logged_in"):
            gh = FakeGh(logins=(gh_remote.GhError(name, "detail"),))
            self.flow(gh).advance()
            self.assertEqual(self.rec()["state"], "failed")
            self.assertTrue(self.rec()["reason"].startswith(name))

    def test_a_gh_timeout_on_a_read_waits_instead_of_failing(self):
        gh = FakeGh(logins=(gh_remote.GhError("gh_timeout", "no answer"),))
        self.flow(gh).advance()
        self.assertEqual(self.rec()["state"], "waiting")

    def test_a_create_failure_is_named_and_the_resume_reads_back_before_it_tries_again(self):
        gh = FakeGh(views=(None,), create=gh_remote.GhError("name_taken", "name already exists"))
        flow = self.flow(gh)
        flow.advance()
        rec = self.rec()
        self.assertEqual(rec["state"], "failed")
        self.assertTrue(rec["reason"].startswith("name_taken"))
        self.assertIsNotNone(rec["intent"])
        before = len(gh.calls)
        gh.create_error = None
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance(resume=True)
        later = gh.calls[before:]
        self.assertEqual(later[0], "view")                      # read back first
        self.assertEqual(self.rec()["state"], "done")

    def test_a_create_that_timed_out_is_judged_by_the_readback_and_is_not_retried_blindly(self):
        gh = FakeGh(views=(None,), create=gh_remote.GhError("gh_timeout", "no answer"))
        flow = self.flow(gh)
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance()
        self.assertEqual(self.rec()["state"], "done")
        self.assertEqual(len(gh.created()), 1)

    def test_a_timed_out_create_that_never_landed_fails_with_a_resume_that_reads_back_then_creates_again(self):      # Fable F2, qc_a 997880
        gh = FakeGh(views=(None,), create=gh_remote.GhError("gh_timeout", "no answer"))
        flow = self.flow(gh)
        flow.advance()
        rec = self.rec()
        self.assertEqual(rec["state"], "failed")
        self.assertIn("Resume to try again", rec["reason"])
        self.assertIsNone(rec["applied"])                        # again=True: the intent stays, the next run reads back first
        self.assertEqual(len(gh.created()), 1)
        flow.advance()                                           # the watch never retries a failed step
        self.assertEqual(len(gh.created()), 1)
        gh.create_error = None
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance(resume=True)
        self.assertEqual((self.rec()["state"], len(gh.created())), ("done", 2))

    def test_an_unreadable_repo_on_the_resume_creates_nothing_and_fails_by_name(self):                         # Fable F3, qc_a 997886
        gh = FakeGh(views=(None,), create=gh_remote.GhError("name_taken", "name already exists"))
        flow = self.flow(gh)
        flow.advance()
        self.assertEqual(len(gh.created()), 1)
        gh.create_error = None
        gh.scripts["view"] = [gh_remote.GhError("gh_timeout", "no answer")]
        flow.advance(resume=True)
        rec = self.rec()
        self.assertEqual(rec["state"], "failed")
        self.assertIn("could not be read back", rec["reason"])
        self.assertEqual(len(gh.created()), 1)                   # no blind G4

    def test_an_adopt_resume_finishes_a_create_intent_whose_repo_turned_out_to_be_an_unstamped_empty_private_one(self):      # Fable F1
        gh = FakeGh(views=(None,), create=gh_remote.GhError("name_taken", "name already exists"))
        flow = self.flow(gh)
        flow.advance()
        gh.create_error = None
        gh.scripts["view"] = [repo("somebody else's")]
        flow.advance(resume=True)                                # no adopt: it fails by name and is never adopted
        self.assertIn("adopt", self.rec()["reason"])
        self.assertEqual(self.rec()["state"], "failed")
        flow.advance(resume=True, adopt=True)
        rec = self.rec()
        self.assertEqual((rec["state"], rec["echo"]["action"]), ("kept", "adopted"))
        self.assertEqual(len(gh.created()), 1)

    def test_an_adopt_resume_still_refuses_a_repo_with_history_or_a_public_one(self):
        for over, name in (({"empty": False}, "repo_exists_with_history"), ({"private": False}, "repo_not_private")):
            gh = FakeGh(views=(None,), create=gh_remote.GhError("name_taken", "name already exists"))
            flow = self.flow(gh)
            flow.advance()
            gh.create_error = None
            gh.scripts["view"] = [repo("somebody else's", **over)]
            flow.advance(resume=True, adopt=True)
            self.assertIn(name, self.rec()["reason"])

    def test_a_repo_not_yet_visible_after_the_create_waits(self):
        gh = FakeGh(views=(None,))
        self.flow(gh).advance()
        rec = self.rec()
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("not visible yet", rec["reason"])

    def test_a_readback_error_waits_by_name(self):
        gh = FakeGh(views=(None, gh_remote.GhError("gh_read_failed", "gh exited 1")))
        self.flow(gh).advance()
        rec = self.rec()
        self.assertEqual(rec["state"], "waiting")
        self.assertIn("gh_read_failed", rec["reason"])

    def test_a_public_or_non_empty_repo_after_the_create_fails(self):
        for over, name in (({"private": False}, "repo_not_private"), ({"empty": False}, "repo_exists_with_history")):
            gh = FakeGh(views=(None,))
            flow = self.flow(gh)
            gh.scripts["view"] = [None, repo(self.stamp(), **over)]
            flow.advance()
            self.assertIn(name, self.rec()["reason"])

    def test_an_unstamped_repo_that_appears_after_the_create_fails_by_name(self):
        gh = FakeGh(views=(None,))
        flow = self.flow(gh)
        gh.scripts["view"] = [None, repo("somebody else's")]
        flow.advance()
        self.assertIn("repo_exists_unstamped", self.rec()["reason"])


class Crash(Base):
    def test_a_crash_after_the_create_is_adopted_by_its_own_stamp(self):
        gh = FakeGh(views=(None,))
        flow = self.flow(gh)
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance()
        intent = self.rec()["intent"]
        record = self.store.load(self.create_id)
        record["steps"][0].update(state="running", applied=None, intent=intent)
        self.store.save(record)
        gh.scripts["view"] = [repo(self.stamp())]
        flow.advance()
        rec = self.rec()
        self.assertEqual((rec["state"], rec["reason"]), ("kept", "adopted after an interrupted run"))
        self.assertEqual(len(gh.created()), 1)


class NoBrokerGate(Base):
    """P46-19 (orch 1020115): the broker binds a room only at the owner's first push tap, so a new room is unbound while this step runs and the broker's
    head read refuses it. This step passes on gh's readback alone, and every outcome a broker answer used to decide is now gh's."""

    UNBOUND = (409, {"error": "refused", "detail": "room is not bound to a repo yet; no push has been approved"}, "r")
    NO_KEY = (409, {"error": "refused", "detail": "owner has no enrolled credential"}, "r")

    def test_a_new_repo_is_done_whatever_the_broker_would_answer_and_the_room_route_is_never_called(self):
        for answer in (self.UNBOUND, self.NO_KEY, steward_link.StewardLinkError("unreachable", "room newroom is not running"), (503, {}, "r")):
            with self.subTest(answer=answer):
                gh = FakeGh(views=(None,))
                flow = self.flow(gh, Link(answer))
                gh.scripts["view"] = [None, repo(self.stamp())]
                flow.advance()
                rec = self.rec()
                self.assertEqual((rec["state"], rec["prompt"], len(gh.created())), ("done", None, 1))
                self.assertNotIn("broker", rec["echo"])
                self.assertEqual([call for call in self.link.calls if call[1] == "remote"], [])

    def test_a_repo_already_made_by_this_create_is_kept_without_a_broker_read_and_an_adopt_resume_likewise(self):
        gh = FakeGh(views=(None,))
        flow = self.flow(gh, Link(self.UNBOUND))
        gh.scripts["view"] = [repo(self.stamp())]
        flow.advance()
        self.assertEqual(self.rec()["state"], "kept")
        self.assertEqual(self.link.calls, [])
        gh = FakeGh(views=(repo("someone else's"),))
        flow = self.flow(gh, Link(self.NO_KEY))
        flow.advance()
        flow.advance(resume=True, adopt=True)
        self.assertEqual((self.rec()["state"], self.rec()["echo"]["action"]), ("kept", "adopted"))
        self.assertEqual(self.link.calls, [])

    def test_a_form_with_an_account_still_reads_only_the_account_list_and_never_the_remote_route(self):
        gh = FakeGh(views=(None,))
        flow = self.flow(gh, Link(self.UNBOUND, accounts=[LISTED]), account="acct1")
        gh.scripts["view"] = [None, repo(self.stamp())]
        flow.advance()
        self.assertEqual(self.rec()["state"], "done")
        self.assertEqual({call[1] for call in self.link.calls}, {"accounts"})


class Refusals(Base):
    def test_a_form_that_names_no_github_repository_skips_the_step_without_calling_gh(self):
        gh = FakeGh()
        record = create_flow.new_record(self.store, {"display_name": "X"}, ("remote",))
        self.create_id = record["create_id"]
        create_flow.Flow(self.store, {"remote": remote_step.RemoteStep(gh=gh, call=Link(READY))}, self.create_id).advance()
        rec = self.rec()
        self.assertEqual((rec["state"], rec["reason"]), ("skipped", "the form named no GitHub repository"))
        self.assertEqual(gh.calls, [])

    def test_a_form_with_only_one_of_owner_and_repo_is_not_skipped_and_fails_by_name(self):
        record = create_flow.new_record(self.store, {"owner": "acme"}, ("remote",))
        record["room_id"] = "newroom"
        self.store.save(record)
        self.create_id = record["create_id"]
        gh = FakeGh()
        create_flow.Flow(self.store, {"remote": remote_step.RemoteStep(gh=gh, call=Link(READY))}, self.create_id).advance()
        self.assertEqual(self.rec()["state"], "failed")
        self.assertIn("must name a GitHub repository", self.rec()["reason"])
        self.assertEqual(gh.calls, [])

    def test_no_room_id_means_the_registry_step_is_not_done(self):
        self.flow(FakeGh(), room_id=None).advance()
        self.assertIn("registry step done first", self.rec()["reason"])

    def test_a_bad_destination_is_refused_before_gh_is_called(self):
        gh = FakeGh()
        self.flow(gh, owner="a/b").advance()
        self.assertIn("must name a GitHub repository", self.rec()["reason"])
        self.assertEqual(gh.calls, [])


if __name__ == "__main__":
    unittest.main()
