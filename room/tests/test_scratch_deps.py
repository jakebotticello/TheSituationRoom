"""tools/scratch_deps.py (P57-8, P57-7): which files in a `_scratch` folder does tracked text still name, and an item's closeout lists.

    python -m unittest room.tests.test_scratch_deps

Each test builds a throwaway git repo in a temp folder; nothing reads the real `_scratch`.
"""
import contextlib
import io
import os
import pathlib
import subprocess
import tempfile
import unittest

from tools import scratch_deps

ITEM = "_scratch/engi3/P9-1"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = pathlib.Path(tmp.name).resolve()
        subprocess.run(["git", "-C", str(self.repo), "init", "-q"], check=True)

    def track(self, rel, text):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "-f", "--", rel], check=True)

    def scratch(self, rel, text="x\n"):
        path = self.repo / ITEM / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_tool(self, *extra, folder=ITEM):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = scratch_deps.main([folder, "--repo", str(self.repo), *extra])
        return code, out.getvalue()


class Rows(Base):
    def test_each_form_of_a_literal_reference_names_the_file(self):
        self.track("a.py", f'P = "{ITEM}/fwd.json"\n')
        self.track("b.py", 'P = "_scratch\\\\engi3\\\\P9-1\\\\dbl.json"\n')
        self.track("c.py", "P = r'C:\\projects\\x\\_scratch\\engi3\\P9-1\\back.json'\n")
        for name in ("fwd.json", "dbl.json", "back.json", "free.json"):
            self.scratch(name)
        code, out = self.run_tool()
        rows = {line.split()[1]: line.split()[0] for line in out.splitlines() if line.startswith(("REFERENCED", "unreferenced"))}
        self.assertEqual(code, 1)
        self.assertEqual({k.rsplit("/", 1)[1]: v for k, v in rows.items()},
                         {"fwd.json": "REFERENCED", "dbl.json": "REFERENCED", "back.json": "REFERENCED", "free.json": "unreferenced"})
        self.assertIn("a.py:1", out)

    def test_a_document_only_cites_and_still_blocks(self):
        self.track("canon/x.md", f"see {ITEM}/note.md.\n")
        self.scratch("note.md")
        code, out = self.run_tool()
        self.assertEqual(code, 1)
        self.assertIn("CITED", out)
        self.assertNotIn("REFERENCED", out)

    def test_a_source_reference_outranks_a_document(self):
        self.track("canon/x.md", f"{ITEM}/n.md\n")
        self.track("s.py", f"'{ITEM}/n.md'\n")
        self.scratch("n.md")
        self.assertIn("REFERENCED", self.run_tool()[1])

    def test_a_directory_naming_covers_its_files_but_a_sibling_name_does_not(self):
        self.track("s.py", f"D = '{ITEM}/sub/'\nE = '{ITEM}/other/x.json'\n")
        self.scratch("sub/deep/a.txt")
        self.scratch("other/y.txt")
        self.scratch("other/x.json.bak")
        code, out = self.run_tool()
        got = {line.split()[1].lower().split(ITEM.lower() + "/")[1]: line.split()[0] for line in out.splitlines() if "/" in line and line[0] in "Ru"}
        # the named directory is ONE row with its count, not a row per file under it
        self.assertEqual(got, {"sub/": "REFERENCED", "other/y.txt": "unreferenced", "other/x.json.bak": "unreferenced"})
        self.assertIn("(1 files)", out)
        self.assertEqual(code, 1)

    def test_a_fake_path_in_a_test_names_nothing_real(self):
        self.track("t.py", "P = '_scratch/x.json'\nQ = '_scratch/<chair>/y'\nW = '_scratch/wt/<name>'\n")
        self.scratch("x.json")
        code, out = self.run_tool()
        self.assertEqual(code, 0, out)
        self.assertIn("1 files in", out)
        self.assertIn("0 named by tracked text", out)

    def test_the_folder_itself_named_blocks_every_file(self):
        self.track("canon/x.md", f"the work is in {ITEM}/\n")
        self.scratch("a.txt")
        self.scratch("b/c.txt")
        code, out = self.run_tool()
        self.assertEqual(code, 1)
        self.assertEqual(out.count("CITED"), 1)
        self.assertIn("(2 files)", out)

    def test_a_bad_folder_is_refused_and_nothing_is_read(self):
        (self.repo / "room").mkdir()
        self.assertEqual(self.run_tool(folder="room")[0], 2)
        self.assertEqual(self.run_tool(folder=ITEM)[0], 2)               # does not exist
        self.assertEqual(self.run_tool(folder=str(self.repo.parent))[0], 2)


class Closeout(Base):
    def test_every_entry_lands_in_exactly_one_list(self):
        self.track("s.py", f"'{ITEM}/used.json'\n")
        for name in ("used.json", "evidence.png", "scrap.txt", "misc/m.txt"):
            self.scratch(name)
        code, out = self.run_tool("--closeout", "--keep", "evidence.png,gone.txt")
        self.assertEqual(code, 1)
        lists, current = {}, None
        for line in out.splitlines():
            if line and line[0] != " " and line.split()[0] in ("PROTECTED", "KEPT", "REFERENCED", "DISPOSABLE"):
                current = line.split()[0]
                lists[current] = []
            elif line.startswith("  ") and current:
                lists[current].append(line.split()[0])
        self.assertEqual(lists, {"PROTECTED": ["misc"], "KEPT": ["evidence.png"], "REFERENCED": ["used.json"], "DISPOSABLE": ["scrap.txt"]})
        self.assertIn("WARNING: --keep names not in the folder: gone.txt", out)
        self.assertIn(f"trash source={self.repo / ITEM / 'scrap.txt'}", out)
        self.assertNotIn("used.json\n", out.split("trash source=")[-1])

    def test_a_referenced_child_keeps_its_top_directory(self):
        self.track("s.py", f"'{ITEM}/dir/needed.json'\n")
        self.scratch("dir/needed.json")
        self.scratch("dir/junk.txt")
        code, out = self.run_tool("--closeout")
        self.assertEqual(code, 1)
        self.assertNotIn("trash source=", out)
        self.assertIn("REFERENCED (1)", out)

    def test_an_all_disposable_folder_goes_as_one_entry_named_for_the_item(self):
        self.scratch("a.txt")
        self.scratch("b/c.txt")
        code, out = self.run_tool("--closeout")
        self.assertEqual(code, 0)
        self.assertEqual([l for l in out.splitlines() if l.startswith("trash source=")], [f"trash source={self.repo / ITEM}"])

    def test_a_kept_entry_that_is_also_named_is_kept_and_blocks_nothing(self):
        self.track("s.py", f"'{ITEM}/used.json'\n")
        self.scratch("used.json")
        self.scratch("scrap.txt")
        code, out = self.run_tool("--closeout", "--keep", "used.json")
        self.assertEqual(code, 0)                                         # exit 1 is an unkept, unprotected named entry
        self.assertIn("KEPT (1)\n  used.json", out)
        self.assertIn("REFERENCED (0)", out)
        self.assertEqual([l for l in out.splitlines() if l.startswith("trash source=")], [f"trash source={self.repo / ITEM / 'scrap.txt'}"])

    @unittest.skipUnless(os.name == "nt", "names match case-insensitively on Windows only")
    def test_keep_matches_and_the_missing_name_check_ignore_case_on_windows(self):
        self.scratch("Evidence.PNG")
        self.scratch("scrap.txt")
        code, out = self.run_tool("--closeout", "--keep", "evidence.png")
        self.assertEqual(code, 0)
        self.assertIn("KEPT (1)\n  Evidence.PNG", out)
        self.assertNotIn("WARNING: --keep names not in the folder", out)

    def test_an_all_disposable_folder_that_is_not_an_item_goes_one_entry_at_a_time(self):
        for rel in ("loose/a.txt", "loose/b/c.txt"):
            path = self.repo / "_scratch" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        code, out = self.run_tool("--closeout", folder="_scratch/loose")
        self.assertEqual(code, 0)
        self.assertEqual([l for l in out.splitlines() if l.startswith("trash source=")],
                         [f"trash source={self.repo / '_scratch' / 'loose' / n}" for n in ("a.txt", "b")])

    def test_a_mixed_close_warns_about_an_entry_without_the_item_prefix(self):
        self.scratch("keep.png")
        self.scratch("P9-1_run.log")
        self.scratch("scrap.txt")
        code, out = self.run_tool("--closeout", "--keep", "keep.png")
        self.assertEqual(code, 0)
        self.assertIn("scrap.txt", out.split("WARNING: no item prefix")[1])
        self.assertNotIn("P9-1_run.log", out.split("WARNING: no item prefix")[1])

    def test_nothing_in_the_protected_set_is_ever_disposable(self):
        for rel in ("wt/x/a.py", "qc/.venv/Scripts/ruff.exe", "chairs/c1/w.txt", "handoff/engi3_1.md", "desk/seam_receipts/a.json",
                    "push-bundles/r/o.bundle", "room.log", "engi3/misc/n.txt", "loose.txt"):
            path = self.repo / "_scratch" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        code, out = self.run_tool("--closeout", folder="_scratch")
        self.assertEqual(code, 0)
        self.assertIn("PROTECTED (8)", out)                              # the seven names, and engi3 for the misc folder below it
        self.assertEqual(out.split("DISPOSABLE (1)")[1].split()[0], "loose.txt")
        self.assertEqual([l for l in out.splitlines() if l.startswith("trash source=")], [f"trash source={self.repo / '_scratch' / 'loose.txt'}"])

    def test_a_tracked_file_naming_the_scratch_root_alone_blocks_nothing(self):
        self.track("scaffold.py", "DRAWERS = ['_scratch', 'trash']\n")
        self.scratch("a.txt")
        self.assertEqual(self.run_tool("--closeout", folder="_scratch")[0], 0)


if __name__ == "__main__":
    unittest.main()
