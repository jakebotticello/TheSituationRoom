"""P23-269 S3b (original b2): a non-OC handoff measures the chair's own temp, refuses what it must not let go unrecorded, and files
one board obligation per released path. Real store, log, room and occupancy (test_requests.Rig); the floor is patched to 100 bytes.

    python -m unittest room.tests.test_handoff_temp
"""
import pathlib
import shutil
import subprocess
import threading
import unittest
from unittest import mock

from room import board, chair_tmp, config, handoff_temp, ledger, mcp, resolve, rules
from room.occupancy import Principal
from room.tests import test_requests

ARC = test_requests.ARC


class Rig(test_requests.Rig):
    def setUp(self):
        super().setUp()
        self.root = self.chairs_root / "x1" / "work" / "tmp" / "g1"
        self.base = self.dir / "scratch_base"
        self.base.mkdir()
        for patch in (mock.patch.object(config, "CHAIRS_ROOT", self.chairs_root),
                      mock.patch.object(rules, "SCRATCH_BASE", str(self.base)),
                      mock.patch.object(handoff_temp, "FLOOR", 100)):
            patch.start()
            self.addCleanup(patch.stop)
        self.lock = threading.Lock()
        self.session = self.occ.ref("x1").session_id

    def fill(self, folder, size, name="junk.bin"):
        folder = pathlib.Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"x" * size)
        return folder

    def pad(self, base, segment="seg", size=30):
        return self.fill(pathlib.Path(base) / "claude" / segment / self.session / "scratchpad", size)

    def junction(self, link, target):
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if made.returncode:
            self.skipTest("a junction could not be made here")

    def settle(self, texts=(), session=None):
        return handoff_temp.settle(self.log, self.store, ARC, "x1", 1, session or self.session, self.chairs_root, list(texts), "x1", self.lock)

    def obligations(self):
        return [it for b in board.build_board(board.events(self.store))["boards"] for it in b["items"] if it.get("temp_path")]


class Places(Rig):
    def test_an_absent_root_is_no_place_and_a_root_is_measured(self):
        self.assertEqual(handoff_temp.places(self.chairs_root, "x1", 1, self.session), ([], "none"))
        self.fill(self.root / "tmp", 40)
        (found, pad) = handoff_temp.places(self.chairs_root, "x1", 1, self.session)
        self.assertEqual([(p["kind"], p["path"], p["bytes"], p["files"], p["links"]) for p in found], [("root", str(self.root), 40, 1, 0)])

    def test_a_pad_outside_the_root_is_measured_and_one_inside_is_counted_once(self):
        out = self.pad(self.base)
        found, pad = handoff_temp.places(self.chairs_root, "x1", 1, self.session)
        self.assertEqual(([(p["kind"], p["path"], p["bytes"]) for p in found], pad), ([("pad", str(out), 30)], "found"))
        shutil.rmtree(self.base / "claude")
        self.pad(self.root / "tmp", segment="seg2", size=50)                                  # the redirected TEMP's own pad
        self.fill(self.root / "tmp", 10)
        found, pad = handoff_temp.places(self.chairs_root, "x1", 1, self.session)
        self.assertEqual(([(p["kind"], p["bytes"]) for p in found], pad), ([("root", 60)], "found"), "inside the root: the root's, once")

    def test_two_pads_are_unknown_and_no_session_is_no_pad(self):
        self.pad(self.base, "a")
        self.pad(self.base, "b")
        self.assertEqual(handoff_temp.places(self.chairs_root, "x1", 1, self.session), ([], "several"))
        self.assertEqual(handoff_temp.places(self.chairs_root, "x1", 1, None), ([], "none"))
        self.assertEqual(handoff_temp.places(self.chairs_root, "x1", 1, "../bad"), ([], "none"))

    def test_a_junction_on_the_way_is_unmeasurable_and_never_walked(self):
        elsewhere = self.dir / "elsewhere"
        self.pad(elsewhere, "real", size=900)
        (self.base / "claude").mkdir()
        self.junction(self.base / "claude" / "seg", elsewhere / "claude" / "real")
        found, pad = handoff_temp.places(self.chairs_root, "x1", 1, self.session)
        self.assertEqual([(p["kind"], p["links"], p["bytes"]) for p in found], [("pad", 1, 0)], "reported, not followed")
        self.assertTrue(handoff_temp.held(found[0]))

    def test_a_link_inside_the_root_is_counted_and_holds_it(self):
        self.fill(self.root / "tmp", 10)
        self.junction(self.root / "tmp" / "link", self.dir)
        (found, _) = handoff_temp.places(self.chairs_root, "x1", 1, self.session)
        self.assertEqual((found[0]["links"], handoff_temp.held(found[0])), (1, True))

    def test_held_is_over_the_floor_or_unmeasurable(self):
        base = {"bytes": 100, "links": 0, "unreadable": 0}
        self.assertEqual([handoff_temp.held(dict(base, **k)) for k in ({}, {"bytes": 101}, {"links": 1}, {"unreadable": 1})],
                         [False, True, True, True])

    def test_a_release_names_the_exact_path_and_a_disposition_in_one_text(self):
        path = r"C:\x\work\tmp\g10"
        self.assertTrue(handoff_temp.released(path, [f"{path} left for OC"]))
        self.assertTrue(handoff_temp.released(path, ["left for the owner: c:/x/work/tmp/g10, ok?"]), "slashes and case may differ")
        self.assertTrue(handoff_temp.released(path, [f"holding {path} as a blocker"]))
        self.assertIsNone(handoff_temp.released(path, [f"{path} is big"]), "no disposition")
        self.assertIsNone(handoff_temp.released(path, [r"C:\x\work\tmp\g100 left for OC"]), "a different path that starts the same")
        self.assertIsNone(handoff_temp.released(path, [f"left for OC", f"{path}"]), "the two must be in one text")
        self.assertEqual(handoff_temp.released(path, [f"{path} left for Desk"]), "left for desk", "the matched word comes back")

    def test_a_release_is_the_whole_path_token_on_its_right_edge(self):
        path = r"C:\x\work\tmp\g10"
        for text in (f"{path}/child left for OC", f"{path}\\child left for OC", f"{path}.bak left for OC", f"{path}-old blocker",
                     r"C:\x\work\tmp left for OC", f"{path}//child left for OC", f"{path}/../other left for OC",
                     f"{path}\\..\\other left for OC", f"{path}/./x blocker"):
            with self.subTest(text=text):
                self.assertIsNone(handoff_temp.released(path, [text]))
        for text in (f"{path}. left for OC", f'"{path}" blocker', f"({path}/) left for the owner", f"left for OC: {path}"):
            with self.subTest(text=text):
                self.assertTrue(handoff_temp.released(path, [text]))

    def sentinel_never_listed(self, top):
        """A target holding a 900-byte pad that no link must let the room enumerate: no place counts it, no pad is picked."""
        self.pad(top, size=900)
        found, pad = handoff_temp.places(self.chairs_root, "x1", 1, self.session)
        self.assertTrue(all(p["bytes"] != 900 for p in found), found)
        self.assertEqual(pad, "none")
        return found

    def test_a_junction_at_the_supplied_base_is_a_suspect_and_not_descended(self):
        elsewhere = self.dir / "elsewhere_base"
        elsewhere.mkdir()
        self.base.rmdir()
        self.junction(self.base, elsewhere)
        found = self.sentinel_never_listed(elsewhere)
        self.assertEqual([(p["kind"], p["path"], p["links"]) for p in found], [("pad", str(self.base), 1)])
        self.assertTrue(handoff_temp.held(found[0]))

    def test_a_junction_at_the_roots_tmp_is_reported_and_not_descended(self):
        elsewhere = self.dir / "elsewhere_tmp"
        elsewhere.mkdir()
        self.root.mkdir(parents=True)
        self.junction(self.root / "tmp", elsewhere)
        found = self.sentinel_never_listed(elsewhere)
        self.assertEqual([(p["kind"], p["links"]) for p in found], [("root", 1), ("pad", 1)])
        self.assertTrue(all(handoff_temp.held(p) for p in found))

    def test_a_junction_at_the_root_itself_is_reported_and_its_tmp_is_not_a_base(self):
        elsewhere = self.dir / "elsewhere_root"
        elsewhere.mkdir()
        self.root.parent.mkdir(parents=True)
        self.junction(self.root, elsewhere)
        found = self.sentinel_never_listed(elsewhere / "tmp")
        self.assertEqual([(p["kind"], p["links"], p["bytes"]) for p in found], [("root", 1, 0)])


class Settle(Rig):
    def test_a_small_root_is_recorded_with_no_obligation(self):
        self.fill(self.root / "tmp", 50)
        ev = self.settle()
        self.assertEqual((ev["meta"]["released"], [p["bytes"] for p in ev["meta"]["places"]], ev["meta"]["pad"]), ({}, [50], "none"))
        self.assertEqual(self.obligations(), [])

    def test_a_held_place_refuses_by_name_and_records_nothing(self):
        self.fill(self.root / "tmp", 500)
        before = len(self.log.since(0))
        with self.assertRaises(handoff_temp.Held) as r:
            self.settle(["a note about something else"])
        self.assertIn(str(self.root), str(r.exception))
        self.assertIn("does not ask you to clean it", str(r.exception))
        self.assertEqual(len(self.log.since(0)), before)

    def test_a_release_records_the_event_and_one_obligation_the_chair_owns(self):
        self.fill(self.root / "tmp", 500)
        ev = self.settle([f"{self.root} left for Desk to remove"])
        self.assertEqual(ev["meta"]["released"], {str(self.root): "left for desk"})
        (row,) = self.obligations()
        self.assertEqual((row["owner"], row["section"], row["temp_path"], row["lede"]), ("x1", "tobuild", str(self.root), f"temp {self.root}"))
        self.assertIn("released: left for desk", row["summary"])
        self.assertIn(chair_tmp.describe(ev["meta"]["places"][0]), row["summary"])

    def test_a_retry_reuses_the_first_snapshot_and_makes_no_second_row(self):
        self.fill(self.root / "tmp", 500)
        first = self.settle([f"{self.root} blocker"])
        self.fill(self.root / "tmp", 9000, "more.bin")                       # the root grew since: the snapshot stands
        again = self.settle([])                                              # and a retry needs no disposition text
        self.assertEqual((again["id"], len(self.obligations()), len(self.events("temp_block"))), (first["id"], 1, 1))

    def test_a_crash_between_the_event_and_its_row_is_repaired_on_retry(self):
        self.fill(self.root / "tmp", 500)
        with mock.patch.object(handoff_temp, "_ensure_rows", side_effect=RuntimeError("down")):
            with self.assertRaises(RuntimeError):
                self.settle([f"{self.root} left for OC"])
        self.assertEqual((len(self.events("temp_block")), self.obligations()), (1, []))
        self.settle([])
        self.assertEqual((len(self.events("temp_block")), len(self.obligations())), (1, 1))

    def test_a_row_since_closed_is_not_made_again(self):
        self.fill(self.root / "tmp", 500)
        self.settle([f"{self.root} left for OC"])
        board.record(self.log, self.store, "x1", ARC, "done", self.obligations()[0]["key"], {}, owner="x1")
        self.assertEqual(self.obligations()[0]["section"], "built")
        self.settle([])
        self.assertEqual(len(self.obligations()), 1)

    def test_an_unmeasurable_pad_holds_until_its_path_is_released(self):
        elsewhere = self.dir / "elsewhere"
        self.pad(elsewhere, "real")
        (self.base / "claude").mkdir()
        link = self.base / "claude" / "seg"
        self.junction(link, elsewhere / "claude" / "real")
        with self.assertRaises(handoff_temp.Held):
            self.settle()
        ev = self.settle([f"{link} left for the owner"])
        self.assertEqual(list(ev["meta"]["released"]), [str(link)])

    def test_the_obligation_closes_only_on_the_rooms_path_absence_receipt(self):
        self.fill(self.root / "tmp", 500)
        self.settle([f"{self.root} left for OC"])
        key = self.obligations()[0]["key"]
        with mock.patch.object(resolve, "_homes", return_value=[]):
            with self.assertRaisesRegex(mcp.ToolError, "still exists"):
                self.call(Principal("x1", 1), "board", {"op": "done", "key": key})
            shutil.rmtree(self.root)
            out = self.call(Principal("x1", 1), "board", {"op": "done", "key": key})
        self.assertEqual(out["temp_receipt"]["basis"], "path absent at close")


class AtHandoff(Rig):
    """The tool's seam: the refusal before the manifest, doc= and next= alike, and the rendered Temp block."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(config, "PHASES", self.ws / "phases.json")
        patch.start()
        self.addCleanup(patch.stop)
        self.room.render_handoff = lambda chair, g, nxt, oc: ledger.handoff_doc(self.log, self.store, ARC, chair, g, nxt,
                                                                                 str(self.ws), oc=oc)
        self.fill(self.root / "tmp", 500)

    def release(self):
        self.call(Principal("x1", 1), "note", {"ruling": f"{self.root} left for OC", "refs": ["room:1"]})

    def test_next_refuses_a_held_root_files_nothing_then_a_note_releases_it(self):
        with self.assertRaisesRegex(mcp.ToolError, "handoff: your temp holds"):
            self.call(Principal("x1", 1), "handoff", {"next": "go"})
        self.assertEqual((self.reqs.open_for("x1"), self.events("temp_block"), self.events(ledger.MANIFEST), self.obligations()),
                         ([], [], [], []))
        self.release()
        out = self.call(Principal("x1", 1), "handoff", {"next": "go"})
        text = pathlib.Path(self.reqs.get(out["request"])["doc"]["path"]).read_text(encoding="utf-8")
        self.assertIn("## Temp", text)
        self.assertIn(f"root {self.root}", text)
        self.assertIn(" · temp ", text)
        self.assertIn("OPEN", text)
        (block,), (manifest,) = self.events("temp_block"), self.events(ledger.MANIFEST)
        self.assertLess(block["seq"], manifest["seq"], "recorded before the first immutable manifest")
        self.assertEqual(len(self.obligations()), 1)

    def test_doc_gets_the_refusal_and_the_obligation_but_no_rendered_line(self):
        with self.assertRaisesRegex(mcp.ToolError, "handoff: your temp holds"):
            self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.release()
        out = self.call(Principal("x1", 1), "handoff", {"doc": self.doc()})
        self.assertEqual(self.reqs.get(out["request"])["doc"]["path"], self.doc())
        self.assertEqual((len(self.events("temp_block")), len(self.obligations())), (1, 1))

    def test_a_retried_handoff_adds_no_second_event_or_row(self):
        self.release()
        self.call(Principal("x1", 1), "handoff", {"next": "go"})
        self.room._settle_temp("x1", 1, self.occ.ref("x1"), "go again")      # the retry's own pass: no disposition text, same snapshot
        self.assertEqual((len(self.events("temp_block")), len(self.obligations()), len(self.events(ledger.MANIFEST))), (1, 1, 1))

    def test_the_temp_block_is_cut_to_its_quota(self):
        place = {"kind": "root", "path": "C:/" + "d" * 200, "bytes": 5, "files": 1, "newest": 0.0, "links": 0, "unreadable": 0}
        p = {"temp": [{"chair": "x1", "generation": 1, "places": [place] * 60, "pad": "found", "released": {}}]}
        lines, size = ledger._temp_block(p, "x1", 1)
        self.assertTrue(0 < size <= ledger.TEMP_BYTES, size)
        self.assertEqual(ledger._temp_block({"temp": []}, "x1", 1), ([], 0))


if __name__ == "__main__":
    unittest.main()
