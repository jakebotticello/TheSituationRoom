import hashlib
import pathlib
import re
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from room import canon, starter_card
from room.tests import universal_fixture
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

NOW = datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc)
PROJECT_DOC = ("---\ntype: index\ndescription: Kestrel Project Canon index\n---\n# Kestrel canon\n\n"
               "## §0 — Read first\n\n**CURRENCY: scaffold.** Standing rules,\nnot state.\n\nsecond paragraph\n\n"
               "```\n## not a heading\n```\n\n## The map\n\n| a | b |\n|---|---|\n")


def sha(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


class StarterCardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.uni, self.fnd = root / "universal", root / "canon" / "foundation"
        self.uni.mkdir()
        self.fnd.mkdir(parents=True)
        for name in universal_fixture.OWNER_DOCS:
            (self.uni / name).write_text(f"universal {name}\n", encoding="utf-8")
        (self.fnd / "Kestrel_Project_Canon.md").write_bytes(PROJECT_DOC.replace("\n", "\r\n").encode("utf-8"))
        (self.fnd / "Kestrel_Infrastructure.md").write_text("---\ntype: canon\n---\n# Infra\n\n## §0 — Orientation\n\nFILL IN\n", encoding="utf-8")
        self.path = starter_card.card_path(str(self.fnd), "Kestrel_arc")

    def build(self):
        return starter_card.build("Kestrel", str(self.fnd), str(self.uni), now=NOW)

    def card(self):
        starter_card.write(self.path, self.build())
        return canon.card_doc(self.path)

    def set_review(self, line):
        text = pathlib.Path(self.path).read_text(encoding="utf-8")
        pathlib.Path(self.path).write_text(re.sub(r"(?m)^review: .*$", f"review: {line}", text, count=1), encoding="utf-8")

    def test_the_card_sits_where_anchor_looks_for_it(self):
        self.assertEqual(pathlib.Path(self.path), self.fnd.parent / "anchors" / "Kestrel_arc" / "Anchor_Card.md")

    def test_the_starter_lists_the_universal_pair_and_each_foundation_file_by_hash_and_is_unreviewed(self):
        card = self.card()
        self.assertEqual(card["sources"], {"OWNER-RULES.md": sha(self.uni / "OWNER-RULES.md"), "The_Governor.md": sha(self.uni / "The_Governor.md"),
                                           "Kestrel_Infrastructure.md": sha(self.fnd / "Kestrel_Infrastructure.md"),
                                           "Kestrel_Project_Canon.md": sha(self.fnd / "Kestrel_Project_Canon.md")})
        self.assertEqual((card["review"], card["pending"]), (starter_card.STARTER_REVIEW, True))
        self.assertIn("generated: { by: process:starter_card, at: 2026-11-15T12:00:00+00:00 }", card["text"])

    def test_the_sources_list_the_configured_universal_docs_not_two_fixed_names(self):
        mine = ("House_Rules.md", "How_We_Work.md")
        universal_fixture.use(self, mine)
        for name in mine:
            (self.uni / name).write_text(f"hers {name}\n", encoding="utf-8")
        found, unlisted = starter_card.sources(str(self.fnd), str(self.uni))
        self.assertEqual(unlisted, [])
        self.assertEqual(list(found)[:2], list(mine))
        self.assertNotIn("JAKE-RULES.md", found)

    def test_the_universal_sections_are_generated_from_the_configured_docs_and_carry_none_of_the_owners_prose(self):
        mine = ("House_Rules.md", "How_We_Work.md")
        universal_fixture.use(self, mine)
        (self.uni / mine[0]).write_text("---\ntype: rules\ndescription: Her house rules\n---\n# Rules\n\n## 1. Be kind\n\nAlways kind.\n", encoding="utf-8")
        (self.uni / mine[1]).write_text("# Work\n\n## Ship it\n\nShip on green.\n", encoding="utf-8")
        text = self.build()
        flat = re.sub(r"\s+", " ", text)
        self.assertLess(text.index("## `House_Rules.md` (source: `universal/House_Rules.md`)"), text.index("## `How_We_Work.md` (source: `universal/How_We_Work.md`)"))
        self.assertLess(text.index("## `How_We_Work.md`"), text.index("## `Kestrel_Infrastructure.md` (source: `foundation/Kestrel_Infrastructure.md`)"))
        self.assertIn("**Description:** Her house rules", text)
        self.assertIn("· **1. Be kind.** Always kind.", flat)
        self.assertIn("· **Ship it.** Ship on green.", flat)
        for jake in ("JAKE-RULES", "The Governor", "brothers in arms", "/governor", "Jake"):
            self.assertNotIn(jake, text)

    def test_each_foundation_section_carries_its_description_and_headings_but_not_a_fenced_one(self):
        text = self.card()["text"]
        self.assertIn("**Description:** Kestrel Project Canon index", text)
        self.assertIn("· **§0 — Read first.** **CURRENCY: scaffold.** Standing rules, not state.", text)
        self.assertIn("· **The map.** (no text)", text)
        self.assertNotIn("not a heading", text)
        self.assertEqual(text.count("**FILL IN:** the operative rules"), 4)               # the two universal docs, then the two foundation files
        self.assertIn("## `OWNER-RULES.md` (source: `universal/OWNER-RULES.md`)", text)
        self.assertIn("## `The_Governor.md` (source: `universal/The_Governor.md`)", text)

    def test_a_heading_past_the_cap_is_counted_not_listed(self):
        (self.fnd / "Big.md").write_text("# Big\n\n" + "".join(f"## H{i}\n\nbody {i}\n\n" for i in range(15)), encoding="utf-8")
        text = self.build()
        self.assertIn("· **H11.** body 11", text)
        self.assertNotIn("**H12.**", text)
        self.assertIn("...and 3 more headings; read the source.", text)

    def test_a_name_the_card_cannot_hash_is_named_and_left_out_of_the_sources(self):
        (self.fnd / "Odd Name.md").write_text("odd\n", encoding="utf-8")
        card = self.card()
        self.assertNotIn("Odd Name.md", card["sources"])
        self.assertIn("**Not listed, served whole:** Odd Name.md", card["text"])

    def test_an_existing_card_is_never_overwritten(self):
        self.assertEqual(starter_card.write(self.path, self.build()), "written")
        self.set_review("PASS revw room:1")
        before = pathlib.Path(self.path).read_bytes()
        self.assertEqual(starter_card.write(self.path, self.build()), "kept")
        self.assertEqual(pathlib.Path(self.path).read_bytes(), before)
        self.assertEqual([p.name for p in pathlib.Path(self.path).parent.iterdir()], ["Anchor_Card.md"])

    def test_a_failed_write_leaves_no_temp_and_no_card_and_a_failed_link_is_raised_not_kept(self):
        folder = pathlib.Path(self.path).parent
        with self.assertRaises(TypeError):
            starter_card.write(self.path, None)                     # the temp is open when the write fails
        self.assertEqual(list(folder.iterdir()), [])
        with mock.patch("room.starter_card.os.link", side_effect=PermissionError("denied")):
            with self.assertRaises(PermissionError):
                starter_card.write(self.path, "card\n")
        self.assertEqual(list(folder.iterdir()), [])

    def test_an_unreadable_source_is_a_named_refusal_and_writes_nothing(self):
        (self.uni / "The_Governor.md").unlink()
        with self.assertRaises(canon.CanonError) as raised:
            self.build()
        self.assertIn("The_Governor.md", str(raised.exception))
        self.assertFalse(pathlib.Path(self.path).exists())

    def state(self):
        return starter_card.read_state(self.path, str(self.fnd), str(self.uni))

    def test_the_state_runs_absent_starter_reviewed_and_stale(self):
        self.assertEqual(self.state()["state"], "absent")
        self.card()
        self.assertEqual((self.state()["state"], self.state()["review"]), ("starter", starter_card.STARTER_REVIEW))
        self.set_review("pending revw")
        self.assertEqual(self.state()["state"], "pending")
        self.set_review("PASS revw room:1")
        self.assertEqual((self.state()["state"], self.state()["stale"], self.state()["uncovered"]), ("reviewed", [], []))
        (self.fnd / "Kestrel_Infrastructure.md").write_text("changed\n", encoding="utf-8")
        got = self.state()
        self.assertEqual((got["state"], got["stale"], got["uncovered"]), ("stale", ["Kestrel_Infrastructure.md"], []))

    def test_a_reviewed_card_goes_stale_when_a_foundation_file_is_added_or_a_source_vanishes(self):
        self.card()
        self.set_review("PASS revw room:1")
        (self.fnd / "Kestrel_New.md").write_text("new\n", encoding="utf-8")
        got = self.state()
        self.assertEqual((got["state"], got["uncovered"]), ("stale", ["Kestrel_New.md"]))
        (self.fnd / "Kestrel_New.md").unlink()
        (self.fnd / "Kestrel_Infrastructure.md").unlink()
        got = self.state()
        self.assertEqual((got["state"], got["stale"]), ("stale", ["Kestrel_Infrastructure.md"]))

    def test_classify_treats_a_card_with_no_pass_line_as_pending_whatever_it_says(self):
        for review, state in (("starter, unreviewed", "starter"), ("pending revw", "pending"), ("FAIL revw", "pending"), ("", "pending")):
            card = {"review": review, "pending": not review.startswith("PASS "), "sources": {}}
            self.assertEqual(starter_card.classify(card, {}), state, review)
        self.assertEqual(starter_card.classify(None, {}), "absent")


if __name__ == "__main__":
    unittest.main()
