"""Advisory ledger candidates from explicit gated homes and whole-key prose mentions."""
import hashlib
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import phase_check


def phases(names="Work (oc#23)", description="", observed=()):
    return {"phases": [{"id": 19, "observations": [
        {"name": names, "description": description, "acceptance": "the whole behavior works"}],
        "gated": [{"key": "oc#8", "name": "parked", "trigger": "real use"}]}],
        "observed": list(observed)}


def item(key, section="tobuild", arc="A"):
    return {"key": key, "section": section, "project": arc, "events": [{"id": "room:1", "op": "add"}]}


def change(key, row="room:2", sha="abcdef1"):
    return {"id": row, "key": key, "sha": sha, "files": ["room/a.py"]}


class Projection(unittest.TestCase):
    def project(self, document=None, items=(), changes=()):
        return phase_check.project(document or phases(), "A", list(items), list(changes))

    def test_whole_keys_in_names_and_descriptions_are_candidates_not_ownership(self):
        result = self.project(phases("Work (oc#230)", "depends on oc#23; oc#2300 is history"),
                              [item("oc#23", "built"), item("oc#230", "built"), item("oc#2300", "built")])
        rows = {r["key"]: r for r in result["entries"]}
        for key in rows:
            self.assertEqual(rows[key]["homes"][0]["match"], "candidate")
            self.assertIn("candidate", rows[key]["attention"])
        self.assertEqual(self.project(phases("oc#230"), [item("oc#23")])["entries"][0]["homes"], [])
        self.assertEqual(self.project(phases("xoc#23 and oc#23extra"), [item("oc#23")])["entries"][0]["homes"], [])

    def test_two_slash_keys_each_have_the_literal_candidate_home(self):
        result = self.project(phases("Work (oc#8/#11)"), [item("oc#8"), item("oc#11"), item("oc#1")])
        rows = {r["key"]: r for r in result["entries"]}
        for key in ("oc#8", "oc#11"):
            self.assertEqual([h["item"] for h in rows[key]["homes"] if h["match"] == "candidate"], [1])
        self.assertEqual(rows["oc#1"]["homes"], [])

    def test_three_slash_keys_in_description_each_have_the_literal_home(self):
        result = self.project(phases("Work", "Bundle oc#25/#6/#30"),
                              [item(key) for key in ("oc#25", "oc#6", "oc#30", "oc#3")])
        rows = {r["key"]: r for r in result["entries"]}
        for key in ("oc#25", "oc#6", "oc#30"):
            self.assertEqual([h["item"] for h in rows[key]["homes"]], [1])
        self.assertEqual(rows["oc#3"]["homes"], [])

    def test_suffix_keys_are_literal_and_do_not_alias_shorter_keys(self):
        result = self.project(phases("Work (oc#34a/#part_2/#part-3)"),
                              [item(key) for key in ("oc#34", "oc#34a", "oc#34ax", "oc#part_2", "oc#part-3")])
        rows = {r["key"]: r for r in result["entries"]}
        for key in ("oc#34a", "oc#part_2", "oc#part-3"):
            self.assertEqual([h["item"] for h in rows[key]["homes"]], [1])
        for key in ("oc#34", "oc#34ax"):
            self.assertEqual(rows[key]["homes"], [])

    def test_gated_key_is_exact_and_does_not_become_unobserved_progress(self):
        row = self.project(items=[item("oc#8", "built")], changes=[change("oc#8")])["entries"][0]
        self.assertEqual(row["homes"][0]["match"], "gated")
        self.assertEqual(row["attention"], "gated home; parked")
        self.assertEqual(self.project(items=[item("oc#80")])["entries"][0]["homes"], [])

    def test_open_and_no_code_done_misses_are_visible_and_other_arcs_are_excluded(self):
        result = self.project(items=[item("oc#1"), item("oc#2", "deferred"), item("oc#3", "built"),
                                     item("oc#4", "built", "OTHER"), item("oc#5", "skipped")])
        self.assertEqual([(r["key"], r["attention"]) for r in result["entries"]],
                         [("oc#1", "open unmatched candidate"), ("oc#2", "open unmatched candidate"),
                          ("oc#3", "built unmatched candidate")])

    def test_observed_identity_is_exact_phase_and_whole_acceptance(self):
        for phase, text, expected in ((19, "the whole behavior works", ""),
                                      (19, "behavior works", "built unobserved candidate"),
                                      (18, "the whole behavior works", "built unobserved candidate")):
            with self.subTest(phase=phase, text=text):
                result = self.project(phases(observed=[{"phase": phase, "observation": text}]),
                                      [item("oc#23", "built")])
                self.assertEqual(result["entries"][0]["attention"], expected)

    def test_one_landed_key_does_not_complete_a_bundle_and_file_only_is_explicit(self):
        result = self.project(phases("Bundle (oc#23, oc#24)"), [item("oc#23"), item("oc#24")],
                              [change("oc#23"), change("", "room:3"), change("oc#24", sha="")])
        rows = {r["key"]: r for r in result["entries"]}
        self.assertEqual(rows["oc#23"]["attention"], "landed unobserved candidate")
        self.assertEqual(rows["oc#24"]["attention"], "")
        self.assertEqual(result["file_only"], [change("", "room:3")])

    def test_landed_rows_without_board_items_still_get_candidates(self):
        result = self.project(changes=[change("oc#23"), change("oc#99", "room:3")])
        self.assertEqual([r["attention"] for r in result["entries"]],
                         ["landed unobserved candidate", "landed unmatched candidate"])


class Input(unittest.TestCase):
    def test_capture_reads_once_and_hashes_exact_bytes(self):
        raw = json.dumps(phases()).encode()
        path = mock.Mock()
        path.read_bytes.return_value = raw
        result = phase_check.capture(path, "A", [item("oc#23", "built")], [])
        path.read_bytes.assert_called_once_with()
        self.assertIsNone(result["error"])
        self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(result["entries"][0]["attention"], "built unobserved candidate")

    def test_missing_broken_or_old_schema_is_unavailable_never_clean(self):
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "phases.json"
            for raw in (None, b"{", b"{}", b'{"phases": [{"id":19,"observations":["old"]}]}',
                        b'{"phases": [], "observed": [{"phase":19}]}'):
                with self.subTest(raw=raw):
                    if raw is not None:
                        path.write_bytes(raw)
                    result = phase_check.capture(path, "A", [], [])
                    self.assertTrue(result["error"])
                    self.assertEqual(result["entries"], [])
                    self.assertEqual(result["sha256"], hashlib.sha256(raw).hexdigest() if raw else None)

    def test_summary_has_distinct_keys_candidate_labels_limits_and_remainder(self):
        result = self.project_many()
        text = phase_check.summary(result, "landing room:9", limit=600)
        self.assertLessEqual(len(text.encode()), 600)
        self.assertIn("candidate", text.lower())
        self.assertIn("shown", text)
        self.assertIn("omitted", text)
        self.assertIn("file-only", text)
        self.assertIn("room:9", text)
        self.assertNotIn("all mapped", text)
        labeled = phase_check.summary(dict(phase_check.project(phases(), "A", [item("oc#23", "built")], []),
                                           sha256="a" * 64, error=None), "manifest room:10")
        self.assertIn("candidate phase 19, JSON ordinal 1", labeled)
        self.assertNotIn("P19-1", labeled)

    def test_crowded_handoff_summary_prioritizes_progress_before_open_rows(self):
        result = dict(phase_check.project(phases("Work (oc#90)"), "A",
                      [item(f"oc#{n}") for n in range(1, 20)] +
                      [item("oc#80", "built"), item("oc#70", "built"), item("oc#90")],
                      [change("oc#90"), change("", "room:90")]), sha256="a" * 64, error=None)
        original = list(result["entries"])
        text = phase_check.summary(result, "manifest room:10", limit=1020)
        lines = text.splitlines()
        rows = [line for line in lines if line.startswith("- ")]
        self.assertEqual([line.split(" · ")[0] for line in rows[:3]], ["- oc#90", "- oc#70", "- oc#80"])
        self.assertIn("landed unobserved candidate", rows[0])
        self.assertTrue(all("open unmatched candidate" in line for line in rows[3:]))
        self.assertLess(len(rows), len(original))
        self.assertEqual(lines[0], f"Ledger candidates: {len(original)} total; {len(rows)} shown; {len(original) - len(rows)} omitted")
        self.assertLessEqual(len(text.encode()), 1020)
        self.assertIn("file-only landed rows 1", text)
        self.assertIn("manifest room:10", text)
        self.assertIn("a" * 64, text)
        self.assertEqual(result["entries"], original)
        self.assertEqual(phase_check.summary(result, "manifest room:10", limit=1020), text)

    def project_many(self):
        return dict(phase_check.project(phases(), "A", [item(f"oc#{n}", "built") for n in range(1, 80)],
                                        [change("", "room:90")]), sha256="a" * 64, error=None)


class DBKeys(unittest.TestCase):
    def document(self):
        doc = phases("Misleading prose oc#99", "no real key here")
        doc["phases"][0]["observations"][0].update(
            item_id="P19-7", revision=2, board_keys=["oc#333", "oc#334"])
        return doc

    def test_explicit_keys_match_without_prose_and_prose_cannot_add_a_home(self):
        result = phase_check.project(self.document(), "A",
                                     [item("oc#333"), item("oc#334"), item("oc#99")],
                                     [change("oc#333")], db_keys=True)
        rows = {r["key"]: r for r in result["entries"]}
        for key in ("oc#333", "oc#334"):
            home = rows[key]["homes"][0]
            self.assertEqual((home["match"], home["item_id"], home["revision"]), ("mapped", "P19-7", 2))
            self.assertFalse(home["observed"])
        self.assertEqual(rows["oc#99"]["homes"], [])
        self.assertIn("unobserved", rows["oc#333"]["attention"])
        self.assertEqual(rows["oc#334"]["attention"], "")

    def test_empty_and_multiple_homes_and_deferred_check_are_distinct(self):
        doc = self.document()
        other = dict(doc["phases"][0]["observations"][0], item_id="P19-9", board_keys=["oc#333"],
                     acceptance="another behavior")
        doc["phases"][0]["observations"].append(other)
        doc["observed"] = [{"phase": 19, "observation": other["acceptance"], "deferred": True}]
        rows = phase_check.project(doc, "A", [item("oc#333", "built")], [], db_keys=True)["entries"]
        self.assertEqual([h["item_id"] for h in rows[0]["homes"]], ["P19-7", "P19-9"])
        self.assertTrue(all(not h["observed"] for h in rows[0]["homes"]))
        self.assertIn("parked", rows[0]["attention"])
        doc["observed"][0].pop("deferred")
        doc["observed"].append({"phase": 19, "observation": doc["phases"][0]["observations"][0]["acceptance"]})
        checked = phase_check.project(doc, "A", [item("oc#333", "built")], [], db_keys=True)
        self.assertTrue(all(h["observed"] for h in checked["entries"][0]["homes"]))
        for observation in doc["phases"][0]["observations"]:
            observation["board_keys"] = []
        unmatched = phase_check.project(doc, "A", [item("oc#99")], [], db_keys=True)
        self.assertEqual(unmatched["entries"][0]["homes"], [])

    def test_malformed_explicit_keys_are_refused_and_db_summary_has_cursors_not_a_file_hash(self):
        for keys in (None, "oc#333", [3]):
            doc = self.document()
            doc["phases"][0]["observations"][0]["board_keys"] = keys
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                phase_check.project(doc, "A", [], [], db_keys=True)
        result = dict(phase_check.project(self.document(), "A", [item("oc#333")], [], db_keys=True),
                      sha256=None, error=None, source={"kind": "db", "version": 7, "cursor": 23, "cutoff": 29})
        text = phase_check.summary(result, "manifest room:30", limit=1020)
        for value in ("P19-7", "version 7", "room:23", "room:29", "Advisory"):
            self.assertIn(value, text)
        self.assertNotIn("phases sha256", text)
        self.assertLessEqual(len(text.encode()), 1020)
