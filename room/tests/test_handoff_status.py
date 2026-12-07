"""Handoff stages are evidence, not elapsed time or a successful spawn's prediction."""
import unittest
import copy

from room import handoff_status


RID = "rq-oc-g112-01234567"


def request(**over):
    return {"id": RID, "arc": "A", "chair": "oc", "generation": 112, "state": "failed", "oc_exchange": True,
            "doc": {"sha256": "a" * 64, "size": 123}, **over}


def event(row, name, generation=112, frm="room", **meta):
    return {"id": f"room:{row}", "arc": "A", "from": frm, "source": {"rowid": row},
            "meta": {"event": name, "chair": "oc", "generation": generation, **meta}}


class Stages(unittest.TestCase):
    def failed(self):
        return [event(1, "request_failed", request=RID)]

    def view(self, events, **over):
        return handoff_status.fold(request(**over), events)

    def test_outage_recovers_existing_oc_only_on_a_new_accepted_ack_and_then_a_new_live_turn(self):
        events = self.failed() + [event(2, "spawn", action="resume"), event(3, "boot_ack_refused")]
        out = self.view(events)
        self.assertEqual((out["stage"], out["alert"]["state"]), ("refused", "open"))
        events.append(event(4, "booted", ack="room:40"))
        out = self.view(events)
        self.assertEqual((out["stage"], out["alert"]["resolution"], out["alert"]["closed"]), ("boot ack", "recovered", "room:4"))
        events.append(event(5, "final_response", frm="oc"))
        out = self.view(events)
        self.assertEqual((out["stage"], out["reconcile"]), ("first live turn", "unknown"))
        self.assertEqual(out["evidence"]["live_turn"], "room:5")

    def test_old_boots_wrong_generations_and_fresh_replacements_do_not_ack_a_resume(self):
        events = [event(1, "booted"), event(2, "final_response", frm="oc"), event(3, "request_failed", request=RID),
                  event(4, "spawn", 113, action="resume"), event(5, "booted", 113),
                  event(6, "spawn", action="spawn"), event(7, "booted")]
        self.assertEqual(self.view(events)["alert"]["state"], "open")
        self.assertEqual(self.view(events)["stage"], "failure")
        events += [event(8, "spawn", action="resume"), event(9, "final_response", frm="oc")]
        self.assertEqual(self.view(events)["stage"], "spawn")
        self.assertEqual(self.view(events)["alert"]["state"], "open")

    def test_wrapped_and_exchange_confirmed_are_not_reconciled(self):
        out = self.view([], state="wrapped", exchange_status="confirmed", successor=113)
        self.assertEqual((out["exchange"], out["reconcile"], out["stage"]), ("confirmed", "unknown", "unknown"))
        events = [event(1, "handoff_reconcile_open", request=RID),
                  event(2, "handoff_unreconciled", successor=113, reconciled=False),
                  event(3, "handoff_lease_closed", exchange={"request": RID}, why="ledger reconcile: predecessor quiet")]
        out = self.view(events, state="wrapped", successor=113)
        self.assertEqual((out["reconcile"], out["alert"]["state"]), ("unreconciled", "open"))

    def test_normal_candidate_boot_is_not_lost_when_it_activates_after_booting(self):
        events = [event(1, "occupant_candidate", 113, request=RID), event(2, "booted", 113),
                  event(3, "occupant_activated", 113, request=RID), event(4, "final_response", 113, frm="oc"),
                  event(5, "handoff_reconcile_open", request=RID),
                  event(6, "handoff_lease_closed", exchange={"request": RID}, why="ledger reconcile: reconciled")]
        out = self.view(events[:4], state="acked", successor=113, candidate=113)
        self.assertEqual(out["stage"], "first live turn")
        out = self.view(events, state="wrapped", successor=113)
        self.assertEqual((out["stage"], out["reconcile"], out["alert"]["state"]), ("handoff reconciled", "reconciled", "none"))

    def test_unreconciled_successor_resume_and_first_resolution_keep_the_same_episode(self):
        events = [event(1, "handoff_unreconciled", successor=113, reconciled=False),
                  event(2, "spawn", 113, action="resume"), event(3, "booted", 113)]
        before = self.view(events, successor=113, state="wrapped")["alert"]
        self.assertEqual(before["resolution"], "recovered")
        events += [event(4, "handoff_unreconciled", successor=113, reconciled=True)]
        self.assertEqual(self.view(events * 2, successor=113, state="wrapped")["alert"], before)

    def test_another_request_or_an_unbound_successor_cannot_reconcile_this_one(self):
        events = [event(1, "request_failed", request="rq-oc-g111-01234567"),
                  event(2, "handoff_unreconciled", successor=113, reconciled=False),
                  event(3, "handoff_lease_closed", exchange={"request": "other"}, why="ledger reconcile: reconciled")]
        self.assertEqual(self.view(events)["alert"]["state"], "none")

    def test_receipt_outcome_does_not_predict_spawn_boot_or_reconciliation(self):
        receipt = "a" * 32
        events = [event(1, "steward_intent", receipt_id=receipt),
                  event(2, "steward_action", receipt_id=receipt, outcome="ok", detail='{"seat":"oc","outcome":"recovered"}')]
        out = handoff_status.fold(request(state="starting"), events, receipt)
        self.assertEqual((out["action"], out["stage"], out["reconcile"]), ("accepted", "action accepted", "unknown"))
        self.assertEqual(handoff_status.fold(request(), events, "b" * 32)["action"], "unknown")


class Superseded(unittest.TestCase):
    LATER = "rq-oc-g113-87654321"

    def proof(self):
        return [event(2, "occupant_activated", 114, predecessor=113, request=self.LATER, sha256="b" * 64),
                event(3, "request_acked", 113, request=self.LATER, sha256="b" * 64, kind="handoff")]

    def view(self, proof):
        failed = event(1, "handoff_unreconciled", successor=113, reconciled=False, why="original window still open")
        return handoff_status.fold(request(state="wrapped", successor=113, ack="room:90"), [failed, *proof])

    def test_later_ack_closes_only_the_alert_and_exposes_its_proof_without_rewriting_history(self):
        proof = self.proof()
        before = copy.deepcopy(proof)
        out = self.view(proof)
        self.assertEqual(out["alert"], {"state": "closed", "opened": "room:1", "closed": "room:3", "resolution": "superseded",
                                        "superseding_request": self.LATER, "superseding_generation": 114})
        self.assertEqual((out["state"], out["ack"], out["reconcile"], out["reason"]),
                         ("wrapped", "room:90", "unreconciled", "original window still open"))
        self.assertEqual(out["stage"], "superseded")
        self.assertEqual(out["evidence"], {"superseding_activation": "room:2", "superseding_ack": "room:3"})
        self.assertEqual(proof, before)

    def test_historical_eight_shapes_need_no_alias_and_can_share_a_later_proof(self):
        for chair, old, successor, newer in (("oc", 284, 285, 286), ("orch", 15, 16, 17), ("orch", 41, 42, 43),
                                             ("orch", 46, 47, 48), ("orch", 67, 68, 69), ("orch", 98, 99, 101),
                                             ("orch", 99, 100, 101), ("orch", 105, 106, 107)):
            with self.subTest(chair=chair, generation=old):
                rid, later = f"rq-{chair}-g{old}-00000001", f"rq-{chair}-g{newer - 1}-00000002"
                events = [event(1, "handoff_unreconciled", old, chair=chair, successor=successor, reconciled=False),
                          event(2, "occupant_activated", newer, chair=chair, predecessor=newer - 1, request=later, sha256="b" * 64),
                          event(3, "request_acked", newer - 1, chair=chair, request=later, sha256="b" * 64, kind="handoff")]
                out = handoff_status.fold(request(id=rid, chair=chair, generation=old, successor=successor), events)
                self.assertEqual((out["alert"]["resolution"], out["alert"]["superseding_generation"]), ("superseded", newer))

    def test_digest_identity_generation_and_order_are_required_not_boots_or_body_text(self):
        for case in ("wrong digest", "missing digest", "other request", "original request", "wrong predecessor",
                     "same generation", "other chair", "other arc", "wrong sender", "ack before activation", "boot only"):
            with self.subTest(case=case):
                proof = self.proof()
                if case == "wrong digest":
                    proof[1]["meta"]["sha256"] = "c" * 64
                    proof[1]["body"] = "acked bbbbbbbbbbbbbbbb"  # prose cannot repair contradictory metadata
                elif case == "missing digest":
                    proof[0]["meta"].pop("sha256")
                    proof[1]["meta"].pop("sha256")
                elif case == "other request":
                    proof[1]["meta"]["request"] = "rq-oc-g113-11111111"
                elif case == "original request":
                    for e in proof:
                        e["meta"]["request"] = RID
                elif case == "wrong predecessor":
                    proof[1]["meta"]["generation"] = 112
                elif case == "same generation":
                    proof[0]["meta"]["generation"] = 113
                elif case == "other chair":
                    for e in proof:
                        e["meta"]["chair"] = "orch"
                elif case == "other arc":
                    for e in proof:
                        e["arc"] = "B"
                elif case == "wrong sender":
                    for e in proof:
                        e["from"] = "oc"
                elif case == "ack before activation":
                    proof[0]["source"]["rowid"], proof[1]["source"]["rowid"] = 3, 2
                else:
                    proof[1] = event(3, "booted", 114)
                self.assertEqual(self.view(proof)["alert"]["state"], "open")

    def test_duplicate_events_and_later_recovery_do_not_change_the_first_closure(self):
        proof = self.proof()
        before = self.view(proof)["alert"]
        later = [event(4, "spawn", 113, action="resume"), event(5, "booted", 113)]
        self.assertEqual(self.view(proof * 2 + later)["alert"], before)
        self.assertEqual(self.view(proof[:1])["alert"]["state"], "open")
