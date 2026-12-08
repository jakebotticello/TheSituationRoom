"""P46-3: room/roster_seed.py. A new room's seats are the OC plus the form's roster, each on its role defaults and judged by the
seat registry's own checks; check() is the one judgement, shared by write and load; the room's first boot reads the file, seeds the
registry once, never reseeds it, and a bad file stops the boot by name.

    python -m unittest room.tests.test_roster_seed
"""
import dataclasses
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import __main__ as daemon
from room import config, jsonstore, roomconfig, roster_seed
from room.roomconfig import RoomConfigError

TOML = pathlib.Path(roomconfig.__file__).parent / "room.toml"
_FULL = mock.patch.object(config, "CODEX_PIN", {"exe": "C:/codex/codex.exe"})      # full review mode (P49-8): a default Codex build is pinned


def setUpModule():
    _FULL.start()


def tearDownModule():
    _FULL.stop()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.project = self.tmp / "dune"
        self.home = self.tmp / "home"
        self.project.mkdir()
        self.home.mkdir()
        self.seats = self.tmp / "state" / "seats.json"
        self.seats.parent.mkdir()
        for name, value in (("PROJECT", "dune"), ("PROJECT_DIR", self.project), ("ROOM_HOME", self.home), ("BRIDGE_ENABLED", config.BRIDGE_ENABLED),
                            ("ROLE_LIMITS", self.tmp / "state" / "role_limits.json")):
            self.addCleanup(setattr, config, name, getattr(config, name))
            setattr(config, name, value)
        self.addCleanup(roomconfig.freeze, roomconfig.current())
        self.cfg = roomconfig.load(str(TOML))

    def build(self, roster=roster_seed.DEFAULT_ROSTER):
        return roster_seed.build(str(self.project), roster, self.cfg)

    def write(self, chairs):
        return roster_seed.write(self.home, chairs, str(self.project), self.cfg)

    def load(self):
        return roster_seed.load(self.home, str(self.project), self.cfg)

    def put(self, rows):
        """A file as a hand or another program might leave it: rows straight in, no check() before it."""
        (self.home / roster_seed.SEED_FILE).write_text(json.dumps({"chairs": rows}), encoding="utf-8")

    def rows(self, roster=roster_seed.DEFAULT_ROSTER):
        return {n: roomconfig.chair_row(c) for n, c in self.build(roster).items()}

    def boot(self):
        """What the daemon does at start: load_config reads the room's seed, then load_seats seeds or reads the registry."""
        cfg, _ = daemon.load_seats(daemon.load_config(str(TOML)), self.seats)
        return cfg


class Build(Base):
    def test_the_default_roster_is_the_oc_and_four_seats_on_their_role_defaults(self):
        chairs = self.build()
        self.assertEqual(list(chairs), ["orch", "desk", "revw", "vali", "qc_a"])
        orch, desk, revw, vali, qca = (chairs[n] for n in chairs)
        self.assertEqual((orch.vendor, orch.roles, orch.workspace, orch.remote_control), ("claude", ("OC",), str(self.project), True))
        self.assertEqual((desk.roles, desk.workspace, desk.permissions), (("DESK",), str(self.project), ()))      # the project tree; no grant unless the form asks
        self.assertNotEqual(revw.vendor, orch.vendor)                                     # the reviewer is on the other vendor
        for seat in (revw, vali, qca):
            self.assertIsNone(seat.workspace)                                             # its own folder
        roster_seed.check(chairs, str(self.project), self.cfg)

    def test_with_no_default_codex_build_the_reviewer_is_claude_on_another_underlying_model(self):
        """P49-8: LIMITED review. The OC runs the claude fallback (opus-5-5[1m]); REV runs config.DRIFT_MODELS's sonnet, and the seed is a roster
        the registry accepts. A pinned build (the module default) keeps the REV on the other vendor."""
        with mock.patch.object(config, "CODEX_PIN", {}):
            chairs = self.build()
            self.assertEqual((chairs["revw"].vendor, chairs["revw"].models), ("claude", {"claude": config.DRIFT_MODELS["claude"]}))
            self.assertNotEqual(dataclasses.replace(self.cfg, chairs=chairs).model_of("revw"), dataclasses.replace(self.cfg, chairs=chairs).model_of("orch"))
            roster_seed.check(chairs, str(self.project), self.cfg)
        self.assertEqual(self.build()["revw"].vendor, "codex")

    def test_a_single_vendor_machine_seats_every_role_on_that_vendor_and_both_or_no_key_is_the_default_team(self):
        """The public distro's vendors setting: one selected vendor is every seat's vendor, the REV included (limited, another underlying model);
        the OC's vendor is the same selection when the form names none (the ordinary Create path), and an explicit oc_vendor is kept."""
        default = {n: c.vendor for n, c in self.build().items()}
        for vendors in ("both", None):
            with mock.patch.object(config, "VENDORS", vendors):
                self.assertEqual({n: c.vendor for n, c in self.build().items()}, default)
        for vendor in ("claude", "codex"):
            with self.subTest(vendor=vendor), mock.patch.object(config, "VENDORS", vendor):
                chairs = roster_seed.build(str(self.project), roster_seed.DEFAULT_ROSTER, self.cfg)         # no oc_vendor: the ordinary form's call
                self.assertEqual({c.vendor for c in chairs.values()}, {vendor})
                self.assertEqual(chairs["orch"].remote_control, vendor == "claude")
                self.assertNotEqual(*(dataclasses.replace(self.cfg, chairs=chairs).model_of(n) for n in ("orch", "revw")))
                roster_seed.check(chairs, str(self.project), self.cfg)

    def test_a_role_the_form_drops_is_absent_and_an_eng_is_only_on_request(self):
        self.assertEqual(list(self.build(("DESK",))), ["orch", "desk"])
        self.assertEqual(list(self.build(("desk", "eng", "ENG"))), ["orch", "desk", "engi", "engi2"])        # an alias or a repeat is read as a role

    def test_an_oc_a_steward_an_unknown_role_or_a_bad_shape_is_refused_by_name(self):
        for bad in (("OC",), ("STEW",), ("NOPE",)):
            with self.subTest(roster=bad), self.assertRaisesRegex(RoomConfigError, "not a seat the form may add"):
                self.build(bad)
        for bad in ("DESK", 5, None, [5]):
            with self.subTest(shape=bad), self.assertRaisesRegex(RoomConfigError, "roster"):
                self.build(bad)
        with self.assertRaisesRegex(RoomConfigError, "absolute"):
            roster_seed.build("dune", ("DESK",), self.cfg)


class OcVendor(Base):
    """The friends preview: the one OC's vendor. Absent or claude is today's seed, byte for byte; codex resolves vendor and Remote Control together."""

    def test_a_claude_oc_and_the_default_are_the_same_seed_row_for_row(self):
        explicit = roster_seed.build(str(self.project), roster_seed.DEFAULT_ROSTER, self.cfg, (), "claude")
        self.assertEqual({n: roomconfig.chair_row(c) for n, c in explicit.items()}, self.rows())
        self.assertIs(explicit["orch"].remote_control, True)

    def test_a_codex_oc_is_on_codex_with_no_remote_control_and_the_seed_writes_and_reads_back(self):
        chairs = roster_seed.build(str(self.project), (), self.cfg, (), "codex")
        self.assertEqual(list(chairs), ["orch"])
        self.assertEqual((chairs["orch"].vendor, chairs["orch"].roles, chairs["orch"].remote_control, chairs["orch"].workspace),
                         ("codex", ("OC",), False, str(self.project)))
        roster_seed.check(chairs, str(self.project), self.cfg)
        self.write(chairs)
        self.assertEqual(self.load()["orch"].vendor, "codex")
        self.assertIs(self.load()["orch"].remote_control, False)

    def test_a_codex_oc_with_the_default_team_puts_the_reviewer_on_the_other_vendor(self):
        chairs = roster_seed.build(str(self.project), roster_seed.DEFAULT_ROSTER, self.cfg, (), "codex")
        self.assertEqual((chairs["orch"].vendor, chairs["revw"].vendor), ("codex", "claude"))
        roster_seed.check(chairs, str(self.project), self.cfg)

    def test_only_claude_or_codex_exactly_is_taken(self):
        for bad in ("", "Claude", " codex", "gemini", 3, ["codex"], b"claude", True):       # None is not here: it is the default, the machine's selected vendor or Claude
            with self.subTest(oc_vendor=bad), self.assertRaisesRegex(RoomConfigError, "oc_vendor"):
                roster_seed.build(str(self.project), (), self.cfg, (), bad)


class Grants(Base):
    """The owner D2 (room:1004957): the new room's DESK may carry exactly the Configs and Delete grants, and nothing else, on no other seat."""

    def test_omitted_and_empty_grants_leave_the_desk_on_its_role_defaults(self):
        for grants in ((), []):
            with self.subTest(grants=grants):
                self.assertEqual(roster_seed.build(str(self.project), ("DESK",), self.cfg, grants)["desk"].permissions, ())
        self.assertEqual(self.build(("DESK",))["desk"].permissions, ())

    def test_selected_grants_land_on_the_desk_alone_in_one_order_and_read_back(self):
        for asked, held in ((["configs"], ("configs",)), (["delete"], ("delete",)), (["delete", "configs"], ("configs", "delete"))):
            with self.subTest(asked=asked):
                chairs = roster_seed.build(str(self.project), ("DESK", "REV", "VAL"), self.cfg, asked)
                self.assertEqual(chairs["desk"].permissions, held)
                self.assertTrue(all(c.permissions == () for n, c in chairs.items() if n != "desk"))
                self.write(chairs)
                self.assertEqual(self.load(), chairs)

    def test_a_bad_grant_is_refused_by_name_in_build(self):
        for bad in ("configs", None, 5, [5], ["use_disk"], ["git_push"], ["browser"], ["configs", "configs"], ["Delete"], [["delete"]]):
            with self.subTest(grants=bad), self.assertRaisesRegex(RoomConfigError, "desk_grants"):
                roster_seed.build(str(self.project), ("DESK",), self.cfg, bad)

    def test_a_grant_with_no_desk_in_the_roster_is_refused_by_name(self):
        for roster in ((), ("REV", "VAL"), ("ENG",)):
            with self.subTest(roster=roster), self.assertRaisesRegex(RoomConfigError, "desk_grants.*no DESK"):
                roster_seed.build(str(self.project), roster, self.cfg, ["delete"])
        self.assertEqual(list(roster_seed.build(str(self.project), ("REV",), self.cfg, [])), ["orch", "revw"])      # an empty list needs no DESK

    def test_check_refuses_a_grant_on_a_non_desk_or_beyond_the_two_and_passes_the_two_on_the_desk(self):
        chairs = self.build(("DESK", "REV", "ENG"))
        for seat in ("orch", "revw", "engi"):
            with self.subTest(seat=seat):
                bad = {**chairs, seat: dataclasses.replace(chairs[seat], permissions=("delete",))}
                with self.assertRaisesRegex(RoomConfigError, f"{seat}: delete is the DESK's grant only"):
                    roster_seed.check(bad, str(self.project), self.cfg)
        for held in (("use_disk",), ("configs", "browser"), ("delete", "delete")):
            with self.subTest(held=held), self.assertRaisesRegex(RoomConfigError, "desk: permissions is the owner's"):
                roster_seed.check({**chairs, "desk": dataclasses.replace(chairs["desk"], permissions=held)}, str(self.project), self.cfg)
        roster_seed.check({**chairs, "desk": dataclasses.replace(chairs["desk"], permissions=("configs", "delete"))}, str(self.project), self.cfg)

    def test_a_file_with_a_grant_on_another_seat_stops_the_load(self):
        rows = self.rows(("DESK", "REV"))
        self.put({**rows, "revw": dict(rows["revw"], permissions=["delete"])})
        with self.assertRaisesRegex(RoomConfigError, "^roster_seed.json: roster: revw: delete is the DESK's grant only"):
            self.load()
        self.put({**rows, "desk": dict(rows["desk"], permissions=["configs", "delete"])})
        self.assertEqual(self.load()["desk"].permissions, ("configs", "delete"))

    def test_the_first_boot_keeps_the_grants_on_the_desk_and_an_existing_registry_is_not_reseeded(self):
        self.write(roster_seed.build(str(self.project), ("DESK", "REV"), self.cfg, ["configs", "delete"]))
        cfg = self.boot()
        self.assertEqual(cfg.permissions_of("desk"), ("configs", "delete", "use_disk", "git_push"))        # the grants beside the role defaults
        self.assertNotIn("delete", cfg.permissions_of("revw"))
        saved = json.loads(self.seats.read_text(encoding="utf-8"))["chairs"]
        self.assertEqual(saved["desk"]["permissions"], ["configs", "delete", "use_disk", "git_push"])
        self.write(roster_seed.build(str(self.project), ("DESK", "REV"), self.cfg, []))                  # the file changes after the registry exists
        self.assertEqual(self.boot().permissions_of("desk"), ("configs", "delete", "use_disk", "git_push"))


class Check(Base):
    """check() is the shared judgement: write refuses before a file exists, load refuses after one is read, on the same rules."""

    def refused(self, chairs, pattern):
        with self.assertRaisesRegex(RoomConfigError, pattern):
            roster_seed.check(chairs, str(self.project), self.cfg)

    def test_a_grant_beyond_the_desks_two_an_arc_or_a_switch_only_the_owner_sets_is_refused_by_name(self):
        for field, value in (("permissions", ("use_disk",)), ("arc", "other_arc"), ("mods", True), ("stream", True)):
            chairs = self.build(("DESK",))
            chairs["desk"] = dataclasses.replace(chairs["desk"], **{field: value})
            with self.subTest(field=field):
                self.refused(chairs, f"desk: {field} is the owner's")

    def test_two_holders_of_a_one_holder_role_and_a_missing_or_second_oc_are_refused(self):
        self.refused(self.build(("DESK", "DESK")), "DESK")
        chairs = self.build(("DESK",))
        self.refused({k: v for k, v in chairs.items() if k != "orch"}, "exactly one OC")
        self.refused({**chairs, "orch2": chairs["orch"]}, "OC")

    def test_names_workspaces_and_bounds_are_refused_by_name(self):
        chairs = self.build(("DESK",))
        self.refused({**chairs, "room": chairs["desk"]}, "not a chair id")
        self.refused({**chairs, "Bad Name": dataclasses.replace(chairs["desk"], roles=())}, "not a chair id")
        self.refused({**chairs, "wanderer": dataclasses.replace(chairs["desk"], roles=(), workspace=str(self.tmp / "elsewhere"))}, "wanderer: workspace")
        self.refused({}, "1 to 16 seats")
        self.refused({f"s{n}": chairs["orch"] for n in range(roster_seed.MAX_SEATS + 1)}, "1 to 16 seats")
        with self.assertRaisesRegex(RoomConfigError, "existing absolute folder"):
            roster_seed.check(chairs, str(self.tmp / "missing"), self.cfg)

    def test_write_refuses_before_a_file_exists_and_a_missing_home_by_name(self):
        for chairs in (self.build(("DESK", "DESK")), {}):
            with self.subTest(chairs=list(chairs)), self.assertRaisesRegex(RoomConfigError, "^roster_seed.json: "):
                self.write(chairs)
            self.assertFalse((self.home / roster_seed.SEED_FILE).exists())
        with self.assertRaisesRegex(RoomConfigError, "not a folder"):
            roster_seed.write(self.tmp / "nowhere", self.build(), str(self.project), self.cfg)


class Load(Base):
    def test_a_written_roster_reads_back_equal_and_the_hash_is_the_files(self):
        chairs = self.build()
        sha = self.write(chairs)
        self.assertEqual(sha, jsonstore.file_sha256(self.home / roster_seed.SEED_FILE))
        self.assertEqual(self.load(), chairs)
        self.assertEqual(self.write(chairs), sha)                                         # a rewrite of the same roster is the same bytes

    def test_a_project_dir_in_another_spelling_builds_writes_and_reads_back_equal(self):
        spelled = str(self.project).replace("\\", "/") + "/"                             # forward slashes and a trailing separator
        chairs = roster_seed.build(spelled, ("DESK",), self.cfg)
        self.assertEqual({c.workspace for c in chairs.values() if c.workspace}, {str(self.project)})      # one spelling, from build
        roster_seed.write(self.home, chairs, spelled, self.cfg)
        self.assertEqual(roster_seed.load(self.home, spelled, self.cfg), chairs)
        hand = {name: dataclasses.replace(c, workspace=spelled) if c.workspace else c for name, c in chairs.items()}        # a caller that did not normalise
        roster_seed.write(self.home, hand, spelled, self.cfg)                            # the same roster: no false "read back different"

    def test_no_file_is_none_and_a_bad_file_is_refused_by_name(self):
        self.assertIsNone(self.load())
        path = self.home / roster_seed.SEED_FILE
        rows = self.rows()
        for label, text in (("not json", "{nope"), ("no chairs", "{}"), ("a list", "[]"),
                            ("a bad row", json.dumps({"chairs": {**rows, "desk": dict(rows["desk"], vendor="nobody")}})),
                            ("two desks", json.dumps({"chairs": {**rows, "desk2": rows["desk"]}})),
                            ("no OC", json.dumps({"chairs": {k: v for k, v in rows.items() if k != "orch"}})),
                            ("a grant", json.dumps({"chairs": {**rows, "desk": dict(rows["desk"], permissions=["use_disk"])}})),
                            ("a workspace elsewhere", json.dumps({"chairs": {**rows, "desk": dict(rows["desk"], workspace=str(self.tmp))}}))):
            with self.subTest(case=label):
                path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(RoomConfigError, "^roster_seed.json"):
                    self.load()

    def test_a_file_that_exists_and_will_not_read_is_not_an_absent_one(self):
        path = self.home / roster_seed.SEED_FILE
        path.mkdir()                                                                       # present, and not readable as a file
        with self.assertRaisesRegex(RoomConfigError, "exists but will not read"):
            self.load()
        path.rmdir()
        path.write_bytes(b" " * (roster_seed.MAX_BYTES + 1))
        with self.assertRaisesRegex(RoomConfigError, "at most"):
            self.load()

    def test_two_desks_in_a_file_stop_the_load_on_the_one_holder_rule(self):
        self.put({**self.rows(("DESK",)), "desk2": self.rows(("DESK",))["desk"]})
        with self.assertRaisesRegex(RoomConfigError, "^roster_seed.json: DESK"):
            self.load()


class Boot(Base):
    def test_the_first_boot_seats_the_roster_with_role_default_permissions_and_no_grant_beyond_them(self):
        self.write(self.build())
        cfg = self.boot()
        self.assertEqual(list(cfg.chairs), ["orch", "desk", "revw", "vali", "qc_a"])
        self.assertEqual(cfg.permissions_of("desk"), ("use_disk", "git_push"))            # the role defaults, no configs or delete
        self.assertEqual(cfg.chairs["desk"].workspace, str(self.project))
        saved = json.loads(self.seats.read_text(encoding="utf-8"))["chairs"]
        self.assertEqual(list(saved), list(cfg.chairs))

    def test_a_room_with_no_seed_still_seats_its_one_oc_and_a_seeded_registry_is_never_reseeded(self):
        self.assertEqual(list(self.boot().chairs), ["orch"])                                # the control: today's behaviour
        self.seats.unlink()
        self.write(self.build())
        self.assertEqual(len(self.boot().chairs), 5)
        self.write(self.build(("DESK",)))                                                   # the file changes after the registry exists
        self.assertEqual(len(self.boot().chairs), 5)

    def test_a_room_created_as_tsar_boots_the_guest_roster_and_only_the_unstamped_tsar_is_the_dev_room(self):
        config.PROJECT = "tsar"
        self.assertTrue(config.dev_room())                                                  # the control: no create.json, the dev room
        self.write(self.build())
        (self.home / "create.json").write_text(json.dumps({"create_id": "c1"}), encoding="utf-8")
        self.assertFalse(config.dev_room())
        self.assertEqual(list(self.boot().chairs), ["orch", "desk", "revw", "vali", "qc_a"])      # the stamped tsar takes the seeded roster
        config.PROJECT = "dune"
        self.assertFalse(config.dev_room())                                                 # any other id is never the dev room

    def test_a_bad_seed_stops_the_boot_by_name(self):
        (self.home / roster_seed.SEED_FILE).write_text("{nope", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "not booting: roster_seed.json will not read"):
            self.boot()
        self.assertFalse(self.seats.exists())


if __name__ == "__main__":
    unittest.main()
