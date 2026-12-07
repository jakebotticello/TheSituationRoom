"""P46-3 part 2: room/seats_step.py. The seats step starts the seeded roster and is green only when every seat's boot ack matches the
seat's generation and carries each expected foundation doc, read, with the sha256 expected at prepare; anything else waits and names the gap.
A refused start fails the step when the seat is not running, and a Resume asks again under a receipt salted for that seat only.

    python -m unittest room.tests.test_seats_step
"""
import hashlib
import pathlib
import tempfile
import types
import unittest
from unittest import mock

from room import seats_step, steward_link
from room.create_flow import Result

CID = "cr-20261115-0001"
SEATS = ["orch", "desk", "revw"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = pathlib.Path(tmp.name) / "dune"
        self.foundation = self.project / "canon" / "foundation"
        self.foundation.mkdir(parents=True)
        (self.foundation / "A_Canon.md").write_bytes(b"canon\r\n")
        (self.foundation / "A_Infra.md").write_bytes(b"infra\n")
        (self.foundation / "notes.txt").write_bytes(b"not a doc")
        self.step = seats_step.SeatsStep()
        self.docs = [{"name": "A_Canon.md", "sha256": sha(b"canon\r\n")}, {"name": "A_Infra.md", "sha256": sha(b"infra\n")}]

    def ctx(self, registry=None, seats=None, resume=False, **form):
        """`seats` is this step's own row as the flow keeps it ({attempt, echo}); `resume` is a person's Resume."""
        applied = {"room_id": "dune", "seats": SEATS, "roster_sha": "ab" * 32, "entry": {"canon_foundation": str(self.foundation)}}
        rows = {"registry": {"state": "done", "applied": applied if registry is None else registry}, "seats": seats}
        return types.SimpleNamespace(form={"project_dir": str(self.project), **form}, create_id=CID, resume=resume, prior=rows.get)

    def intent(self):
        return {"room_id": "dune", "seats": SEATS, "roster_sha": "ab" * 32, "foundation": self.docs}

    def manifest(self, docs=None, mode="read"):
        return {"docs": [{"name": d["name"], "mode": mode, "sha256": d["sha256"]} for d in (docs or self.docs)]}

    def observed(self, **over):
        seating = {s: {"chair": s, "state": "idle", "generation": 3, "booted": True} for s in SEATS}
        anchors = {s: {"chair": s, "generation": 3, **self.manifest()} for s in SEATS}
        return {"seating": seating, "anchors": anchors, **over}


class Prepare(Base):
    def test_the_intent_is_the_seeded_seats_and_the_foundation_docs_by_name_and_sha256(self):
        got = self.step.prepare(self.ctx())
        self.assertEqual((got["room_id"], got["seats"], got["roster_sha"]), ("dune", SEATS, "ab" * 32))
        self.assertEqual(got["foundation"], self.docs)                                   # a non-md file is not a foundation doc

    def test_no_roster_or_no_foundation_is_failed_by_name_not_green(self):
        for label, registry in (("no seats", {"room_id": "dune", "roster_sha": "x"}), ("empty seats", {"room_id": "dune", "seats": [], "roster_sha": "x"}),
                                ("no sha", {"room_id": "dune", "seats": SEATS}), ("no room", {"seats": SEATS, "roster_sha": "x"})):
            with self.subTest(case=label):
                got = self.step.prepare(self.ctx(registry=registry))
                self.assertEqual((got.state, "no roster seed" in got.reason), ("failed", True))
        for p in self.foundation.iterdir():
            p.unlink()
        got = self.step.prepare(self.ctx())
        self.assertEqual((got.state, "no .md file" in got.reason), ("failed", True))

    def test_a_room_registered_with_no_foundation_folder_is_failed_by_name_not_matched_against_a_folder_it_does_not_serve(self):
        registry = {"room_id": "dune", "seats": SEATS, "roster_sha": "ab" * 32, "entry": {"canon_foundation": None}}
        got = self.step.prepare(self.ctx(registry=registry))              # project_dir/canon/foundation holds .md files, and the room serves none
        self.assertEqual((got.state, "no foundation folder" in got.reason), ("failed", True))


class Apply(Base):
    def test_each_seat_is_started_once_by_a_receipt_stable_for_this_create_and_seat(self):
        sent = []

        def call(room, endpoint, body=None, receipt_id=None, **kw):
            sent.append((room, endpoint, body, receipt_id))
            return 200, {"outcome": "started", "seat": body["seat"]}, receipt_id
        with mock.patch.object(steward_link, "call", call):
            first = self.step.apply(self.ctx(), self.intent())
            self.step.apply(self.ctx(), self.intent())
        self.assertEqual(first["asked"], {s: "started" for s in SEATS})
        self.assertEqual([(r, e, b) for r, e, b, _ in sent[:3]], [("dune", "seat_op", {"seat": s, "op": "start"}) for s in SEATS])
        self.assertEqual([i[3] for i in sent[:3]], [i[3] for i in sent[3:]])                  # a repeat is the same receipt: the room's recorded answer
        self.assertEqual(len({i[3] for i in sent[:3]}), 3)
        for receipt in (i[3] for i in sent):
            self.assertRegex(receipt, r"^[0-9a-f]{32}$")

    def test_a_refusal_or_an_unsent_call_is_recorded_not_raised(self):
        def call(room, endpoint, body=None, receipt_id=None, **kw):
            if body["seat"] == "orch":
                return 409, {"error": "refused", "detail": "orch is not vacant"}, receipt_id
            if body["seat"] == "desk":
                raise steward_link.StewardLinkError("unreachable", "room dune is not running")
            return 200, {"outcome": "started"}, receipt_id
        with mock.patch.object(steward_link, "call", call):
            got = self.step.apply(self.ctx(), self.intent())["asked"]
        self.assertEqual(got, {"orch": "refused (orch is not vacant)", "desk": "unconfirmed (unreachable)", "revw": "started"})

    def test_a_long_refusal_reason_is_kept_whole_up_to_the_cap_then_cut_at_a_word_with_an_ellipsis(self):
        """walk-005: a reason was cut at 120 characters mid-word. Now it is whole to REASON_CHARS, and past it ends at a word with an ellipsis."""
        medium = " ".join(["the room refused the start because"] * 5)                # 174 characters: past the old 120 cap, inside the new one
        long = " ".join(["the room refused the start because"] * 12)                 # 419 characters: past the cap

        def call(room, endpoint, body=None, receipt_id=None, **kw):
            return 409, {"error": "refused", "detail": {"orch": medium, "desk": long}.get(body["seat"], "short")}, receipt_id
        with mock.patch.object(steward_link, "call", call):
            got = self.step.apply(self.ctx(), self.intent())["asked"]
        self.assertEqual(got["orch"], f"refused ({medium})")
        self.assertEqual(got["revw"], "refused (short)")
        cut = got["desk"][len("refused ("):-1]
        self.assertTrue(cut.endswith("…") and len(cut) <= seats_step.REASON_CHARS + 1, cut)
        self.assertTrue(long.startswith(cut[:-1]) and long[len(cut) - 1] == " ", cut)           # a whole word is the last thing kept

    def test_every_link_error_leaves_the_start_unconfirmed_and_asks_again_under_the_same_receipt_without_a_double_start(self):
        """revw 992475 F1: the room runs a receipt once, so a timeout that may have acted is retried safely. A fake room that dedupes by receipt."""
        room = {"acted": [], "seen": {}, "dropped": set()}

        def call(room_id, endpoint, body=None, receipt_id=None, **kw):
            if endpoint != "seat_op":
                raise AssertionError(endpoint)
            if body["seat"] == "desk" and "desk" not in room["dropped"]:     # the first desk call never reached the room: no start, no receipt recorded
                room["dropped"].add("desk")
                raise steward_link.StewardLinkError("unreachable", "room dune is not running")
            first = receipt_id not in room["seen"]
            if first:
                room["seen"][receipt_id] = body["seat"]
                room["acted"].append(body["seat"])                       # the start happened on the room's side, once per receipt
            if first and body["seat"] == "orch":
                raise steward_link.StewardLinkError("timeout", "no answer: it may have acted")
            return 200, {"outcome": "started", "seat": body["seat"], "repeat": not first}, receipt_id
        with mock.patch.object(steward_link, "call", call):
            first = self.step.apply(self.ctx(), self.intent())
            waiting = self.step.verdict(self.ctx(), self.intent(), first, self.observed(seating={}, anchors={}))
            self.assertEqual((first["asked"]["orch"], first["asked"]["desk"], first["asked"]["revw"]),
                             ("unconfirmed (timeout)", "unconfirmed (unreachable)", "started"))
            self.assertEqual((waiting.state, waiting.again), ("waiting", True))                       # the flow clears applied and runs apply again
            self.assertIn("orch it is not in the room's seat list yet (its start was not confirmed, timeout: asked again under the same receipt)", waiting.reason)
            second = self.step.apply(self.ctx(), self.intent())
        self.assertEqual(second["asked"], {s: "started" for s in SEATS})
        self.assertEqual(sorted(room["acted"]), sorted(SEATS))                                        # each seat started once, none twice
        done = self.step.verdict(self.ctx(), self.intent(), second, self.observed())
        self.assertEqual((done.state, done.again), ("done", False))


class Refusal(Base):
    """A refused start (F2, F3): named on the page, failed only when the seat is not running, and re-asked on a Resume under a salted receipt."""
    ASKED = {"orch": "started", "desk": "refused (desk not started: spawn failed)", "revw": "started"}

    def judge(self, presence="vacant", **row):
        observed = self.observed()
        observed["seating"]["desk"] = {"chair": "desk", "generation": 3, "booted": False, "presence": presence, **row}
        return self.step.verdict(self.ctx(), self.intent(), {"asked": dict(self.ASKED)}, observed)

    def test_a_refused_seat_fails_by_name_only_on_an_explicit_vacant_row_and_any_other_row_waits(self):
        got = self.judge("vacant")
        self.assertEqual((got.state, got.echo), ("failed", {"refused": ["desk"]}))
        self.assertIn("desk not started: spawn failed", got.reason)
        self.assertNotIn("orch", got.reason)
        waiting = self.judge("room")                                                        # running, boot not acked: never a fresh receipt
        self.assertEqual((waiting.state, waiting.echo), ("waiting", None))
        self.assertIn("desk it has not acked its boot (its start was refused, desk not started: spawn failed)", waiting.reason)
        for label, row in (("relay", {"presence": "relay"}), ("no presence", {"presence": None})):
            with self.subTest(row=label):
                self.assertEqual(self.judge(**row).state, "waiting")                         # an unknown presence is not proof of vacancy
        observed = self.observed()
        observed["seating"].pop("desk")                                                     # a row the room omits (hidden) is unknown, not vacant
        unlisted = self.step.verdict(self.ctx(), self.intent(), {"asked": dict(self.ASKED)}, observed)
        self.assertEqual(unlisted.state, "waiting")
        self.assertIn("desk it is not in the room's seat list yet (its start was refused, desk not started: spawn failed)", unlisted.reason)

    def test_a_refused_seat_that_proved_booted_is_green_not_failed(self):
        observed = self.observed()
        got = self.step.verdict(self.ctx(), self.intent(), {"asked": dict(self.ASKED)}, observed)
        self.assertEqual(got.state, "done")

    def test_a_pending_receipt_is_labelled_pending_and_keeps_its_receipt_on_a_resume_even_with_a_vacant_row(self):
        """steward_seat._admit: a receipt with an intent and no outcome answers 409 `pending: ...`, which nothing re-runs. It is not a recorded refusal."""
        why = "pending: receipt e49534c9 has an intent and no outcome; nothing is re-run"
        for label, answer in (("detail", {"error": "refused", "detail": why}), ("error only", {"error": why})):
            with self.subTest(shape=label):
                def call(room, endpoint, body=None, receipt_id=None, **kw):
                    return (409, answer, receipt_id) if body["seat"] == "desk" else (200, {"outcome": "started"}, receipt_id)
                with mock.patch.object(steward_link, "call", call):
                    applied = self.step.apply(self.ctx(), self.intent())
                self.assertEqual(applied["asked"]["desk"], f"pending ({why})")
                observed = self.observed()
                observed["seating"]["desk"] = {"chair": "desk", "generation": 3, "booted": False, "presence": "vacant"}
                got = self.step.verdict(self.ctx(), self.intent(), applied, observed)
                self.assertEqual((got.state, got.echo), ("waiting", None))                   # never failed, never listed as refused
                self.assertIn("its start is pending on the room", got.reason)
                base = {s: seats_step.receipt_id(CID, s) for s in SEATS}
                self.assertEqual(self.sent(self.ctx(seats={"attempt": 5, "echo": got.echo}, resume=True))[0], base)      # no new id

    def sent(self, ctx):
        sent = {}

        def call(room, endpoint, body=None, receipt_id=None, **kw):
            sent[body["seat"]] = receipt_id
            return 200, {"outcome": "started"}, receipt_id
        with mock.patch.object(steward_link, "call", call):
            applied = self.step.apply(ctx, self.intent())
        return sent, applied

    def test_a_resume_after_a_refusal_salts_only_that_seats_receipt(self):
        base = {s: seats_step.receipt_id(CID, s) for s in SEATS}
        sent, applied = self.sent(self.ctx(seats={"attempt": 4, "echo": {"refused": ["desk"]}}, resume=True))
        self.assertEqual((sent["orch"], sent["revw"]), (base["orch"], base["revw"]))
        self.assertNotEqual(sent["desk"], base["desk"])
        self.assertRegex(sent["desk"], r"^[0-9a-f]{32}$")
        self.assertEqual(applied["salt"], {"desk": 4})
        again, _ = self.sent(self.ctx(seats={"attempt": 5, "echo": {"salt": {"desk": 4}}}))      # a watch tick's retry of that start: the same salted receipt
        self.assertEqual(again, sent)
        self.assertEqual(self.sent(self.ctx(seats={"attempt": 6, "echo": {"refused": ["desk"]}}))[0], base)     # no Resume, no new receipt
        self.assertEqual(self.sent(self.ctx())[0], base)

    def test_an_unconfirmed_salted_start_carries_its_salt_in_the_waiting_echo(self):
        applied = {"asked": {"orch": "started", "desk": "unconfirmed (timeout)", "revw": "started"}, "salt": {"desk": 4}}
        got = self.step.verdict(self.ctx(), self.intent(), applied, self.observed(seating={}, anchors={}))
        self.assertEqual((got.state, got.again, got.echo), ("waiting", True, {"salt": {"desk": 4}}))
        unread = self.step.verdict(self.ctx(), self.intent(), applied, {"unreadable": "the room could not be read (unreachable)"})
        self.assertEqual((unread.state, unread.again, unread.echo), ("waiting", True, {"salt": {"desk": 4}}))


class Readback(Base):
    def test_the_room_is_read_for_its_seat_list_and_each_seats_anchor(self):
        seen = []

        def call(room, endpoint, body=None, **kw):
            seen.append((endpoint, body))
            if endpoint == "state":
                return 200, {"data": {"seating": [{"chair": s, "generation": 3, "booted": True} for s in SEATS]}}, "r"
            return 200, {"data": {"chair": body["params"]["chair"], "generation": 3, **self.manifest()}}, "r"
        with mock.patch.object(steward_link, "call", call):
            got = self.step.readback(self.ctx(), self.intent())
        self.assertEqual(sorted(got["seating"]), sorted(SEATS))
        self.assertEqual(sorted(got["anchors"]), sorted(SEATS))
        self.assertEqual([e for e, _ in seen], ["state"] + ["read"] * 3)
        self.assertEqual(seen[1][1], {"kind": "anchor", "params": {"chair": "orch"}})

    def test_an_unreachable_room_or_an_unreadable_list_is_unreadable_never_empty(self):
        with mock.patch.object(steward_link, "call", side_effect=steward_link.StewardLinkError("unreachable", "down")):
            self.assertIn("unreachable", self.step.readback(self.ctx(), self.intent())["unreadable"])
        with mock.patch.object(steward_link, "call", return_value=(200, {"data": {}}, "r")):
            self.assertIn("without rows", self.step.readback(self.ctx(), self.intent())["unreadable"])
        with mock.patch.object(steward_link, "call", return_value=(503, {}, "r")):
            self.assertIn("503", self.step.readback(self.ctx(), self.intent())["unreadable"])

    def test_a_seats_anchor_that_will_not_read_is_unknown_for_that_seat_only(self):
        def call(room, endpoint, body=None, **kw):
            if endpoint == "state":
                return 200, {"data": {"seating": [{"chair": s, "generation": 3, "booted": True} for s in SEATS]}}, "r"
            chair = body["params"]["chair"]
            return (500, {}, "r") if chair == "desk" else (200, {"data": {"chair": chair, "generation": 3, **self.manifest()}}, "r")
        with mock.patch.object(steward_link, "call", call):
            got = self.step.readback(self.ctx(), self.intent())
        self.assertIn("500", got["anchors"]["desk"]["unknown"])
        self.assertIn("docs", got["anchors"]["orch"])


class Verdict(Base):
    def judge(self, observed):
        return self.step.verdict(self.ctx(), self.intent(), {}, observed)

    def test_every_seat_booted_at_its_generation_from_the_current_foundation_is_the_only_green(self):
        got = self.judge(self.observed())
        self.assertEqual((got.state, got.echo), ("done", {"seats": sorted(SEATS), "booted": 3, "foundation_docs": 2}))
        self.assertNotIn(str(self.project), repr(got.echo))

    def test_each_other_state_waits_and_names_the_seat_and_the_gap(self):
        def change(fn):
            observed = self.observed()
            fn(observed)
            return observed
        cases = {
            "not in the seat list": (change(lambda o: o["seating"].pop("desk")), "desk it is not in the room's seat list"),
            "not booted": (change(lambda o: o["seating"]["desk"].update(booted=False)), "desk it has not acked"),
            "no anchor": (change(lambda o: o["anchors"].update(desk={"unknown": "no accepted boot ack"})), "desk its boot manifest is unknown (no accepted boot ack)"),
            "generation": (change(lambda o: o["anchors"]["desk"].update(generation=2)), "desk its boot ack is generation 2 but the seat is generation 3"),
            "another chair's manifest": (change(lambda o: o["anchors"]["desk"].update(chair="revw")), "desk its boot manifest answer is for chair 'revw', not this seat"),
            "no chair named": (change(lambda o: o["anchors"]["desk"].pop("chair")), "desk its boot manifest answer is for chair None, not this seat"),
            "arbitrary digest": (change(lambda o: o["anchors"]["desk"]["docs"][0].update(sha256="0" * 64)), "desk its boot manifest does not carry these foundation docs read with the hash this create expected: A_Canon.md"),
            "indexed not read": (change(lambda o: o["anchors"]["desk"].update(self.manifest(mode="index"))), "A_Canon.md, A_Infra.md"),
            "doc missing": (change(lambda o: o["anchors"]["desk"].update(docs=o["anchors"]["desk"]["docs"][:1])), "A_Infra.md"),
            "no hash": (change(lambda o: o["anchors"]["desk"]["docs"][1].pop("sha256")), "A_Infra.md"),
        }
        for label, (observed, text) in cases.items():
            with self.subTest(case=label):
                got = self.judge(observed)
                self.assertEqual(got.state, "waiting")
                self.assertIn(text, got.reason)
                self.assertNotIn("orch", got.reason)                                                  # only the failing seat is named

    def test_an_unreadable_room_waits_and_a_matching_hash_for_another_doc_does_not_count(self):
        self.assertEqual((self.judge({"unreadable": "the room could not be read (unreachable)"}).state), "waiting")
        observed = self.observed()
        observed["anchors"]["desk"]["docs"] = [{"name": "A_Canon.md", "mode": "read", "sha256": sha(b"infra\n")},          # the right digest, bound to the wrong name
                                               {"name": "A_Infra.md", "mode": "read", "sha256": sha(b"canon\r\n")}]
        self.assertEqual(self.judge(observed).state, "waiting")

    def test_a_result_is_a_flow_result(self):
        self.assertIsInstance(self.judge(self.observed()), Result)


class OcGate(Base):
    """G121: when the room's seat list shows exactly one seeded OC (by role, not name), the OC alone gates the step and the other seats are named."""
    ASKED = {"orch": "started", "desk": "started", "revw": "started"}

    def observed(self, **over):
        got = super().observed(**over)
        got["seating"]["orch"]["roles"] = ["OC"]
        return got

    def judge(self, observed, asked=None):
        return self.step.verdict(self.ctx(), self.intent(), {"asked": dict(asked or self.ASKED)}, observed)

    def test_the_oc_acked_with_the_other_seats_still_booting_is_done_and_names_them(self):
        observed = self.observed()
        observed["seating"]["desk"]["booted"] = False
        observed["anchors"]["revw"] = {"unknown": "no accepted boot ack"}
        got = self.judge(observed)
        self.assertEqual(got.state, "done")
        self.assertEqual(got.echo, {"seats": sorted(SEATS), "booted": 1, "foundation_docs": 2, "oc": "orch",
                                    "others": {"desk": "booting: it has not acked its boot", "revw": "booting: its boot manifest is unknown (no accepted boot ack)"}})
        self.assertNotIn(str(self.project), repr(got.echo))

    def test_the_oc_not_acked_waits_whatever_the_other_seats_did(self):
        observed = self.observed()
        observed["seating"]["orch"]["booted"] = False
        got = self.judge(observed)
        self.assertEqual(got.state, "waiting")
        self.assertIn("orch it has not acked its boot", got.reason)
        self.assertNotIn("desk", got.reason)                                  # only the gating seat is named
        self.assertNotIn("every seat is gated", got.reason)

    def test_an_oc_refused_and_vacant_fails_as_before_and_a_refused_vacant_other_seat_does_not(self):
        observed = self.observed()
        observed["seating"]["orch"].update(booted=False, presence="vacant")
        got = self.judge(observed, dict(self.ASKED, orch="refused (spawn failed)"))
        self.assertEqual((got.state, got.echo), ("failed", {"refused": ["orch"]}))
        observed = self.observed()
        observed["seating"]["desk"].update(booted=False, presence="vacant")
        got = self.judge(observed, dict(self.ASKED, desk="refused (spawn failed)"))
        self.assertEqual(got.state, "done")
        self.assertEqual(got.echo["others"], {"desk": "not started: it has not acked its boot (its start was refused, spawn failed)"})

    def test_a_long_refusal_reaches_the_echo_whole_so_the_page_can_print_it(self):
        reason = " ".join(["the room refused the start because"] * 6)                 # 209 characters
        observed = self.observed()
        observed["seating"]["desk"].update(booted=False, presence="vacant")
        got = self.judge(observed, dict(self.ASKED, desk=f"refused ({reason})"))
        self.assertEqual(got.echo["others"], {"desk": f"not started: it has not acked its boot (its start was refused, {reason})"})
        self.assertGreater(len(got.echo["others"]["desk"]), 60)                       # the web render's old cut

    def test_a_non_oc_start_that_is_unconfirmed_and_not_proved_keeps_the_step_waiting_to_ask_again(self):
        observed = self.observed()
        observed["seating"]["desk"]["booted"] = False
        got = self.judge(observed, dict(self.ASKED, desk="unconfirmed (timeout)"))
        self.assertEqual((got.state, got.again), ("waiting", True))
        self.assertIn("desk", got.reason)
        self.assertEqual(self.judge(self.observed(), dict(self.ASKED, desk="unconfirmed (timeout)")).state, "done")      # proved booted: nothing to ask again

    def test_no_single_oc_gates_every_seat_as_before_and_says_so(self):
        for label, roles in (("none", {}), ("two", {"orch": ["OC"], "desk": ["OC"]})):
            with self.subTest(oc=label):
                observed = super().observed()
                for seat, role in roles.items():
                    observed["seating"][seat]["roles"] = role
                observed["seating"]["desk"]["booted"] = False
                got = self.judge(observed)
                self.assertEqual(got.state, "waiting")
                self.assertIn("desk it has not acked its boot", got.reason)
                self.assertIn("no single OC seat in the room's seat list, so every seat is gated", got.reason)

    def test_a_non_oc_anchor_that_will_not_read_is_that_seats_unknown_and_an_oc_one_is_unreadable(self):
        def call(oc_fails):
            def fake(room, endpoint, body=None, **kw):
                if endpoint == "state":
                    return 200, {"data": {"seating": [{"chair": s, "generation": 3, "booted": True, **({"roles": ["OC"]} if s == "orch" else {})} for s in SEATS]}}, "r"
                chair = body["params"]["chair"]
                if chair == ("orch" if oc_fails else "desk"):
                    raise steward_link.StewardLinkError("timeout", "no answer")
                return 200, {"data": {"chair": chair, "generation": 3, **self.manifest()}}, "r"
            return fake
        with mock.patch.object(steward_link, "call", call(False)):
            got = self.step.readback(self.ctx(), self.intent())
        self.assertEqual(got["anchors"]["desk"], {"unknown": "read anchor could not be read (timeout)"})
        self.assertIn("docs", got["anchors"]["revw"])
        self.assertEqual(self.judge(got).state, "done")                       # the OC is proved, so the unread seat is only named
        with mock.patch.object(steward_link, "call", call(True)):
            self.assertIn("timeout", self.step.readback(self.ctx(), self.intent())["unreadable"])


if __name__ == "__main__":
    unittest.main()
