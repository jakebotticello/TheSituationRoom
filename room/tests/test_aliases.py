"""oc#185 and oc#200 (owner room:131641, 131966, 157517): a seat's label (ENG_cc1) is a second name for its chair id (eng_cc1),
derived from the id by one function and resolved by one function, with no alias map; and the role QC is QCA with `QC` still
read inbound.

    python -m unittest room.tests.test_aliases
"""
import unittest
from unittest import mock

from room import bridge, roomconfig, config as room_config
from room.roomconfig import RoomConfigError


def config(**chairs):
    """A RoomConfig of {id: roles} Claude chairs."""
    return roomconfig.RoomConfig(chairs={n: roomconfig.parse_chair(n, {"vendor": "claude", "roles": r}) for n, r in chairs.items()})


class Labels(unittest.TestCase):
    def setUp(self):
        self.cfg = config(eng_cc1=["ENG"], eng_cc2=["ENG"], oc=["OC"], cc5=["ENG"])
        patch = mock.patch.object(roomconfig, "current", return_value=self.cfg)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_label_resolves_to_its_chair_and_anything_else_is_itself(self):
        for address, want in (("ENG_cc1", "eng_cc1"), ("OC_cc", "oc"), ("eng_cc1", "eng_cc1"), ("ENG_cc9", "ENG_cc9"),
                              ("@ENG", "@ENG"), ("jake", "jake"), (None, None)):
            self.assertEqual(roomconfig.resolve_address(address), want, address)

    def test_an_old_id_is_just_an_id_with_no_label_and_no_alias(self):
        self.assertEqual((roomconfig.resolve_address("cc5"), roomconfig.resolve_address("ENG_cc5")), ("cc5", "ENG_cc5"))
        self.assertEqual((roomconfig.labels_of("cc5"), roomconfig.address_names("cc5")),
                         ((), frozenset({"cc5@" + room_config.ROOM_TAG})))
        self.assertFalse(hasattr(roomconfig, "ALIASES_PATH"), "no alias file survives (oc#200)")

    def test_a_label_reaches_its_chair_and_only_that_chair(self):
        ev = {"to": ["ENG_cc1"], "arc": "HARNESS_tsar"}
        self.assertTrue(bridge._addressed_to(ev, "eng_cc1"))
        self.assertFalse(bridge._addressed_to(ev, "eng_cc2"))
        self.assertTrue(bridge._addressed_to({"to": ["eng_cc1"]}, "eng_cc1"), "the id stays valid")

    def test_the_wake_addresses_carry_the_label_and_the_held_roles(self):
        self.assertEqual(bridge.mail_addresses("eng_cc1", self.cfg),
                         ("eng_cc1", "ENG_cc1", "eng_cc1@" + room_config.ROOM_TAG,
                          "ENG_cc1@" + room_config.ROOM_TAG, "@ENG", "@ENGI", "@ENGINEER"))


class AddressNames(unittest.TestCase):
    """oc#175: a reader scanning many events asks roomconfig.address_names(chair) ONCE, and the set agrees with
    resolve_address for every address."""

    def setUp(self):
        self.cfg = config(eng_cc1=["ENG"], eng_cc2=["ENG"], oc=["OC"], cc5=["ENG"])
        patch = mock.patch.object(roomconfig, "current", return_value=self.cfg)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_set_is_what_resolve_address_sends_to_the_chair_for_every_address(self):
        addresses = ["ENG_cc1", "ENG_cc2", "OC_cc", "ENG_cc5", "cc5", "eng_cc1", "jake", "@ENG", "nobody"]
        for chair in ("eng_cc1", "eng_cc2", "oc", "cc5", "nobody"):
            with self.subTest(chair=chair):
                names = roomconfig.address_names(chair)
                for address in addresses:
                    if address == chair:
                        continue                        # the chair's own id is _addressed_to's literal fast path, not the set's
                    self.assertEqual(address in names, roomconfig.resolve_address(address) == chair, f"{address} -> {chair}")

    def test_addressed_to_agrees_with_and_without_the_set(self):
        for to in (["ENG_cc1"], ["OC_cc"], ["eng_cc2"], ["jake", "OC_cc"], ["@ENG"], ["x", "cc5"], []):
            for chair in ("eng_cc1", "eng_cc2", "oc", "cc5"):
                ev = {"to": to, "arc": "HARNESS_tsar"}
                self.assertEqual(bridge._addressed_to(ev, chair), bridge._addressed_to(ev, chair, roomconfig.address_names(chair)),
                                 f"{to} -> {chair}")


class OcLabelFollowsVendor(unittest.TestCase):
    """oc#247 (REV room:275553, 276385): bare `oc` shows its seat's vendor, keeps `OC_cc` as an inbound alias only while it is
    in the registry, and the durable id never changes."""
    ADDRESSES = ("OC_cc", "OC_cx", "oc", "oc_cc", "oc_cx", "jake", "@OC")

    def seats(self, **vendors):
        cfg = roomconfig.RoomConfig(chairs={n: roomconfig.parse_chair(n, {"vendor": v, "roles": ["OC"]}) for n, v in vendors.items()})
        patch = mock.patch.object(roomconfig, "current", return_value=cfg)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_codex_oc_is_oc_cx_and_still_answers_to_oc_cc(self):
        self.seats(oc="codex")
        self.assertEqual((roomconfig.id_label("oc"), roomconfig.labels_of("oc")), ("OC_cx", ("OC_cx", "OC_cc")))
        self.assertEqual([roomconfig.resolve_address(a) for a in ("OC_cx", "OC_cc", "oc")], ["oc", "oc", "oc"])

    def test_a_claude_oc_is_oc_cc_and_never_answers_to_oc_cx(self):
        self.seats(oc="claude")
        self.assertEqual((roomconfig.id_label("oc"), roomconfig.labels_of("oc")), ("OC_cc", ("OC_cc",)))
        self.assertEqual((roomconfig.resolve_address("OC_cc"), roomconfig.resolve_address("OC_cx")), ("oc", "OC_cx"))

    def test_an_oc_the_registry_does_not_hold_keeps_the_grandfathered_label(self):
        self.seats(eng_cc1="claude")
        self.assertEqual((roomconfig.id_label("oc"), roomconfig.labels_of("oc"), roomconfig.resolve_address("OC_cc")),
                         ("OC_cc", ("OC_cc",), "OC_cc"))

    def test_with_no_bare_oc_a_real_oc_seat_resolves_through_its_own_label(self):
        self.seats(oc_cx="codex")
        self.assertEqual((roomconfig.resolve_address("OC_cx"), roomconfig.resolve_address("OC_cc")), ("oc_cx", "OC_cc"))

    def test_address_names_agrees_with_resolve_address_for_both_vendors(self):
        for vendor in ("codex", "claude"):
            self.seats(oc=vendor, eng_cc1="claude")
            for chair in ("oc", "eng_cc1"):
                names = roomconfig.address_names(chair)
                for address in self.ADDRESSES:
                    if address != chair:
                        self.assertEqual(address in names, roomconfig.resolve_address(address) == chair, f"{vendor} {address} -> {chair}")

    def test_mail_to_either_label_reaches_a_codex_oc_and_the_wake_addresses_carry_both(self):
        self.seats(oc="codex")
        for to in ("OC_cx", "OC_cc"):
            self.assertTrue(bridge._addressed_to({"to": [to], "arc": "HARNESS_tsar"}, "oc"), to)
        self.assertEqual(bridge.mail_addresses("oc", roomconfig.current()),
                         ("oc", "OC_cx", "OC_cc", "oc@" + room_config.ROOM_TAG,
                          "OC_cx@" + room_config.ROOM_TAG, "OC_cc@" + room_config.ROOM_TAG,
                          "@OC", "@ORCH", "@ORCHESTRATOR"))


class RenamedOc(unittest.TestCase):
    """P45-13: a non-tsar room's OC seated as `orch` (a New Room's seed, or a hand rename) is still reached by what named bare `oc`;
    tsar's own `orch`, the Steward's and a room that still holds `oc` are unchanged."""
    OLD = ("oc", "OC_cc", "OC_cx", "oc@" + room_config.ROOM_TAG, "OC_cc@" + room_config.ROOM_TAG)

    def seats(self, project="website", steward=False, **chairs):
        cfg = roomconfig.RoomConfig(chairs={n: roomconfig.parse_chair(n, {"vendor": "claude", "roles": r}) for n, r in chairs.items()})
        for patch in (mock.patch.object(roomconfig, "current", return_value=cfg),
                      mock.patch.object(room_config, "PROJECT", project),
                      mock.patch("room.steward.is_steward_room", return_value=steward)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_every_old_oc_spelling_reaches_the_orch_of_another_room(self):
        self.seats(orch=["OC"], eng=["ENG"])
        for address in self.OLD:
            self.assertEqual(roomconfig.resolve_address(address), "orch", address)
            self.assertIn(address, roomconfig.address_names("orch"), address)
            self.assertTrue(bridge._addressed_to({"to": [address]}, "orch"), address)
        self.assertEqual((roomconfig.resolve_address("ORCH"), roomconfig.resolve_address("ORCH [CC]")), ("orch", "orch"))

    def test_tsars_own_orch_does_not_answer_to_oc(self):
        self.seats(project="tsar", orch=["OC"])
        for address in ("oc", "OC_cc", "OC_cx"):
            self.assertEqual(roomconfig.resolve_address(address), address, address)

    def test_a_room_that_still_holds_oc_is_unchanged(self):
        self.seats(oc=["OC"], orch2=["ENG"])
        self.assertEqual((roomconfig.labels_of("oc"), roomconfig.resolve_address("OC_cc")), (("OC_cc",), "oc"))
        self.assertNotIn("oc", roomconfig.labels_of("orch2"))

    def test_the_steward_room_and_a_non_oc_orch_are_unchanged(self):
        self.seats(steward=True, orch=["OC"])
        self.assertNotIn("oc", roomconfig.labels_of("orch"))
        self.seats(orch=["ENG"])
        self.assertNotIn("oc", roomconfig.labels_of("orch"))


class StewLabel(unittest.TestCase):
    """orch#181 (owner room:682519): in the Steward room the chair `oc` is Stew; the id and the old spellings stay, and no other room's OC changes."""
    def seats(self, steward):
        cfg = roomconfig.RoomConfig(chairs={"oc": roomconfig.parse_chair("oc", {"vendor": "codex", "roles": ["OC"]})})
        for patch in (mock.patch.object(roomconfig, "current", return_value=cfg),
                      mock.patch("room.steward.is_steward_room", return_value=steward)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_in_the_steward_room_stew_and_every_old_spelling_reach_oc(self):
        self.seats(True)
        self.assertEqual(roomconfig.id_label("oc"), "Stew")
        for address in ("Stew", "stew", "stew@" + room_config.ROOM_TAG, "oc@" + room_config.ROOM_TAG, "OC_cx", "OC_cc", "oc"):
            self.assertEqual(roomconfig.resolve_address(address), "oc", address)
            self.assertTrue(address in roomconfig.address_names("oc") or address == "oc", address)

    def test_in_any_other_room_stew_is_nobody_and_oc_keeps_its_label(self):
        self.seats(False)
        self.assertEqual(roomconfig.id_label("oc"), "OC_cx")
        for address in ("Stew", "stew", "stew@" + room_config.ROOM_TAG):
            self.assertNotEqual(roomconfig.resolve_address(address), "oc", address)

    def test_stew_is_not_a_guest_name_and_is_not_a_reserved_word(self):
        from room import guests
        self.assertIn("stew", guests.NOT_GUESTS)
        self.assertNotIn("stew", roomconfig.RESERVED)


class QualifiedLabels(unittest.TestCase):
    setUp = Labels.setUp

    def test_own_qualified_aliases_resolve_and_agree_with_wake_addresses(self):
        for name in ("eng_cc1", "ENG_cc1", "oc", "OC_cc", "cc5"):
            address = name + "@" + room_config.ROOM_TAG
            chair = roomconfig.resolve_address(name)
            self.assertEqual(roomconfig.resolve_address(address), chair)
            self.assertIn(address, roomconfig.address_names(chair))
            self.assertIn(address, bridge.mail_addresses(chair, self.cfg))
            self.assertTrue(bridge._addressed_to({"to": [address]}, chair))
        self.assertEqual(roomconfig.address_names("unknown"), frozenset())

    def test_foreign_malformed_and_qualified_selector_addresses_refuse(self):
        for address in ("eng_cc1@other", "eng_cc1@", "@ENG@" + room_config.ROOM_TAG,
                        "@unknown@" + room_config.ROOM_TAG, "eng_cc1@@" + room_config.ROOM_TAG,
                        "eng_cc1.prev@" + room_config.ROOM_TAG, "eng_cc1@HARNESS_TSAR", "eng_cc1 @harness_tsar"):
            with self.subTest(address=address), self.assertRaises(RoomConfigError):
                roomconfig.resolve_address(address)
        self.assertEqual(roomconfig.resolve_address("@ENG"), "@ENG")


class QcIsQca(unittest.TestCase):
    def test_the_old_role_name_is_read_everywhere_and_the_key_is_qca(self):
        self.assertEqual((roomconfig.role_key("QC"), roomconfig.role_key("QCA"), roomconfig.role_key("ENG")),
                         ("QCA", "QCA", "ENG"))
        self.assertIn("QCA", roomconfig.ROLES)
        self.assertNotIn("QC", roomconfig.ROLES)
        for address in ("@QC", "@QCA"):
            self.assertTrue(roomconfig.ROLE_ADDRESS.fullmatch(address), address)
        for longer in ("@OCX", "@QCAB", "@VAL2", "@ENG_cc1", "@OC-1"):      # cxqc#8: a role is the whole token
            self.assertIsNone(roomconfig.ROLE_ADDRESS.fullmatch(longer), longer)

    def test_a_chair_holding_qc_holds_qca_and_either_address_finds_it(self):
        chair = roomconfig.parse_chair("occ", {"vendor": "claude", "roles": ["QC", "ENG"]})
        self.assertEqual(chair.roles, ("QCA", "ENG"))
        cfg = roomconfig.RoomConfig(chairs={"occ": chair})
        self.assertEqual((cfg.holders("QC"), cfg.holders("QCA")), (("occ",), ("occ",)))

    def test_mail_to_either_role_address_reaches_the_qca_holder_and_nobody_else(self):
        """cxs2's acceptance (room:134714): a message to @QCA, and to the old @QC, reaches the right seat."""
        cfg = roomconfig.RoomConfig(chairs={"occ": roomconfig.parse_chair("occ", {"vendor": "claude", "roles": ["QC"]}),
                                            "cc1": roomconfig.parse_chair("cc1", {"vendor": "claude", "roles": ["ENG"]})})
        with mock.patch.object(roomconfig, "current", return_value=cfg):
            for address in ("@QCA", "@QC"):
                ev = {"to": [address], "arc": "HARNESS_tsar"}
                self.assertEqual((bridge._addressed_to(ev, "occ"), bridge._addressed_to(ev, "cc1")), (True, False), address)

    def test_a_roles_table_named_qc_is_read_as_qca(self):
        role_models, _, shown = roomconfig._roles({"QC": {"color": "#123abc", "models": {"claude": "claude-opus-5-5"}}})
        self.assertEqual((list(role_models), shown), (["QCA"], {"QCA": {"color": "#123abc"}}))

    def test_a_word_that_is_neither_still_is_not_a_role(self):
        with self.assertRaisesRegex(RoomConfigError, "not a role"):
            roomconfig.parse_chair("occ", {"vendor": "claude", "roles": ["QCX"]})


if __name__ == "__main__":
    unittest.main()
