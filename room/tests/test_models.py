"""oc#40 slice 1, the model per chair (oc room:11291, 11339, 11364, 14165; cxc2 room:11327, 14134):

    RoomConfig.model_of(chair, vendor)   the chair's own [chairs.<id>.models] > the ONE model its roles name > the
                                         vendor's sealed fallback. The only owner.
    room/models.py                       the sealed catalog, keyed by REGISTERED vendor: exact ids, a profile each
    capacity per chair                   the TCP point and the default autocompact follow the chair's own model
    both launches                        Claude's --model and Codex's thread/start + thread/resume `model`, and the
                                         app-server's reported model is checked equal before the chair runs
    the roster                           shows each occupant's effective model

    python -m unittest room.tests.test_models
"""
import unittest
from unittest import mock

from room import adapter, codex, config, models, roomconfig, seating, spawn

CLAUDE_1M, CLAUDE_200K, SOL, SOL6, SOL61 = "claude-opus-5-5[1m]", "claude-opus-5-5", "gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol"
SONNET_55 = "claude-sonnet-5-5"
FABLE_52 = "claude-fable-5-2"
TERRA61 = "gpt-6.1-terra"


def cfg(text):
    return roomconfig.parse(text)


class Catalog(unittest.TestCase):
    def test_ids_are_exact_and_carry_their_own_window(self):
        self.assertEqual(models.profile("claude", CLAUDE_1M).window, 1_000_000)
        self.assertEqual(models.profile("claude", CLAUDE_200K).window, 200_000)
        self.assertEqual(models.profile("claude", SONNET_55).window, 1_000_000)
        for near in ("claude-opus-5-5[1M]", "claude-opus-5-5 ", "opus", "claude-opus-5-5[2m]"):   # no alias, no suffix
            with self.subTest(near=near), self.assertRaises(models.UnknownModel):
                models.profile("claude", near)
        with self.assertRaises(models.UnknownModel):
            models.profile("claude", SONNET_55 + "[1m]")         # the CLI resolves it to the plain canonical id

    def test_fable_5_2_is_selectable_with_its_own_1m_window_and_no_1m_spelling(self):
        p = models.profile("claude", FABLE_52)
        self.assertEqual((p.window, p.tcp_at_k, p.default_autocompact), (1_000_000, 900, "950k"))
        self.assertEqual(models.fallback("claude"), CLAUDE_1M)               # selectable, never the default
        with self.assertRaises(models.UnknownModel):
            models.profile("claude", FABLE_52 + "[1m]")                      # the docs list no [1m] spelling for Fable

    def test_capacity_follows_the_model(self):
        p1, p2 = models.profile("claude", CLAUDE_1M), models.profile("claude", CLAUDE_200K)
        self.assertEqual((p1.tcp_at_k, p1.default_autocompact), (900, "950k"))
        self.assertEqual((p2.tcp_at_k, p2.default_autocompact), (180, "190k"))

    def test_an_unknown_window_measures_nothing(self):
        p = models.profile("codex", SOL)
        self.assertIsNone(p.window)
        self.assertEqual((p.tcp_at_k, p.default_autocompact), (None, None))

    def test_the_fallbacks(self):
        self.assertEqual((models.fallback("claude"), models.fallback("codex")), (CLAUDE_1M, SOL61))
        with self.assertRaises(models.UnknownModel):
            models.fallback("cursor")

    def test_codex_falls_back_to_gpt_6_1_sol_and_keeps_5_6_and_6_as_the_rollbacks(self):
        """Owner room:261465: gpt-6.1-sol is the fallback and every Codex chair naming no model moves to it; gpt-5.6-sol
        and gpt-6-sol stay registered so a chair can still name them (the rollbacks)."""
        self.assertIsNone(models.profile("codex", SOL).window)
        self.assertIsNone(models.profile("codex", SOL6).window)
        self.assertEqual(models.fallback("codex"), SOL61)
        for named in (SOL, SOL6):
            c = cfg(f'[chairs.x]\nvendor = "codex"\n[chairs.x.models]\ncodex = "{named}"\n[chairs.y]\nvendor = "codex"\n')
            self.assertEqual((c.model_of("x"), c.model_of("y")), (named, SOL61))

    def test_terra_6_1_is_selectable_without_becoming_the_default(self):
        c = cfg(f'[chairs.terra]\nvendor = "codex"\n[chairs.terra.models]\ncodex = "{TERRA61}"\n'
                '[chairs.default]\nvendor = "codex"\n')
        self.assertIsNone(models.profile("codex", TERRA61).window)
        self.assertEqual((c.model_of("terra"), c.model_of("default")), (TERRA61, SOL61))


class ReviewMode(unittest.TestCase):
    """P49-8: LIMITED review mode and the underlying model (`base`) it compares."""

    def test_opus_and_its_1m_variant_are_one_model_and_every_other_id_is_its_own(self):
        self.assertEqual(models.base_of("claude", "claude-opus-5-5"), models.base_of("claude", "claude-opus-5-5[1m]"))
        ids = [p for p in models.vendor("claude").profiles]
        bases = {models.base_of("claude", m) for m in ids}
        self.assertEqual(len(bases), len(ids) - 1)                                        # only the opus pair shares a base
        self.assertEqual(models.base_of("codex", "gpt-6.1-sol"), "gpt-6.1-sol")

    def test_the_mode_follows_the_default_codex_pin_and_nothing_else(self):
        for pin, want in (({}, "limited"), ({"exe": "C:/codex/codex.exe"}, "full")):
            with mock.patch.object(config, "CODEX_PIN", pin):
                self.assertEqual(models.review_mode(), want)

    def test_a_machine_that_selected_one_vendor_is_limited_pin_or_not_and_both_or_no_key_is_as_before(self):
        pin = {"exe": "C:/codex/codex.exe"}
        for vendors, one, mode in (("claude", "claude", "limited"), ("codex", "codex", "limited"), ("both", None, "full"), (None, None, "full")):
            with self.subTest(vendors=vendors), mock.patch.object(config, "CODEX_PIN", pin), mock.patch.object(config, "VENDORS", vendors):
                self.assertEqual((models.selected_vendor(), models.review_mode()), (one, mode))
        with mock.patch.object(config, "CODEX_PIN", {}), mock.patch.object(config, "VENDORS", "both"):
            self.assertEqual(models.review_mode(), "limited")                              # both, nothing pinned yet: today's limited

    def test_the_limited_reviewer_is_the_drift_model_unless_the_author_runs_that_base(self):
        self.assertEqual(models.reviewer_model("claude", "claude-opus-5-5[1m]"), config.DRIFT_MODELS["claude"])
        self.assertEqual(models.reviewer_model("claude", "claude-opus-5-5"), config.DRIFT_MODELS["claude"])
        other = models.reviewer_model("claude", config.DRIFT_MODELS["claude"])
        self.assertNotEqual(models.base_of("claude", other), models.base_of("claude", config.DRIFT_MODELS["claude"]))


class ModelOf(unittest.TestCase):
    def test_shipped_claude_eng_default_leaves_codex_eng_on_its_fallback(self):
        live = roomconfig.load(config.REPO / "room" / "room.toml")
        self.assertEqual(live.chairs["engi"].models, {})        # no per-chair override
        self.assertEqual(live.model_of("engi"), SONNET_55)
        self.assertEqual(live.model_of("revw"), SOL61)          # a Codex chair with no role default: the vendor fallback

    def test_chair_over_role_over_fallback(self):
        c = cfg('[roles.QC.models]\nclaude = "claude-opus-5-5"\n'
                '[chairs.a]\nvendor = "claude"\n'
                '[chairs.q]\nvendor = "claude"\nroles = ["QC"]\n'
                '[chairs.o]\nvendor = "claude"\nroles = ["QC"]\n[chairs.o.models]\nclaude = "claude-opus-5-5[1m]"\n'
                '[chairs.x]\nvendor = "codex"\nroles = ["QC"]\n')
        self.assertEqual({k: c.model_of(k) for k in ("a", "q", "o", "x", "nobody")},
                         {"a": CLAUDE_1M, "q": CLAUDE_200K, "o": CLAUDE_1M, "x": SOL61, "nobody": None})

    def test_the_chair_override_is_per_vendor(self):
        """cxc2 room:14134: a chair may change vendor, so its override names one model PER vendor."""
        c = cfg('[chairs.a]\nvendor = "codex"\n[chairs.a.models]\nclaude = "claude-opus-5-5"\ncodex = "gpt-5.6-sol"\n')
        self.assertEqual((c.model_of("a"), c.model_of("a", "claude")), (SOL, CLAUDE_200K))
        with self.assertRaises(roomconfig.RoomConfigError):
            cfg('[chairs.a]\nvendor = "claude"\nmodel = "claude-opus-5-5"\n')             # no singular key

    def test_roles_naming_different_models_fail_config_by_name(self):
        text = ('[roles.ENG.models]\nclaude = "claude-opus-5-5[1m]"\n[roles.QC.models]\nclaude = "claude-opus-5-5"\n'
                '[chairs.a]\nvendor = "claude"\nroles = ["ENG", "QC"]\n')
        with self.assertRaises(roomconfig.RoomConfigError) as cm:
            cfg(text)
        said = str(cm.exception)
        for word in ("[chairs.a]", "claude", "ENG", "QC", CLAUDE_1M, CLAUDE_200K):
            self.assertIn(word, said)
        settled = cfg(text + '[chairs.a.models]\nclaude = "claude-opus-5-5"\n')          # the chair settles it
        self.assertEqual(settled.model_of("a"), CLAUDE_200K)

    def test_a_conflict_for_a_vendor_the_chair_does_not_run_today_still_fails(self):
        with self.assertRaises(roomconfig.RoomConfigError):
            cfg('[roles.ENG.models]\ncodex = "gpt-5.6-sol"\n[roles.QC.models]\ncodex = "OTHER"\n'
                '[chairs.a]\nvendor = "claude"\nroles = ["ENG", "QC"]\n')

    def test_identical_role_defaults_coalesce(self):
        c = cfg('[roles.ENG.models]\nclaude = "claude-opus-5-5"\n[roles.QC.models]\nclaude = "claude-opus-5-5"\n'
                '[chairs.a]\nvendor = "claude"\nroles = ["ENG", "QC"]\n')
        self.assertEqual(c.model_of("a"), CLAUDE_200K)

    def test_an_unknown_id_or_vendor_fails_boot_naming_it(self):
        for text, word in (('[chairs.a]\nvendor = "claude"\n[chairs.a.models]\nclaude = "claude-opus-9"\n', "claude-opus-9"),
                           ('[roles.ENG.models]\ncodex = "gpt-7-sol"\n[chairs.a]\nvendor = "claude"\n', "gpt-7-sol"),
                           ('[chairs.a]\nvendor = "claude"\n[chairs.a.models]\ncursor = "x"\n', "cursor"),
                           ('[chairs.a]\nvendor = "cursor"\n', "cursor")):
            with self.subTest(word=word):
                with self.assertRaises(roomconfig.RoomConfigError) as cm:
                    cfg(text)
                self.assertIn(word, str(cm.exception))

    def test_a_role_table_takes_only_models_in_this_slice(self):
        for text in ('[roles.ENG]\ncolor = "red"\n[chairs.a]\nvendor = "claude"\n',
                     '[roles.NOPE.models]\nclaude = "claude-opus-5-5"\n[chairs.a]\nvendor = "claude"\n'):
            with self.subTest(text=text), self.assertRaises(roomconfig.RoomConfigError):
                cfg(text)


class Capacity(unittest.TestCase):
    """oc room:11339: a role set to a 200k model gets neither 950k nor the 900k TCP point."""

    MIXED = ('[roles.QC.models]\nclaude = "claude-opus-5-5"\n'
             '[chairs.big]\nvendor = "claude"\nroles = ["ENG"]\n'
             '[chairs.small]\nvendor = "claude"\nroles = ["QC"]\n')

    def test_1m_and_200k_side_by_side_default_windows(self):
        c = cfg(self.MIXED)
        self.assertEqual((c.autocompact_of("big"), c.autocompact_of("small")), ("950k", "190k"))

    def test_the_tcp_check_follows_each_chair_s_own_model(self):
        cfg(self.MIXED.replace('roles = ["QC"]\n', 'roles = ["QC"]\nautocompact = "190k"\n'))      # above 180k: fine
        for ac in ("180k", "175k"):
            with self.subTest(ac=ac), self.assertRaises(roomconfig.RoomConfigError) as cm:
                cfg(self.MIXED.replace('roles = ["QC"]\n', f'roles = ["QC"]\nautocompact = "{ac}"\n'))
            self.assertIn("TCP point (180k", str(cm.exception))
        with self.assertRaises(roomconfig.RoomConfigError) as cm:                                     # 1M: 900k
            cfg(self.MIXED.replace('roles = ["ENG"]\n', 'roles = ["ENG"]\nautocompact = "500k"\n'))
        self.assertIn("TCP point (900k", str(cm.exception))

    def test_argv_follows_each_chair_s_own_model(self):
        c = cfg(self.MIXED)
        for chair, model, ac in (("big", CLAUDE_1M, "950k"), ("small", CLAUDE_200K, "190k")):
            seen = []
            a = adapter.ClaudeAdapter(chair, launch=lambda spec: seen.append(spec) or {},
                                      autocompact_of=c.autocompact_of, model_of=c.model_of)
            a.spawn(adapter.SpawnRequest(chair, "t", "http://127.0.0.1:8787"))
            argv = spawn.build_argv(chair, "C:/d", "C:/w", {"settings": "s", "mcp_config": "m"}, "sid", None,
                                    "claude", "python", "n", autocompact=seen[0]["autocompact"], model=seen[0]["model"])
            with self.subTest(chair=chair):
                self.assertEqual((argv[argv.index("--model") + 1], argv[argv.index("--autocompact") + 1]), (model, ac))
                self.assertEqual(argv.count("--model"), 1)

    def test_an_unknown_window_fails_closed_for_a_vendor_that_takes_one(self):
        cat = {}
        models.register("claude", (models.Profile("claude-x"),), fallback="claude-x", autocompact=True, catalog=cat)
        models.register("codex", (models.Profile(SOL),), fallback=SOL, catalog=cat)
        with mock.patch.object(models, "_CATALOG", cat):
            with self.assertRaises(roomconfig.RoomConfigError) as cm:
                cfg('[chairs.a]\nvendor = "claude"\n')
            self.assertIn("no known window", str(cm.exception))
            c = cfg('[chairs.x]\nvendor = "codex"\n')                   # a vendor with no launch window: nothing to hold
            self.assertIsNone(c.autocompact_of("x"))
            with self.assertRaises(roomconfig.RoomConfigError):
                cfg('[chairs.x]\nvendor = "codex"\nautocompact = "950k"\n')


class ThirdVendor(unittest.TestCase):
    """cxc2 room:14134: the catalog is keyed by REGISTERED vendors; a third lab is a registration, not a branch."""

    def test_a_registered_stub_vendor_parses_and_resolves(self):
        cat = dict(models._CATALOG)
        models.register("stub", (models.Profile("stub-1", 128_000),), fallback="stub-1", catalog=cat)
        with mock.patch.object(models, "_CATALOG", cat):
            c = cfg('[roles.ENG.models]\nstub = "stub-1"\n[chairs.s]\nvendor = "stub"\nroles = ["ENG"]\n'
                    '[chairs.a]\nvendor = "claude"\n')
            self.assertEqual((c.model_of("s"), c.model_of("a"), c.vendor_chairs("stub")), ("stub-1", CLAUDE_1M, ("s",)))
            self.assertIsNone(c.autocompact_of("s"))
        with self.assertRaises(roomconfig.RoomConfigError):
            cfg('[chairs.s]\nvendor = "stub"\n')                         # unregistered again: refused

    def test_no_two_vendor_enum_is_left_in_roomconfig(self):
        self.assertFalse(hasattr(roomconfig, "VENDORS"))


class Launch(unittest.TestCase):
    def spec(self, **extra):
        return {"chair": "a", "room_mcp": {"url": "http://127.0.0.1:8787/mcp"}, **extra}

    def test_spawn_refuses_a_launch_with_no_model(self):
        for bad in (None, "", "claude-opus-5-5 --dangerously-skip-permissions", "a;b", 5):
            with self.subTest(bad=bad), self.assertRaises(spawn.SpawnError) as cm:
                spawn.validate(self.spec(**({} if bad is None else {"model": bad})))
            self.assertIn("model", cm.exception.detail)
        with self.assertRaises(spawn.SpawnError):
            spawn.build_argv("a", "C:/d", "C:/w", {"settings": "s", "mcp_config": "m"}, "sid", None, "c", "p", "n")

    def test_the_codex_fleet_refuses_a_chair_with_no_model(self):
        fleet = codex.Fleet(("x1",), lambda chair: "C:/nowhere", lambda *a, **k: None, validate=False)
        with self.assertRaises(adapter.AdapterError) as cm:
            fleet.adapter("x1").spawn(adapter.SpawnRequest("x1", "t", "http://127.0.0.1:8787"))
        self.assertIn("no model", cm.exception.detail)

    def test_the_codex_check(self):
        c = codex.CodexChair("x1", "C:/w", "u", "t", None, validate=False, model=SOL)
        self.assertEqual(c._model_check(SOL), SOL)
        for got in (None, "", "gpt-5.5"):
            with self.subTest(got=got), self.assertRaises(codex.CodexError):
                c._model_check(got)


class Roster(unittest.TestCase):
    def test_the_seating_record_keeps_the_echo_s_model(self):
        self.assertIn("model", seating.KEEP)


if __name__ == "__main__":
    unittest.main()
