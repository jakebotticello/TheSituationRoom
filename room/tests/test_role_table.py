"""Role table validation and stable-key compatibility."""
import contextlib
import pathlib
import tempfile
import unittest
from unittest import mock

from room import roles, roomconfig, bridge, store, config, adapter, db, mcp

SOURCE = pathlib.Path(__file__).parents[1] / "roles.toml"


class RoleTable(unittest.TestCase):
    def setUp(self):
        self.text = SOURCE.read_text(encoding="utf-8")

    def rejects(self, old, new, words):
        with self.assertRaises(roles.RoleTableError) as caught:
            roles.validate(self.text.replace(old, new, 1))
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_stored_keys_seeds_and_derived_sets_preserve_authority(self):
        self.assertEqual(roles.ROLES, ("OC","ENG","DESK","QCA","REV","VAL","STEW","LEAD"))
        self.assertEqual(roles.with_behavior("warm_handoff"), ("OC","VAL","STEW"))
        self.assertEqual(set(roles.with_behavior("managed_by_manager")), {"ENG","DESK","QCA","REV","VAL","LEAD"})
        self.assertEqual(roles.with_behavior("manages_team"), ("LEAD",))
        self.assertEqual(roles.with_behavior("manages_seats"), ("OC","STEW"), "a LEAD's team seating is its own flag, never OC's")
        lead = roles.ROLE_TABLE["LEAD"]
        self.assertEqual((lead["role"], lead["name"], lead["skill"], lead["scope"]), ("Team Lead","LEAD","lead","arc"))
        self.assertIsNone(lead.get("max_holders"), "several leads are allowed")
        self.assertTrue(set(lead["behaviors"]).isdisjoint({"owner_tools","receives_escalations","commits","builds","routine_writes"}))
        self.assertEqual(set(roles.with_behavior("routine_writes")), {"ENG","QCA"})
        self.assertEqual(set(roles.with_behavior("excluded_from_surplus")), {"OC","DESK","STEW"})
        self.assertEqual(set(roles.with_behavior("closes_jake_asks")), {"OC","DESK","STEW"})
        self.assertEqual(roles.with_behavior("receives_escalations"), ("OC","STEW"))   # OC first: the "@OC" target; STEW is the Steward room's owner
        self.assertEqual(roles.with_behavior("validates"), ("VAL",))
        self.assertEqual(roles.with_behavior("stands_in_for_escalations"), ("DESK",))
        self.assertEqual(roles.ROLE_TABLE["DESK"]["scope"], "room", "second Desk remains gated until S2c")
        self.assertEqual({r: tuple(t["permissions"]) for r,t in roles.ROLE_TABLE.items()},
                         {r: ("use_disk","git_push") if r == "DESK" else ("use_disk",) if r in ("OC", "STEW") else ()
                          for r in roles.ROLES})
        self.assertEqual(roomconfig.default_limits()["OC"], {"seam":300000,"handoff":400000,"hard":500000})
        self.assertEqual(roomconfig.default_limits()["ENG"], {"seam":350000,"handoff":450000,"hard":550000})
        self.assertEqual(roomconfig.default_limits()["LEAD"], {"seam":300000,"handoff":400000,"hard":500000})

    def test_aliases_are_case_insensitive_and_preserve_keys(self):
        for spelling, key in [("OC","OC"),("ORCH","OC"),("Orchestrator","OC"),("ENGI","ENG"),
                              ("Engineer","ENG"),("REVW","REV"),("Reviewer","REV"),("QC_A","QCA"),
                              ("QC","QCA"),("QCAuditor","QCA"),("VALI","VAL"),("Validator","VAL"),("Desk","DESK"),("LEAD","LEAD"),("TeamLead","LEAD")]:
            for token in (spelling, spelling.lower(), spelling.swapcase()):
                self.assertEqual(roles.role_key(token), key)
                self.assertIsNotNone(roomconfig.ROLE_ADDRESS.fullmatch("@" + token))
        self.assertEqual(roles.role_key("unknown"), "unknown")
        chair = roomconfig.parse_chair("eng_cc9", {"vendor":"codex", "roles":["engi","ENG"]})
        self.assertEqual(chair.roles, ("ENG",))

    def test_every_alias_delivers_to_its_holder_and_keeps_event_addresses(self):
        cfg = roomconfig.RoomConfig(chairs={r.lower(): roomconfig.Chair("codex",roles=(r,)) for r in roles.ROLES})
        with mock.patch.object(roomconfig,"current",return_value=cfg):
            for token, key in roles.ROLE_ALIASES.items():
                for spelling in (token, token.lower(), token.swapcase()):
                    event = {"to":["@" + spelling], "arc":config.ROOM_ARC}
                    self.assertTrue(bridge._addressed_to(event, key.lower()), spelling)
                    self.assertFalse(bridge._addressed_to(event, "absent"), spelling)
                    self.assertEqual(event["to"], ["@" + spelling])

    def test_lowercase_selector_invalidates_the_same_revision_key(self):
        event = {"source":{"type":"room"}, "kind":"say", "arc":config.ROOM_ARC}
        for key in ("@OC","@ORCH","@orch","@OrCh","@Orchestrator"):
            keys = store.keys_of({**event,"to":[key]})
            self.assertIn(("mail_to",config.ROOM_ARC,"@OC"),keys,key)
        self.assertIn(("mail_to",config.ROOM_ARC,"revw"),store.keys_of({**event,"to":["revw"]}),
                      "bare seat IDs remain literal")

    def test_lowercase_orch_mail_wakes_after_idle_cache_is_primed(self):
        cfg = roomconfig.RoomConfig(chairs={"oc": roomconfig.Chair("codex", roles=("OC",))})
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(roomconfig, "current", return_value=cfg), \
                contextlib.closing(db.Log(pathlib.Path(tmp) / "room.db")) as log:
            events, calls = store.Store(), []
            waker = bridge.Waker(lambda chair, line: calls.append((chair, line)))
            self.assertIsNone(waker.pass_(events, log, "oc", config.ROOM_ARC, True, bridge.NO_CUTOFF))
            self.assertIn("oc", waker._checked)
            ev = db.record(log, events, frm="jake", to=["@orch"], kind="say", arc=config.ROOM_ARC, body="hello")
            self.assertEqual([e["id"] for e in bridge.unread(events, "oc", bridge.NO_CUTOFF)], [ev["id"]])
            waker.pass_(events, log, "oc", config.ROOM_ARC, True, bridge.NO_CUTOFF)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "oc")
            self.assertEqual(events.events[ev["id"]]["to"], ["@orch"])

    def test_bare_lowercase_role_spellings_remain_literal_without_registered_chairs(self):
        cfg = roomconfig.RoomConfig(chairs={})
        with mock.patch.object(roomconfig, "current", return_value=cfg):
            for address in ("oc", "revw"):
                self.assertEqual(mcp._addresses(address, "say"), [address])
                self.assertEqual(mcp.resolved([address]), {})

    def test_unregistered_uppercase_role_spellings_receive_the_selector_hint(self):
        cfg = roomconfig.RoomConfig(chairs={})
        with mock.patch.object(roomconfig, "current", return_value=cfg):
            for address in ("OC", "ORCH", "REVW"):
                with self.subTest(address=address), self.assertRaisesRegex(mcp.ToolError, "use @" + address):
                    mcp._addresses(address, "say")

    def test_registered_bare_role_spelling_stays_a_literal_seat_address(self):
        cfg = roomconfig.RoomConfig(chairs={"OC": roomconfig.Chair("codex", roles=("ENG",))})
        with mock.patch.object(roomconfig, "current", return_value=cfg):
            self.assertEqual(mcp._addresses("OC", "say"), ["OC"])
            self.assertEqual(mcp.resolved(["OC"]), {})

    def test_table_is_frozen_including_sequences(self):
        with self.assertRaises(TypeError):
            roles.ROLE_TABLE["ENG"]["name"] = "BROKEN"
        self.assertIsInstance(roles.ROLE_TABLE["ENG"]["aliases"], tuple)

    def test_flags_are_independent_of_cardinality_and_multi_role_membership(self):
        for flag in roles.BEHAVIORS:
            for key, row in roles.ROLE_TABLE.items():
                self.assertEqual(roles.has_behavior((key,), flag), flag in row["behaviors"], (key, flag))
            self.assertFalse(roles.has_behavior((), flag))
        self.assertTrue(roles.has_behavior(("engi", "Desk"), "builds"))
        self.assertTrue(roles.has_behavior(("engi", "Desk"), "commits"))
        self.assertFalse(roles.has_behavior(("engi", "Desk"), "receives_escalations"))
        with self.assertRaisesRegex(ValueError, "unknown role behavior"):
            roles.has_behavior(("ENG",), "unknown")
        multiple = {f"eng{i}": roomconfig.Chair("codex", roles=("ENG",)) for i in range(3)}
        roomconfig.check_one_holder(multiple)
        with mock.patch.object(roles, "ROLE_TABLE", {**roles.ROLE_TABLE, "ENG": {**roles.ROLE_TABLE["ENG"], "max_holders": 2}}):
            with self.assertRaisesRegex(roomconfig.RoomConfigError, "ENG.*2 ENG per arc"):
                roomconfig.check_one_holder(multiple)
            self.assertTrue(roles.has_behavior(("ENG",), "builds"))

    def test_holder_limits_follow_role_scope_while_desk_stays_room_wide(self):
        chairs = {"oc1": roomconfig.Chair("codex", roles=("OC",), arc="A"),
                  "oc2": roomconfig.Chair("codex", roles=("OC",), arc="B")}
        roomconfig.check_one_holder(chairs)
        chairs["oc3"] = roomconfig.Chair("codex", roles=("OC",), arc="A")
        with self.assertRaisesRegex(roomconfig.RoomConfigError, "OC on A"):
            roomconfig.check_one_holder(chairs)
        desks = {"desk1": roomconfig.Chair("codex", roles=("DESK",), arc="A"),
                 "desk2": roomconfig.Chair("codex", roles=("DESK",), arc="B")}
        with self.assertRaisesRegex(roomconfig.RoomConfigError, "DESK.*per room"):
            roomconfig.check_one_holder(desks)
        with mock.patch.object(roles, "ROLE_TABLE", {**roles.ROLE_TABLE, "DESK": {**roles.ROLE_TABLE["DESK"], "scope": "arc"}}):
            roomconfig.check_one_holder(desks)
            self.assertEqual(bridge.role_arc("Desk", "A"), "A")

    def test_invalid_document_shapes_raise_named_loader_errors(self):
        for text, word in [("[roles", "parse"), ('fallback_role = []', "fallback_role"),
                           ('fallback_role = "ENG"\ndisplay = 3', "display"),
                           ('fallback_role = "ENG"\nroles = []\n[display]\nformat = "{NAME}"', "roles")]:
            with self.subTest(text=text), self.assertRaisesRegex(roles.RoleTableError, word):
                roles.validate(text)

    def test_unknown_headers_fields_and_flag_are_refused_by_name(self):
        self.rejects("[roles.ENG]", "[roles.BAD]", ["BAD"])
        self.rejects('name = "ENGI"', 'name = "ENGI"\nunknown = 1', ["ENG","unknown"])
        self.rejects('"builds"', '"unknown_flag"', ["ENG","unknown_flag"])

    def test_alias_collisions_across_roles_refuse_both_owners(self):
        self.rejects('aliases = ["ENG", "Engineer"]', 'aliases = ["OC"]', ["OC","ENG"])
        roles.validate(self.text)  # own key/name/alias overlaps are valid

    def test_names_skills_and_permissions_refuse_invalid_values(self):
        for name in ("a","ENG1","TOOLONGGG","A-B"):
            self.rejects('name = "ENGI"', 'name = "' + name + '"', ["ENG","name"])
        for skill in ("../bad","SKILL.md",""):
            self.rejects('skill = "engineer"', 'skill = "' + skill + '"', ["ENG","skill"])
        self.rejects('permissions = ["use_disk", "git_push"]',
                     'permissions = ["root"]', ["DESK","root"])
        table = roles.validate(self.text.replace('permissions = ["use_disk"]',
                                                'permissions = ["readonly_shell","full_shell"]',1))
        self.assertEqual(table.rows["OC"]["permissions"], ())

    def test_limits_cardinality_order_display_and_targets_are_validated(self):
        for old,new,words in [
            ("limits = [300000, 400000, 500000]", "limits = [500000, 400000, 500000]", ["OC","limits"]),
            ("max_holders = 1", "max_holders = true", ["OC","max_holders"]),
            ('scope = "arc"', 'scope = "bad"', ["OC","scope"]),
            ("order = 3", "order = 1", ["OC","ENG","order"]),
            ('format = "{NAME}{n} [{LAB}]"', 'format = "{BAD}"', ["display","format"]),
            ('fallback_role = "ENG"', 'fallback_role = "BAD"', ["fallback_role"]),
            ('"builds"', '"builds", "receives_escalations"', ["receives_escalations","OC","ENG"]),
            ('"receives_escalations", ', '', ["receives_escalations"])
        ]:
            self.rejects(old,new,words)

    def test_room_toml_refuses_table_owned_fields(self):
        for field,value in [("name",'"Engineer"'),("purpose",'"Build"'),("skill",'"engineer"'),
                            ("permissions","[]"),("behaviors","[]"),("role",'"Engineer"'),("aliases","[]")]:
            with self.assertRaisesRegex(roomconfig.RoomConfigError, "roles.toml"):
                roomconfig.parse('[chairs.a]\nvendor = "codex"\n[roles.ENG]\n' + field + " = " + value)

    def test_ignition_names_the_primary_roles_explicit_skill(self):
        line = adapter.ignition("eng_cc1",config.ROOM_ARC,("ENG","DESK"),"C:/projects/sample/tsar","tsar")
        self.assertIn("Read your role's posture card: ",line)
        self.assertIn("/room/postures/engineer.md.",line)
        self.assertNotIn("posture skill",line)
        self.assertNotIn("repodesk",line)
        self.assertNotIn("assignment", line, "only a LEAD's ignition carries the first-action clause")

    def test_lead_ignition_names_its_card_and_its_first_action(self):
        line = adapter.ignition("lead", config.ROOM_ARC, ("LEAD",), "C:/projects/sample/tsar", "tsar")
        self.assertIn("Read your role's posture card: ", line)
        self.assertIn("/room/postures/lead.md.", line)
        self.assertNotIn("posture skill", line)
        self.assertIn("first operational action is to ask @OC for your assignment", line)
        self.assertTrue(line.endswith("do no other work before it."))
        self.assertIn("You do not hold DESK", line)

    def test_a_lead_seat_resolves_to_the_claude_fallback_and_is_not_an_owner(self):
        cfg = roomconfig.parse('[chairs.lead]\nvendor = "claude"\nroles = ["LEAD"]\n[roles.LEAD]\nnew_seat = {vendor = "claude"}\n')
        self.assertEqual(cfg.model_of("lead"), "claude-opus-5-5[1m]")
        self.assertEqual(cfg.role_seats["LEAD"], {"vendor": "claude"})
        self.assertEqual(cfg.holders("LEAD"), ("lead",))
        self.assertEqual(cfg.holders("TeamLead"), ("lead",))
        self.assertFalse(roles.is_owner(("LEAD",)))
        self.assertFalse(roles.has_behavior(("LEAD",), "manages_seats"))
        self.assertEqual(roomconfig.id_label("lead", cfg), "LEAD [CC]")


if __name__ == "__main__":
    unittest.main()
