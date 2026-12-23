"""test_pager.py v2: Desk asks page through one authorized OC, with explicit text limits and truthful receipts.
Once/coalescing/cap/replay and the existing PushNotification rule checks stay covered.

    python -m unittest room.tests.test_pager
"""
import json
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

from datetime import datetime, timezone

from room import config, db, desk, deskfold, eviction, mcp, pager, roomconfig, rules
from room.store import Store
from room.tests.test_roles import Frozen

ARC = "T_arc"


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Pager(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.store = Store()
        self.log = db.Log(self.tmp / "room.db")
        self._was = roomconfig.freeze(roomconfig.RoomConfig(chairs={
            "oc": roomconfig.Chair("claude", roles=("OC",), arc=ARC),
            "cc1": roomconfig.Chair("claude", roles=("ENG", "DESK"), arc=ARC),
            "cc5": roomconfig.Chair("claude", roles=("ENG",), arc=ARC)}))
        self.clock = time.time()
        self.reach = {"oc": True, "cc1": True, "cc5": True}

    def tearDown(self):
        roomconfig.freeze(self._was)
        self.log.close()
        self._tmp.cleanup()

    def pager(self, store=None):
        return pager.Pager(store or self.store, self.log, ARC, reachable=lambda c: self.reach.get(c, False),
                           now=lambda: self.clock)

    def ask(self, text, frm="room", arc=ARC, tag="A1", at=None, **meta):
        ev = db.record(self.log, self.store, frm=frm, to=["jake"], kind="ask", arc=arc, body=f"- {tag}: {text}",
                       meta=meta)
        if at is not None:
            self.store.events[ev["id"]]["ts"] = _iso(at)
        return ev

    def reply(self, page, body, frm="oc"):
        return db.record(self.log, self.store, frm=frm, to=["room"], kind="say", arc=ARC, body=body, refs=[page["id"]])

    def of(self, event, store=None):
        return [e for e in sorted((store or self.store).events.values(), key=lambda e: e["seq"])
                if (e.get("meta") or {}).get("event") == event and (e.get("meta") or {}).get(pager.MARK)]

    def answer(self, ask, tag, frm="jake", **meta):
        return db.record(self.log, self.store, frm=frm, to=[ask["from"]], kind="answer", arc=ARC, body="done",
                         refs=[ask["id"]], meta=dict(meta, tag=tag, disposition=meta.get("disposition", "done")))

    # ---- P37-4 #3: an ask the log shows answered is not paged -----------------------------------------------------
    def test_an_ask_the_owner_answered_is_not_paged_and_a_withdrawal_closes_it_too(self):
        for frm, meta in (("jake", {}), ("cc5", {"disposition": "withdrawn"})):
            with self.subTest(frm=frm):
                a = self.ask(f"answered by {frm}")
                self.answer(a, "A1", frm=frm, **meta)
                self.assertEqual(self.pager().pass_(), 0)
                self.assertEqual(self.of("page"), [])

    def test_a_chair_s_plain_answer_does_not_close_an_ask_to_the_owner_so_it_still_pages(self):
        a = self.ask("still open")
        self.answer(a, "A1", frm="cc5")
        self.assertEqual(self.pager().pass_(), 1)

    def test_a_partly_answered_ask_pages_its_open_item_not_the_answered_first_one(self):
        a = db.record(self.log, self.store, frm="room", to=["jake"], kind="ask", arc=ARC, body="- A1: first\n- A2: second")
        self.answer(a, "A1")
        self.assertEqual(self.pager().pass_(), 1)
        [p] = self.of("page")
        self.assertEqual(p["meta"]["text"], "TSaR: second")

    # ---- P55-10 e1: the asks come from the Desk's open set (the fold, else the log, else the hot events), never the hot desk rows ---
    def folded(self):
        """A Desk fold on the (still empty) store; -> the fold."""
        self.store.register_fold("desk", ("desk",), deskfold.DeskFold)
        return self.store.eager("desk")

    def without_hot_desk_rows(self):
        """The hot desk bucket reads empty, as if its rows were evicted: only the pager's own rows stay."""
        real = self.store.bucket
        return patch.object(self.store, "bucket", lambda *keys: [] if keys == (("desk",),) else real(*keys))

    def test_the_folds_open_set_serves_a_mixed_desk_and_paging_is_unchanged(self):
        self.folded()
        paged = self.ask("paged already")
        self.assertEqual(self.pager().pass_(), 1)
        self.answer(self.ask("answered"), "A1")
        part = db.record(self.log, self.store, frm="room", to=["jake"], kind="ask", arc=ARC, body="- A1: first\n- A2: second")
        self.answer(part, "A1")
        self.ask("elsewhere", arc="B_arc")
        self.ask("the pager's own", **{pager.MARK: True})
        self.ask("decide", tag="D1")
        self.ask("old backlog", at=self.clock - pager.MAX_AGE_S - 60)
        self.ask("push it", push_approval=True)          # the broker prompts the phone itself: never a page (P57-6)
        self.assertEqual(self.pager().pass_(), 1)
        self.assertEqual([p["meta"]["sources"] for p in self.of("page")], [[paged["id"]], [part["id"]]])
        self.assertNotIn("desk_fold", self.store.errors)

    def test_an_ask_the_hot_desk_rows_no_longer_hold_still_pages_from_the_fold(self):
        self.folded()
        a = self.ask("evicted from the hot rows")
        with self.without_hot_desk_rows():
            self.assertEqual(self.pager().pass_(), 1)
        self.assertEqual([p["meta"]["sources"] for p in self.of("page")], [[a["id"]]])

    def test_a_push_approval_is_never_paged_whether_or_not_the_hot_rows_hold_it(self):
        self.folded()
        self.ask("push it", push_approval=True)
        self.assertEqual(self.pager().pass_(), 0)
        with self.without_hot_desk_rows():
            self.assertEqual(self.pager().pass_(), 0)
        self.assertEqual(self.of("page"), [])

    def test_a_partly_answered_ask_pages_its_open_item_with_the_hot_rows_gone(self):
        self.folded()
        a = db.record(self.log, self.store, frm="room", to=["jake"], kind="ask", arc=ARC, body="- A1: first\n- A2: second")
        self.answer(a, "A1")
        with self.without_hot_desk_rows():
            self.assertEqual(self.pager().pass_(), 1)
        self.assertEqual([p["meta"]["text"] for p in self.of("page")], ["TSaR: second"])

    def test_an_answered_ask_and_an_old_one_page_nothing_with_the_hot_rows_gone(self):
        self.folded()
        self.answer(self.ask("answered"), "A1")
        self.ask("old backlog", at=self.clock - pager.MAX_AGE_S - 60)
        with self.without_hot_desk_rows():
            self.assertEqual(self.pager().pass_(), 0)
        self.assertEqual(self.of("page"), [])

    def test_a_named_desk_fold_error_moves_the_pager_to_the_logs_own_read(self):
        fold = self.folded()
        a = self.ask("only the log has it")
        fold.asks.clear()                                       # the fold differs from the log on purpose
        self.store.cold = self.log
        self.store.set_error("desk_fold", "named")
        with self.without_hot_desk_rows():
            self.assertEqual(self.pager().pass_(), 1)
        self.assertEqual([p["meta"]["sources"] for p in self.of("page")], [[a["id"]]])

    def test_an_open_set_read_that_raises_fails_the_pass_and_pages_nothing(self):
        fold = self.folded()
        self.ask("x")
        with patch.object(fold, "candidates", side_effect=RuntimeError("boom")), self.assertRaises(RuntimeError):
            self.pager().pass_()
        self.assertEqual(self.of("page"), [])

    def test_no_fold_registered_pages_from_the_hot_events(self):
        a = self.ask("x")
        self.assertEqual(self.pager().pass_(), 1)
        self.assertEqual([p["meta"]["sources"] for p in self.of("page")], [[a["id"]]])

    # ---- a page ----------------------------------------------------------------------------------------------------
    def test_paging_selects_one_reachable_same_arc_owner_and_never_the_desk(self):
        for role in ("OC", "STEW"):
            with self.subTest(role=role):
                chairs = {"oc": roomconfig.Chair("claude", roles=(role,), arc=ARC),
                          "a_down": roomconfig.Chair("claude", roles=(role,), arc=ARC),
                          "z_owner": roomconfig.Chair("claude", roles=(role,), arc=ARC),
                          "other": roomconfig.Chair("claude", roles=(role,), arc="B_arc"),
                          "default": roomconfig.Chair("claude", roles=(role,)),
                          "cc1": roomconfig.Chair("claude", roles=("DESK",), arc=ARC)}
                roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
                self.reach.update(a_down=False, z_owner=True, other=True, default=True)
                source = self.ask(role)
                self.assertEqual(self.pager().pass_(), 1)
                page = self.of("page")[-1]
                self.assertEqual((page["arc"], page["to"], page["meta"]["sources"]), (ARC, ["oc"], [source["id"]]))

    def test_other_arc_or_unreachable_owner_fails_durably_without_a_page(self):
        for local in (False, True):
            with self.subTest(local=local):
                chairs = {"other": roomconfig.Chair("claude", roles=("OC",), arc="B_arc"),
                          "default": roomconfig.Chair("claude", roles=("OC",)),
                          "cc1": roomconfig.Chair("claude", roles=("DESK",), arc=ARC)}
                if local:
                    chairs["down"] = roomconfig.Chair("claude", roles=("OC",), arc=ARC)
                roomconfig.freeze(roomconfig.RoomConfig(chairs=chairs))
                self.reach.update(other=True, default=True, down=False)
                source = self.ask(str(local))
                self.assertEqual(self.pager().pass_(), 1)
                failure = self.of("page_failed")[-1]
                self.assertEqual((failure["arc"], failure["meta"]["sources"], failure["meta"]["why"]),
                                 (ARC, [source["id"]], f"no reachable OC chair on {ARC} to send it"))
                self.assertEqual(self.pager().pass_(), 0)
                fresh = Store()
                db.replay(self.log, fresh)
                self.assertEqual(self.pager(fresh).pass_(), 0)
        self.assertEqual(self.of("page"), [])

    def test_the_real_long_a4_reaches_the_oc_whole_once(self):
        text = (
            "When you're back: prove API billing on one Codex chair, about 5 min (P54-30, live in f091b48a). "
            "Codex only, because Claude Terminal chairs need Subscription mode. (1) Settings (⚙, bottom left), "
            '"API keys and billing" card, OpenAI: paste your OpenAI API key and press Set. The card should say "Key set". '
            '(2) Same row: change the billing dropdown from Subscription to "API billing". The note should say '
            '"Billing choice saved for new launches." Running chairs keep their mode. (3) Roster (◎), Add seat: '
            'role ENG, vendor Codex, default model, "works in its own folder", then Add. (4) The new seat boots and '
            "posts its ack in Conversation. Within a few minutes your OpenAI platform Usage page shows its requests, "
            "and your Codex subscription login still works. (5) Flip OpenAI back to Subscription afterwards unless "
            "you want API billing to stay, and tell me to remove the test seat."
        )
        a = self.ask(text, frm="oc", tag="A4")
        self.assertEqual(self.pager().pass_(), 1)
        [p] = self.of("page")
        self.assertEqual((p["to"], p["kind"], p["meta"]["incident"], p["meta"]["sources"]),
                         (["oc"], "say", a["id"], [a["id"]]))
        self.assertEqual(p["meta"]["text"], "TSaR: " + text)
        self.assertIn(p["meta"]["text"], p["body"])
        self.assertIn("room.say to=phone", p["body"])
        self.assertNotIn("PushNotification", p["body"])
        self.assertEqual(self.pager().pass_(), 0)                      # once: the next pass pages nothing

    def test_over_budget_unicode_has_a_marked_cut_and_full_ask_reference(self):
        original = "界" * 1000
        source = self.ask(original, frm="oc")
        self.pager().pass_()
        [page] = self.of("page")
        text = page["meta"]["text"]
        tail = f"… [cut; full ask at {source['id']}]"
        self.assertLessEqual(len(text.encode("utf-8")), 2000)
        self.assertTrue(text.endswith(tail))
        self.assertTrue(("TSaR: " + original).startswith(text.removesuffix(tail)))
        self.assertNotIn("\ufffd", text)

    def test_a_restart_past_result_s_finds_an_old_pages_evicted_reply_and_times_out_the_silent_one(self):
        """orch#99 S2b (REV 599639 #2): replies are mail, which may be evicted; the walk reads them back, so a restart that
        finds two old unresolved pages records the real reply for one and the timeout for the other."""
        self.ask("answered")
        self.ask("silent")
        self.assertEqual(self.pager().pass_(), 2)
        answered, silent = self.of("page")
        reply = self.reply(answered, json.dumps({"delivered": True}))
        for n in range(30):                                            # unrelated mail after it, enough to evict the reply
            db.record(self.log, self.store, frm=("cc5", "oc", "cc1")[n % 3], to=["oc"], kind="say", arc=ARC, body=f"chatter {n}")
        self.clock += pager.RESULT_S + 60                               # the room was down past RESULT_S
        fresh = Store()
        with patch.object(eviction, "MAIL_CAP", 3), patch.object(eviction, "MAIL_HYSTERESIS", 1), \
                patch("room.steward.is_steward_room", return_value=False):
            eviction.register(fresh, self.log)
            db.replay(self.log, fresh)
            eviction.settle(fresh)
        self.assertNotIn(reply["id"], fresh.events)
        self.assertEqual(self.pager(fresh).pass_(), 2)
        [sent] = self.of("page_sent", fresh)
        self.assertEqual((sent["meta"]["page"], sent["meta"]["reply"]), (answered["id"], reply["id"]))
        [failed] = [e for e in fresh.events.values() if (e.get("meta") or {}).get("event") == "page_failed"]
        self.assertEqual(failed["meta"]["page"], silent["id"])
        self.assertEqual(self.pager(fresh).pass_(), 0)                  # both resolved: the walk never runs for them again

    def test_a_decision_only_ask_or_another_arcs_ask_is_not_an_incident(self):
        self.ask("pick a colour", tag="D1")
        self.ask("COBALT needs you", arc="COBALT_other")
        self.assertEqual(self.pager().pass_(), 0)
        self.assertEqual(self.of("page"), [])

    def relay_file(self, name, text, frm):
        """A relay Desk file as the scanner files it: source relay_file, never room mail."""
        ev = {"id": f"relay:{ARC}/{name}", "arc": ARC, "from": frm, "to": ["jake"], "kind": "ask",
              "body": f"- A1: {text}", "ts": _iso(self.clock), "source": {"type": "relay_file"}, "meta": {}}
        self.store.upsert_event(ev)
        return ev

    def test_a_room_ask_and_its_relay_mirror_page_once(self):
        """The first live walk (cc1 room:48614): an OC ask and the relay file the room wrote for it paged twice."""
        a = self.ask("add the deploy key", frm="oc", relay_files=["from_oc_to_jake_1377.md"])
        self.relay_file("from_oc_to_jake_1377.md", "add the deploy key", "oc")
        self.pager().pass_()
        self.assertEqual([p["meta"]["sources"] for p in self.of("page")], [[a["id"]]])

    def test_a_relay_seats_ask_pages_once_through_its_import(self):
        """What the Desk reads (desk.build_desk): the import of a relay seat's file, not the raw file."""
        self.relay_file("from_cxu_to_jake_3.md", "pick a layout", "cxu")
        imported = self.ask("pick a layout", frm="cxu", source_file=f"{ARC}/from_cxu_to_jake_3.md")
        self.pager().pass_()
        self.assertEqual([p["meta"]["sources"] for p in self.of("page")], [[imported["id"]]])

    def test_the_backlog_is_never_paged(self):
        self.ask("an old one", at=self.clock - pager.MAX_AGE_S - 1)
        self.assertEqual(self.pager().pass_(), 0)

    def test_a_restart_re_pages_nothing(self):
        self.ask("x", event="not_going", chair="cc6", generation=4)
        self.pager().pass_()
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(self.pager(fresh).pass_(), 0)
        self.assertEqual(len(self.of("page", fresh)), 1)

    # ---- no loop (46195 #1) ----------------------------------------------------------------------------------------
    def test_the_pagers_own_failure_notice_never_pages_and_is_no_desk_ask(self):
        self.reach["oc"] = False
        self.ask("x", event="not_going", chair="cc6", generation=4)
        self.pager().pass_()
        [f] = self.of("page_failed")
        self.assertEqual((f["to"], f["kind"], f["meta"]["error"]), (["room"], "system", True))   # P37-34: SYLC, not the Desk
        self.assertIn("cc6.g4", f["body"])
        self.reach["oc"] = True
        self.assertEqual(self.pager().pass_(), 0)                      # the failure A1 is marked: no page about itself
        self.assertEqual(self.of("page"), [])

    # ---- one incident ----------------------------------------------------------------------------------------------
    def test_a_handoffs_ack_alarm_and_its_final_failure_are_one_incident_and_the_final_goes_at_once_once(self):
        self.ask("cc6 generation 5 has not acked its handoff document", event="not_going", chair="cc6", generation=5,
                 request="rq-1")
        self.pager().pass_()
        self.ask("cc6's handoff request rq-1 failed", event="handoff_failed", chair="cc6", request="rq-1")
        self.assertEqual(self.pager().pass_(), 1)                      # inside the window, but a final: at once
        pages = self.of("page")
        self.assertEqual([p["meta"]["incident"] for p in pages], ["handoff:rq-1", "handoff:rq-1"])
        self.assertEqual([p["meta"]["final"] for p in pages], [False, True])
        self.ask("cc6's handoff request rq-1 failed again", event="handoff_failed", chair="cc6", request="rq-1")
        self.assertEqual(self.pager().pass_(), 0)                      # the one immediate final is spent: it coalesces

    def test_follow_ups_coalesce_for_ten_minutes_into_one_page(self):
        self.ask("first", event="not_going", chair="cc6", generation=4)
        self.pager().pass_()
        self.reply(self.of("page")[0], json.dumps({"delivered": True}))  # only the follow-up is due
        b = self.ask("second", event="not_going", chair="cc6", generation=4)
        c = self.ask("third", event="not_going", chair="cc6", generation=4)
        self.clock += pager.COALESCE_S - 5
        self.pager().pass_()
        self.assertEqual(len(self.of("page")), 1)                      # held inside the window
        self.clock += 10
        self.pager().pass_()
        self.assertEqual(len(self.of("page")), 2)
        follow = self.of("page")[-1]
        self.assertEqual((follow["meta"]["sources"], follow["meta"]["text"]), ([b["id"], c["id"]], "TSaR update (2): third"))

    # ---- the cap ---------------------------------------------------------------------------------------------------
    def test_past_six_an_hour_a_page_is_skipped_onto_the_desk(self):
        for g in range(pager.CAP + 1):
            self.ask(f"chair {g}", event="not_going", chair="cc6", generation=g)
        self.pager().pass_()
        self.assertEqual(len(self.of("page")), pager.CAP)
        [s] = self.of("page_skipped")
        self.assertEqual((s["to"], s["kind"], s["meta"]["incident"], s["meta"]["error"]), (["room"], "system", "cc6.g6", True))
        self.assertIn("cap", s["body"])

    # ---- the OC's phone receipt -----------------------------------------------------------------------------------
    def test_a_phone_send_with_the_page_ref_waits_for_the_receipt_to_room(self):
        self.ask("send then receipt", frm="oc")
        self.assertEqual(self.pager().pass_(), 1)
        [page] = self.of("page")
        db.record(self.log, self.store, frm="oc", to=["phone"], kind="say", arc=ARC,
                  body=page["meta"]["text"], refs=[page["id"]])
        db.record(self.log, self.store, frm="oc", to=["cc1"], kind="say", arc=ARC,
                  body="acknowledged", refs=[page["id"]])
        self.assertEqual(self.pager().pass_(), 0)
        self.assertEqual(self.of("page_failed"), [])
        reply = self.reply(page, json.dumps({"delivered": True}))
        self.assertEqual(self.pager().pass_(), 1)
        [sent] = self.of("page_sent")
        self.assertEqual((sent["meta"]["page"], sent["meta"]["reply"]), (page["id"], reply["id"]))
        self.assertEqual(self.pager().pass_(), 0)
        self.assertEqual(len(self.of("page")), 1)

    def test_only_confirmed_delivery_records_sent_and_unknown_receipts_never_claim_not_sent(self):
        cases = (({"delivered": True}, "page_sent", "sent:"),
                 (mcp.CAPPED_SAY + json.dumps({"delivered": True}), "page_sent", "sent:"),
                 ({"delivered": False}, "page_failed", "not delivered"),
                 ({"delivered": False, "unconfirmed": True}, "page_failed", "delivery UNKNOWN"),
                 ("malformed receipt", "page_failed", "delivery UNKNOWN"))
        for i, (receipt, event, wording) in enumerate(cases):
            with self.subTest(receipt=receipt):
                self.ask(f"receipt {i}", frm="oc")
                self.assertEqual(self.pager().pass_(), 1)
                page = self.of("page")[-1]
                self.reply(page, json.dumps(receipt) if isinstance(receipt, dict) else receipt)
                self.assertEqual(self.pager().pass_(), 1)
                result = self.of(event)[-1]
                self.assertEqual(result["meta"]["page"], page["id"])
                self.assertIn(wording, result["body"])
                self.assertNotIn("not sent", result["body"])
                if wording == "delivery UNKNOWN":
                    self.assertNotIn("not delivered", result["body"])
                self.assertEqual(self.pager().pass_(), 0)          # no retry or second result
        self.assertEqual(len(self.of("page_sent")), 2)
        self.assertEqual(self.of("page_skipped"), [])
        self.assertEqual([e for e in self.store.events.values() if e.get("kind") == "ask"
                          and e.get("to") == ["jake"] and (e.get("meta") or {}).get(pager.MARK)], [])
        self.ask("silent", frm="oc")
        self.pager().pass_()
        silent = self.of("page")[-1]
        self.reply(silent, json.dumps({"delivered": True}), frm="cc5")  # not the page recipient
        self.clock += pager.RESULT_S + 1
        self.pager().pass_()
        f = self.of("page_failed")[-1]
        self.assertEqual((f["meta"]["page"], f["to"], f["kind"]), (silent["id"], ["room"], "system"))
        self.assertIn("delivery UNKNOWN", f["body"])
        self.assertNotIn("not sent", f["body"])
        self.assertEqual(self.pager().pass_(), 0)                      # each page gets one result

    def test_an_old_page_and_its_reply_keep_their_interpretation_on_replay(self):
        source = self.ask("old page")
        page = db.record(self.log, self.store, frm="room", to=["cc1"], kind="say", arc=ARC, body="legacy PAGE",
                         meta={pager.MARK: True, "event": "page", "incident": source["id"], "sources": [source["id"]]})
        reply = self.reply(page, "PushNotification: Terminal notification sent. Mobile push requested.", frm="cc1")
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(self.pager(fresh).pass_(), 1)
        [sent] = self.of("page_sent", fresh)
        self.assertEqual((sent["meta"]["page"], sent["meta"]["reply"]), (page["id"], reply["id"]))
        self.assertEqual(self.pager(fresh).pass_(), 0)
        self.assertEqual(len(self.of("page", fresh)), 1)

    # ---- P37-34: the notice is no Desk ask, and the old ones are withdrawn once ------------------------------------
    def old_notice(self, event="page_failed", **kw):
        """A pager ask as the old _on_desk filed it: marked, from the room, an A1 to the owner."""
        return db.record(self.log, self.store, frm="room", to=["jake"], kind="ask", arc=ARC,
                         body="- A1: phone page for cc6.g4 not sent (x)",
                         meta=dict({"event": event, pager.MARK: True, "incident": "cc6.g4", "sources": [], "page": None}, **kw))

    def open_on_desk(self, ask):
        return pager.open_items(self.log, ask)

    def withdrawals(self):
        return [e for e in self.store.events.values() if e.get("kind") == "answer" and e.get("from") == "room"]

    def test_the_sweep_withdraws_old_marked_pager_asks_and_nothing_else(self):
        old = [self.old_notice("page_failed"), self.old_notice("page_skipped")]
        real = self.ask("a chair's own ask")                                  # from a chair, no MARK
        room_ask = self.ask("the room's own, unmarked", event="page_failed")   # from=room, but no MARK
        answered = self.old_notice()
        self.answer(answered, "A1")
        self.assertEqual(self.pager().sweep_old(), 2)
        for ev in old:
            self.assertEqual(self.open_on_desk(ev), [])
        self.assertTrue(self.open_on_desk(real) and self.open_on_desk(room_ask))
        self.assertEqual(sorted(w["refs"][0] for w in self.withdrawals() if w["meta"].get("disposition") == "withdrawn"),
                         sorted(e["id"] for e in old))
        for w in self.withdrawals():
            self.assertEqual(w["to"], ["room"])                               # told to nobody

    def test_the_sweep_runs_once_even_dormant_and_a_second_boot_finds_nothing(self):
        a = self.old_notice()
        p = pager.Pager(self.store, self.log, ARC, reachable=lambda c: True, now=lambda: self.clock, mode=lambda: "dormant")
        self.assertEqual(p.pass_(), 0)                                        # dormant pages nothing, yet the sweep ran
        self.assertEqual(self.open_on_desk(a), [])
        count = len(self.withdrawals())
        self.old_notice()                                                     # a new old-shaped ask: this process won't re-sweep
        p.pass_()
        self.assertEqual(len(self.withdrawals()), count)
        fresh = Store()
        db.replay(self.log, fresh)
        self.assertEqual(self.pager(fresh).sweep_old(), 1)                    # a restart sweeps the one still open, not the closed
        self.assertEqual(len([e for e in fresh.events.values() if e.get("kind") == "answer" and e.get("from") == "room"]),
                         count + 1)

    def test_the_sweep_waits_for_ready(self):
        a = self.old_notice()
        p = pager.Pager(self.store, self.log, ARC, ready=lambda: False, now=lambda: self.clock)
        self.assertEqual(p.pass_(), 0)
        self.assertTrue(self.open_on_desk(a))


class ShippedPushRow(Frozen):
    """The shipped rules.toml (46195 #2): PushNotification is allowed, and nothing else on DESK widens."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = str(pathlib.Path(self._tmp.name))
        self.r = rules.Rules(config.RULES)
        self.assertIsNotNone(self.r.current(), self.r.error)

    def ev(self, chair, tool, ti):
        return self.r.evaluate(tool, ti, self.ws, self.ws, chair=chair)

    def test_every_chair_may_push_a_notification_by_default(self):
        """oc#267: the DESK/OC `phone page` row went with the default-allow; no rule asks about PushNotification."""
        for chair in ("cc1", "oc", "cc2", "occ", "x1", None):
            with self.subTest(chair=chair):
                v = self.ev(chair, "PushNotification", {"message": "TSaR: x", "status": "proactive"})
                self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_what_stays_refused_on_desk(self):
        for tool, ti, want in (("AskUserQuestion", {}, "deny"), ("PushNotificationX", {}, "allow"),
                               ("mcp__claude-in-chrome__navigate", {"url": "http://127.0.0.1:8787/"}, "deny"),
                               ("Bash", {"command": "git push origin main"}, "deny"),
                               ("WebFetch", {"url": "https://example.com"}, "allow")):
            with self.subTest(tool=tool):
                self.assertEqual(self.ev("cc1", tool, ti)["disposition"], want)


if __name__ == "__main__":
    unittest.main()
