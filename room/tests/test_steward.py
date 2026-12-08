"""P23-2: the steward room's identity, its first seats, and no changelog watch for a folder with no repo.
The room boots as a non-tsar daemon does (load_config's chair swap, then seatreg.boot over its own seats.json).

    python -m unittest room.tests.test_steward
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import __main__ as daemon
from room import changelog, config, models, roomconfig, steward

TOML = '''
[chairs.oc]
vendor = "claude"
roles = ["OC"]
'''
_FULL = mock.patch.object(config, "CODEX_PIN", {"exe": "C:/codex/codex.exe"})      # full review mode (P49-8): a default Codex build is pinned


def setUpModule():
    _FULL.start()


def tearDownModule():
    _FULL.stop()


class Boot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.project = self.tmp / "steward"
        self.project.mkdir()
        self.toml = self.tmp / "room.toml"
        self.toml.write_text(TOML, encoding="utf-8")
        self.seats = self.tmp / "state" / "seats.json"
        self.seats.parent.mkdir()
        for name in ("PROJECT", "PROJECT_DIR", "BRIDGE_ENABLED", "ROLE_LIMITS"):
            self.addCleanup(setattr, config, name, getattr(config, name))
        config.PROJECT_DIR, config.ROLE_LIMITS = self.project, self.tmp / "state" / "role_limits.json"
        self.addCleanup(roomconfig.freeze, roomconfig.current())

    def boot(self, project):
        config.PROJECT = project
        cfg, _ = daemon.load_seats(daemon.load_config(str(self.toml)), self.seats)
        return cfg

    def test_the_predicate_is_this_daemons_canonical_id_only(self):
        config.PROJECT = "steward"
        self.assertTrue(steward.is_steward_room())
        for other in ("tsar", "website", "Steward", "steward2", ""):
            config.PROJECT = other
            self.assertFalse(steward.is_steward_room(), other)
        with self.assertRaises(TypeError):
            steward.is_steward_room("steward")        # no caller-named room id: the daemon's own identity only (fable F2)

    def test_a_steward_boot_seeds_a_codex_oc_and_an_unoccupied_claude_rev(self):
        cfg = self.boot("steward")
        self.assertFalse(cfg.bridge_enabled)
        self.assertEqual(sorted(cfg.chairs), sorted([steward.PRIMARY, steward.REVIEWER]))
        oc, rev = cfg.chairs["stew"], cfg.chairs["revw"]
        self.assertEqual((oc.vendor, oc.roles, oc.workspace, oc.remote_control), ("codex", ("STEW",), str(self.project), False))
        self.assertEqual((rev.vendor, rev.roles, rev.workspace), ("claude", ("REV",), str(self.project)))
        self.assertEqual(sorted(json.loads(self.seats.read_text(encoding="utf-8"))["chairs"]), ["revw", "stew"])   # seeded, on disk

    def limited_boot(self, roles=""):
        """A Steward boot with no default Codex build pinned (LIMITED review, P49-8), room.toml adding `roles`."""
        self.toml.write_text(TOML + roles, encoding="utf-8")
        with mock.patch.object(config, "CODEX_PIN", {}):
            return self.boot("steward")

    def assert_claude_pair(self, cfg, stew_model):
        """A Claude STEW on `stew_model` and a Claude REV on another underlying model, seeded and on disk."""
        stew, rev = cfg.chairs["stew"], cfg.chairs["revw"]
        self.assertEqual((stew.vendor, stew.roles, stew.remote_control, rev.vendor, rev.roles), ("claude", ("STEW",), True, "claude", ("REV",)))
        self.assertEqual(cfg.model_of("stew"), stew_model)
        self.assertNotEqual(models.base_of("claude", cfg.model_of("revw")), models.base_of("claude", stew_model))
        self.assertEqual(sorted(json.loads(self.seats.read_text(encoding="utf-8"))["chairs"]), ["revw", "stew"])

    def test_a_limited_steward_boot_seeds_a_claude_oc_and_a_claude_rev_on_another_model(self):
        cfg = self.limited_boot()
        self.assert_claude_pair(cfg, models.fallback("claude"))
        self.assertEqual(cfg.model_of("revw"), config.DRIFT_MODELS["claude"])

    def test_a_one_vendor_machine_seeds_both_steward_chairs_on_it_pin_or_not_and_both_or_no_key_is_as_before(self):
        """The public distro's vendors setting: Codex alone seats a Codex STEW (no Remote Control) and a Codex REV on another underlying
        model, with no Claude chair; Claude alone the limited Claude pair, even with a Codex build pinned. `both` keeps the full split."""
        for vendors in ("codex", "claude", "both"):
            with self.subTest(vendors=vendors), mock.patch.object(config, "VENDORS", vendors):
                self.seats.unlink(missing_ok=True)
                cfg = self.boot("steward")
                stew, rev = cfg.chairs["stew"], cfg.chairs["revw"]
                if vendors == "both":
                    self.assertEqual((stew.vendor, rev.vendor), ("codex", "claude"))
                    continue
                self.assertEqual((stew.vendor, rev.vendor, stew.remote_control), (vendors, vendors, vendors == "claude"))
                self.assertNotEqual(models.base_of(vendors, cfg.model_of("stew")), models.base_of(vendors, cfg.model_of("revw")))

    def test_the_limited_reviewer_is_picked_against_the_stew_model_this_boots_config_names(self):
        """revw3 1230014: the seed runs before freeze, so roomconfig.current() holds nothing of this boot. A STEW role model that is
        not the fallback must steer the reviewer: sonnet on both seats would be the pair the boot then refuses."""
        cfg = self.limited_boot('\n[roles.STEW]\nmodels = {claude = "claude-sonnet-5-5"}\n')
        self.assert_claude_pair(cfg, "claude-sonnet-5-5")
        self.assertEqual(cfg.model_of("revw"), models.fallback("claude"))

    def test_the_limited_reviewer_treats_a_models_aliases_as_one_model(self):
        """opus-5-5 and opus-5-5[1m] are one underlying model: whichever a STEW names, the reviewer is on neither."""
        for stew_model in ("claude-opus-5-5", "claude-opus-5-5[1m]"):
            with self.subTest(stew=stew_model):
                self.seats.unlink(missing_ok=True)
                cfg = self.limited_boot(f'\n[roles.STEW]\nmodels = {{claude = "{stew_model}"}}\n')
                self.assert_claude_pair(cfg, stew_model)
                self.assertNotIn(cfg.model_of("revw"), ("claude-opus-5-5", "claude-opus-5-5[1m]"))

    def test_another_project_room_boots_one_claude_oc_seeded_as_orch(self):      # P45-13: no hand rename after New Room
        cfg = self.boot("website")
        self.assertEqual(list(cfg.chairs), ["orch"])
        self.assertEqual((cfg.chairs["orch"].vendor, cfg.chairs["orch"].roles, cfg.chairs["orch"].remote_control), ("claude", ("OC",), True))
        self.assertEqual(list(json.loads(self.seats.read_text(encoding="utf-8"))["chairs"]), ["orch"])       # seeded, on disk
        self.assertEqual(roomconfig.id_label("orch"), "ORCH [CC]")

    def test_an_existing_registry_wins_and_is_never_reseeded(self):
        oc = roomconfig.Chair("claude", str(self.project), ("OC",), remote_control=True)
        self.seats.write_text(json.dumps({"chairs": {"oc": roomconfig.chair_row(oc)}}), encoding="utf-8")
        cfg = self.boot("steward")                  # its row wins (vendor claude, one chair), and `oc` is renamed `stew` in place
        self.assertEqual((list(cfg.chairs), cfg.chairs["stew"].vendor), (["stew"], "claude"))
        self.assertEqual(list(json.loads(self.seats.read_text(encoding="utf-8"))["chairs"]), ["stew"])
        self.assertFalse((self.seats.parent / "chair_rename.json").exists())

    def test_another_room_keeps_its_oc_row_whatever_the_registry_says(self):
        oc = roomconfig.Chair("claude", str(self.project), ("OC",), remote_control=True)
        self.seats.write_text(json.dumps({"chairs": {"oc": roomconfig.chair_row(oc)}}), encoding="utf-8")
        self.assertEqual(list(self.boot("website").chairs), ["oc"])

    def test_another_room_keeps_an_orch_row_the_registry_holds(self):
        orch = roomconfig.Chair("claude", str(self.project), ("OC",), remote_control=True)
        self.seats.write_text(json.dumps({"chairs": {"orch": roomconfig.chair_row(orch)}}), encoding="utf-8")
        self.assertEqual(list(self.boot("website").chairs), ["orch"])


class HasGit(unittest.TestCase):
    def test_a_checkout_a_worktree_and_a_plain_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            checkout, worktree, plain = root / "checkout", root / "worktree", root / "plain"
            for d in (checkout, worktree, plain):
                d.mkdir()
            (checkout / ".git").mkdir()
            (worktree / ".git").write_text("gitdir: C:/elsewhere/.git/worktrees/w\n", encoding="utf-8")    # a worktree's .git is a file
            self.assertTrue(changelog.has_git(checkout))
            self.assertTrue(changelog.has_git(worktree))
            self.assertFalse(changelog.has_git(plain))
            self.assertTrue(changelog.has_git(config.REPO))       # this repo itself: the tsar room keeps its watch


if __name__ == "__main__":
    unittest.main()
