"""P37-28b: STEW, the Steward room's owner role. OC's holders() answer is the arc's owner seat, so the "@OC" selector and every
owner gate reach a STEW holder; the table keeps one escalation role other than STEW and one owner role per arc."""
import pathlib
import unittest
from unittest import mock

from room import roles, roomconfig, steward

ARC = "steward"


def cfg(**chairs):
    return roomconfig.RoomConfig(chairs={n: roomconfig.Chair("codex", roles=r, arc=ARC) for n, r in chairs.items()})


class Table(unittest.TestCase):
    text = pathlib.Path(roles.__file__).with_name("roles.toml").read_text(encoding="utf-8-sig")

    def test_stew_is_a_seventh_role_and_an_owner_that_names_the_escalation_flag_beside_oc(self):
        self.assertEqual(roles.ROLES[6], "STEW")        # the seventh: roles are only ever appended (LEAD is the eighth)
        self.assertEqual(roles.OWNER_ROLES, ("OC", "STEW"))
        self.assertEqual(roles.with_behavior("receives_escalations"), ("OC", "STEW"))   # OC first: the "@OC" target
        self.assertEqual(roles.with_behavior("validates"), ("VAL",))
        self.assertEqual(roles.with_behavior("stands_in_for_escalations"), ("DESK",))
        for flag in ("reads_secrets_openly", "no_direct_config_edit"):
            self.assertNotIn("STEW", roles.with_behavior(flag), flag)
        self.assertTrue(roles.is_owner(["STEW"]) and roles.is_owner(["Orchestrator"]) and not roles.is_owner(["ENG", "DESK"]))
        self.assertEqual((roles.role_key("steward"), roles.role_key("STEW")), ("STEW", "STEW"))

    def test_stew_may_not_carry_the_other_target_flags(self):
        for flag in ("validates", "stands_in_for_escalations"):
            with self.subTest(flag=flag):
                text = self.text.replace('behaviors = ["receives_escalations", "owns_conversation"',
                                         f'behaviors = ["{flag}", "receives_escalations", "owns_conversation"', 1)
                self.assertNotEqual(text, self.text)
                with self.assertRaises(roles.RoleTableError) as caught:
                    roles.validate(text)
                self.assertIn("STEW", str(caught.exception))

    def test_a_second_non_stew_escalation_role_is_still_refused(self):
        text = self.text.replace('behaviors = ["builds"', 'behaviors = ["receives_escalations", "builds"', 1)
        with self.assertRaises(roles.RoleTableError) as caught:
            roles.validate(text)
        self.assertIn("receives_escalations", str(caught.exception))


class Owner(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(steward, "is_steward_room", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_oc_holders_are_the_arcs_owner_seat_whichever_role_it_holds(self):
        c = cfg(stew=("STEW",), val=("VAL",))
        self.assertEqual((c.holders("OC", ARC), c.holders("STEW", ARC), c.holders("VAL", ARC)), (("stew",), ("stew",), ("val",)))
        o = cfg(oc=("OC",))
        self.assertEqual((o.holders("OC", ARC), o.holders("STEW", ARC)), (("oc",), ()))

    def test_oc_before_the_flip_still_answers_oc(self):
        self.assertEqual(cfg(stew=("OC",)).holders("OC", ARC), ("stew",))

    def test_an_arc_has_one_owner_role_and_stew_lives_in_the_steward_room_only(self):
        with self.assertRaises(roomconfig.RoomConfigError) as caught:
            roomconfig.check_one_holder(cfg(oc=("OC",), stew=("STEW",)).chairs)
        self.assertIn("one owner", str(caught.exception))
        with self.assertRaises(roomconfig.RoomConfigError):
            roomconfig.check_one_holder(cfg(stew=("STEW",), other=("STEW",)).chairs)
        roomconfig.check_one_holder(cfg(stew=("STEW",)).chairs)
        with mock.patch.object(steward, "is_steward_room", return_value=False):
            with self.assertRaises(roomconfig.RoomConfigError) as caught:
                roomconfig.check_one_holder(cfg(stew=("STEW",)).chairs)
            self.assertIn("Steward room", str(caught.exception))

    def test_the_stew_label_stays_stew_and_it_launches_with_chrome_through_its_inherent_browser(self):
        c = cfg(stew=("STEW",))
        self.assertEqual(roomconfig.id_label("stew", c), "Stew")
        self.assertTrue(c.chrome_of("stew"))
        self.assertEqual(c.permissions_of("stew"), tuple(roomconfig.PERMISSIONS))

    def test_the_at_oc_selector_reaches_stew_in_the_steward_room(self):
        from room import bridge
        c = cfg(stew=("STEW",))
        with mock.patch.object(roomconfig, "current", return_value=c):
            self.assertTrue(bridge._addressed_to({"to": ["@OC"], "arc": ARC}, "stew"))
            self.assertTrue(bridge._addressed_to({"to": ["@STEW"], "arc": ARC}, "stew"))
            self.assertFalse(bridge._addressed_to({"to": ["@DESK"], "arc": ARC}, "stew"))


if __name__ == "__main__":
    unittest.main()
