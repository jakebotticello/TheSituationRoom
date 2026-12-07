"""A landing produces one log-derived changelog; replay and a failed write keep its cursor honest."""
import hashlib
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from room import changelog, db, ledger, registry
from room.store import Store
from room.tests.registry_fixture import HISTORIC_TSAR, isolated_registry

ARC = "HARNESS_tsar"


class Landing(unittest.TestCase):
    def setUp(self):
        isolated_registry(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        self.log = db.Log(root / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.watch = changelog.Watch(self.log, self.store, self.repo, ARC)
        self.commit("first", "initial")

    def git(self, *args):
        done = subprocess.run(["git", *args], cwd=self.repo, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, content, subject):
        (self.repo / "code.txt").write_text(content, encoding="utf-8")
        self.git("add", "code.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def change(self, who="cc1", arc=ARC, line="Fixed a thing", key="oc#1"):
        """oc#188: a chair's change row, as the `change` tool writes it."""
        return ledger.record_change(self.log, self.store, who, 1, arc, ["ENG"], {"line": line, "key": key, "files": []})

    def markers(self, event):
        return self.store.bucket(("event", event))

    def test_the_cursor_is_the_logs_head_and_equals_the_whole_store_scan_it_replaced(self):
        old = lambda: max((ledger._rowid(e) or 0 for e in self.store.all_events()), default=0)       # noqa: E731
        self.assertEqual((self.watch._cursor(), old()), (0, 0))
        self.store.upsert_event({"id": "relay:A/x.md", "arc": ARC, "kind": "report", "from": "x", "to": ["oc"],
                                 "source": {"type": "relay"}, "meta": {}})                          # a relay file has no rowid
        self.change()
        db.record(self.log, self.store, frm="oc", to=["jake"], kind="say", arc=ARC, body="hi")
        self.assertEqual(self.watch._cursor(), self.log.head())
        self.assertEqual(self.watch._cursor(), old())
        self.assertGreater(self.watch._cursor(), 0)

    def list_done(self, title="Jobs", items=None, frm="room", arc=ARC, list_id="L1"):
        items = items if items is not None else [
            {"key": "a", "lede": "Apply to Acme", "state": "complete", "comment": "sent Tuesday"},
            {"key": "b", "lede": "Apply to Initech", "state": "defer", "comment": ""}]
        return db.record(self.log, self.store, frm=frm, to=["cc12", "oc"], kind="report", arc=arc,
                         body=f"list done: {title}",
                         meta={"event": changelog.LIST_DONE, "arc": arc, "id": list_id, "title": title,
                               "publisher": "cc12", "items": items})

    def fat_items(self, n=50):
        return [{"key": str(i), "lede": "L" * 300, "state": "complete", "comment": "C" * 300} for i in range(n)]

    def test_baseline_is_durable_and_one_poll_groups_commits_and_oc_notes(self):
        self.assertIsNone(self.watch.pass_())
        self.assertEqual(len(self.markers(changelog.BASELINE)), 1)
        self.assertEqual(list((self.repo / "canon").glob("**/*.md")), [])
        with mock.patch.object(self.watch, "_git", side_effect=AssertionError("no git on an unchanged ref")):
            self.assertIsNone(self.watch.pass_())
        row = self.change(line="Row for this arc")
        self.change("cc5", "another_arc", line="not this arc")
        ledger.record(self.log, self.store, "oc", "oc", 1, ARC, {"ruling": "a legacy OC note", "why": "x"}, ["room:1"])
        a = self.commit("second", "fix A")
        b = self.commit("third", "fix B")
        out = self.watch.pass_()
        path = pathlib.Path(out["path"])
        rendered = path.read_bytes()
        self.assertEqual(len(list(path.parent.glob("CHANGELOG_*.md"))), 1)
        self.assertIn(a.encode(), rendered)
        self.assertIn(b.encode(), rendered)
        self.assertIn(f"- {row['id']} · cc1 g1 · Row for this arc · unlanded · oc#1\n".encode(), rendered)
        self.assertNotIn(b"not this arc", rendered)
        self.assertNotIn(b"a legacy OC note", rendered)        # the OC-notes path is gone (oc#188)
        self.assertEqual(out["count"], 1)
        self.assertEqual(out["sha256"], hashlib.sha256(rendered).hexdigest())
        self.assertEqual(self.markers(changelog.RENDERED)[0]["meta"]["through"], out["through"])
        with mock.patch.object(self.watch, "_git", side_effect=AssertionError("no git on an unchanged ref")):
            self.assertIsNone(self.watch.pass_())
        self.assertEqual(len(self.markers(changelog.RENDERED)), 1)

        replayed = Store()
        db.replay(self.log, replayed)
        self.assertIsNone(changelog.Watch(self.log, replayed, self.repo, ARC).pass_())
        self.assertEqual(len(replayed.bucket(("event", changelog.BASELINE))), 1)
        self.assertEqual(len(replayed.bucket(("event", changelog.RENDERED))), 1)

    def test_a_change_row_committed_before_its_store_update_failed_is_still_rendered(self):
        """REV 188204/188243, oc 188272: ledger.change writes through db.record, so a change row can be committed to the log
        while the live-view update raises, and it is in no pending set. `through` comes from the log, so the rows must too."""
        self.watch.pass_()
        ok = self.change(line="published", key="oc#1")
        with mock.patch.object(self.store, "upsert_event", side_effect=RuntimeError("store down")):
            with self.assertRaises(RuntimeError):
                self.change(line="committed, never published", key="oc#2")
        self.assertEqual(len(ledger.change_rows(self.store, ARC)), 1)    # the Store never saw the second one
        self.assertEqual(len(self.log.since(0)), 3)                      # the baseline marker and both change rows
        self.commit("second", "fix A")
        head = self.log.head()                                           # before pass_ appends its own changelog_rendered row
        out = self.watch.pass_()
        text = pathlib.Path(out["path"]).read_text(encoding="utf-8")
        self.assertEqual((out["count"], out["through"]), (2, head))
        self.assertIn(ok["id"], text)
        self.assertIn("committed, never published", text)

    def test_a_rows_landing_mark_from_the_same_slice_gives_its_sha_and_the_fold_equals_change_rows(self):
        self.watch.pass_()
        row = self.change(line="landed one", key="oc#9")
        ledger.land(self.log, self.store, "desk", ARC, "abc123def456", [row["id"]])
        self.change(line="not landed", key="oc#10")
        self.commit("second", "fix A")
        out = self.watch.pass_()
        text = pathlib.Path(out["path"]).read_text(encoding="utf-8")
        self.assertIn(f"- {row['id']} · cc1 g1 · landed one · `abc123def456` · oc#9\n", text)
        self.assertIn("not landed · unlanded · oc#10\n", text)
        slice_ = self.log.since(0)
        named = lambda name: [e for e in slice_ if (e.get("meta") or {}).get("event") == name]      # noqa: E731
        self.assertEqual(ledger.fold_change_rows(named(ledger.CHANGE), named(ledger.LANDED), ARC),
                         ledger.change_rows(self.store, ARC))

    def test_failed_write_does_not_advance_and_the_next_poll_renders(self):
        self.watch.pass_()
        self.change()
        self.commit("second", "fix")
        with mock.patch.object(changelog.canon, "write_atomic", side_effect=OSError("disk full")):
            changelog.pass_safely(self.watch, self.store)
        self.assertIn("disk full", self.store.errors["changelog"]["detail"])
        self.assertNotIn("board", self.store.errors)
        self.assertEqual(self.markers(changelog.RENDERED), ())
        self.assertEqual(changelog.pass_safely(self.watch, self.store)["count"], 1)
        self.assertNotIn("changelog", self.store.errors)

    def test_readback_refuses_a_renderer_that_drops_one_change_row(self):
        self.watch.pass_()
        row = self.change()
        self.commit("second", "fix")
        with mock.patch.object(self.watch, "_render", return_value=("2026-09-27", b"# missing row\n", [row["id"]])):
            with self.assertRaisesRegex(changelog.ChangelogError, "change row id is missing"):
                self.watch.pass_()
        self.assertEqual(self.markers(changelog.RENDERED), ())
        self.assertEqual(self.watch.pass_()["count"], 1)

    def test_room_list_done_in_the_window_renders_and_nothing_else_does(self):
        self.list_done(title="before the baseline")
        self.watch.pass_()
        done = self.list_done()
        self.list_done(title="forged by a chair", frm="cc12")
        self.list_done(title="another arc", arc="another_arc")
        self.commit("second", "fix")
        out = self.watch.pass_()
        rendered = pathlib.Path(out["path"]).read_text(encoding="utf-8")
        section = rendered[rendered.index("## Lists completed"):]
        self.assertIn(f"- Jobs · list L1 · by cc12 · 1 complete · 1 deferred · 0 dismissed · {done['id']}\n", section)
        self.assertIn("  1. [complete] Apply to Acme\n     sent Tuesday\n  2. [defer] Apply to Initech\n", section)
        for gone in ("before the baseline", "forged by a chair", "another arc"):
            self.assertNotIn(gone, rendered)
        self.assertEqual((out["lists"], out["lists_shown"]), (1, 1))

    def test_a_long_lede_and_comment_are_cut_to_one_line(self):
        self.watch.pass_()
        self.list_done(items=[{"key": "a", "lede": "x" * 5000, "state": "complete",
                               "comment": "first\n## Injected heading\n" + "y" * 5000}])
        self.commit("second", "fix")
        rendered = pathlib.Path(self.watch.pass_()["path"]).read_text(encoding="utf-8")
        self.assertNotIn("\n## Injected", rendered)
        self.assertIn(f"  1. [complete] {'x' * 119}…\n", rendered)
        self.assertIn(f"     first ## Injected heading {'y' * (239 - 26)}…\n", rendered)

    def test_lists_stay_inside_their_budget_and_never_push_the_file_over(self):
        self.watch.pass_()
        lists = [self.list_done(title=f"list {i}", list_id=f"L{i}", items=self.fat_items()) for i in range(40)]
        self.commit("second", "fix")
        out = self.watch.pass_()
        rendered = pathlib.Path(out["path"]).read_bytes()
        section = rendered[rendered.index(b"\n## Lists completed"):]
        self.assertLessEqual(len(section), changelog.LISTS_BYTES)
        self.assertIn(f"more items; full at {lists[0]['id']}\n".encode(), section)
        self.assertTrue(section.endswith(f"- …39 more lists; full at {lists[1]['id']}\n".encode()))
        self.assertEqual((out["lists"], out["lists_shown"]), (40, 1))
        self.assertEqual(self.markers(changelog.RENDERED)[-1]["meta"]["lists_omitted_from"], lists[1]["id"])

        for i in range(60):                # commits and change rows already fill most of the file
            self.change(line=f"change {i} " + "r" * 200)
        self.list_done(title="late", list_id="L99", items=self.fat_items())
        self.commit("third", "fix again")
        out = self.watch.pass_()
        rendered = pathlib.Path(out["path"]).read_bytes()
        self.assertLessEqual(len(rendered), changelog.MAX_BYTES)
        self.assertIn(b"more items; full at ", rendered)

        self.assertEqual(changelog._lists_section(lists, 150), (b"", [], lists[0]["id"]))

    def test_readback_refuses_a_section_that_drops_a_shown_list(self):
        self.watch.pass_()
        done = self.list_done()
        self.commit("second", "fix")
        dropped = (b"\n## Lists completed\n- Jobs\n", [done["id"]], None)
        with mock.patch.object(changelog, "_lists_section", return_value=dropped):
            with self.assertRaisesRegex(changelog.ChangelogError, "shown list id is missing"):
                self.watch.pass_()
        self.assertEqual(self.markers(changelog.RENDERED), ())
        self.assertEqual(self.watch.pass_()["lists_shown"], 1)

    def test_a_landed_row_shows_its_sha_and_the_last_landing_wins(self):
        self.watch.pass_()
        row = self.change()
        self.commit("second", "fix")
        ledger.land(self.log, self.store, "dsk", ARC, "aaaaaaa1", [row["id"]])
        ledger.land(self.log, self.store, "dsk", ARC, "bbbbbbb2", [row["id"]])
        rendered = pathlib.Path(self.watch.pass_()["path"]).read_text(encoding="utf-8")
        self.assertIn(f"- {row['id']} · cc1 g1 · Fixed a thing · `bbbbbbb2` · oc#1\n", rendered)

    def test_a_flood_of_rows_is_cut_with_a_pointer_and_the_render_never_fails_or_retries(self):
        """The 9-30 failure: 40 KB of source made every render raise and re-run every board pass, forever."""
        self.watch.pass_()
        ids = [self.change(line=f"change {i} " + "w" * 200)["id"] for i in range(400)]
        for i in range(60):
            self.commit(f"second {i}", "a long commit subject " + "s" * 250)
        out = changelog.pass_safely(self.watch, self.store)
        self.assertNotIn("changelog", self.store.errors)
        rendered = pathlib.Path(out["path"]).read_bytes()
        self.assertLessEqual(len(rendered), changelog.MAX_BYTES)
        text = rendered.decode("utf-8")
        self.assertRegex(text, r"- …\d+ rows omitted: `rows kind=change`\n")
        shown = self.markers(changelog.RENDERED)[-1]["meta"]["rows_shown"]
        self.assertTrue(0 < shown < len(ids))
        self.assertIn(f"- {ids[shown - 1]} ·", text)
        self.assertNotIn(f"- {ids[shown]} ·", text)
        with mock.patch.object(self.watch, "_git", side_effect=AssertionError("no git once it rendered")):
            self.assertIsNone(self.watch.pass_())                  # the refstamp is stored: no retry churn

    def test_an_oversize_path_list_is_cut_too(self):
        self.watch.pass_()
        wide = self.repo / "wide"
        wide.mkdir()
        for i in range(200):
            (wide / f"a_very_long_file_name_{i}_{'x' * 60}.txt").write_text("x", encoding="utf-8")
        self.git("add", "wide")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "many files")
        rendered = pathlib.Path(self.watch.pass_()["path"]).read_bytes()
        self.assertLessEqual(len(rendered), changelog.MAX_BYTES)
        self.assertRegex(rendered.decode("utf-8"), r"- …\d+ paths omitted")

    def amend(self, content, subject):
        (self.repo / "code.txt").write_text(content, encoding="utf-8")
        self.git("add", "code.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "--amend", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def test_window_base_is_old_for_an_ancestor_and_the_merge_base_for_an_amended_head(self):
        """oc#293: --is-ancestor's exit 1 is a rewrite, not an error; any other git failure raises."""
        first = self.git("rev-parse", "HEAD")
        second = self.commit("second", "fix A")
        self.assertEqual(changelog.window_base(self.repo, first, second), first)
        self.assertEqual(changelog.window_base(self.repo, second, second), second)
        amended = self.amend("second, amended", "fix A, amended")
        self.assertEqual(changelog.window_base(self.repo, second, amended), first)       # second was replaced: the merge-base
        self.assertEqual(changelog.window_base(self.repo, amended, first), first)         # a pure rewind: the base is head itself
        with self.assertRaises(changelog.ChangelogError) as bad:
            changelog.window_base(self.repo, "0" * 40, amended)                              # a missing object is not a rewrite
        self.assertNotEqual(bad.exception.code, 1)
        self.git("checkout", "--orphan", "other")
        other = self.commit("unrelated", "unrelated root")
        with self.assertRaises(changelog.ChangelogError):
            changelog.window_base(self.repo, other, amended)                                 # no merge-base at all raises

    def test_a_render_after_main_was_amended_starts_at_the_merge_base_and_says_so_once(self):
        self.assertIsNone(self.watch.pass_())
        first = self.git("rev-parse", "HEAD")
        second = self.commit("second", "fix A")
        self.watch.pass_()
        amended = self.amend("second, amended", "fix A, amended")
        out = self.watch.pass_()
        meta = self.markers(changelog.RENDERED)[-1]["meta"]
        self.assertEqual((meta["old"], meta["base"], meta["head"], meta["commits"]), (second, first, amended, 1))
        text = pathlib.Path(out["path"]).read_text(encoding="utf-8")
        self.assertIn(f"Main was rewritten: this window starts at the merge-base {first[:12]}; the last render was of {second[:12]}", text)
        self.assertIn(f"main {first[:12]}..{amended[:12]}", text)
        self.assertIn("main was rewritten", self.markers(changelog.RENDERED)[-1]["body"])
        count = len(self.markers(changelog.RENDERED))
        self.assertIsNone(self.watch.pass_())
        self.assertEqual(len(self.markers(changelog.RENDERED)), count)                        # the cursor moved: no repeat notice

    def test_a_pure_rewind_advances_the_cursor_with_an_empty_window(self):
        self.assertIsNone(self.watch.pass_())
        first = self.git("rev-parse", "HEAD")
        self.commit("second", "fix A")
        self.watch.pass_()
        self.git("reset", "--hard", first)
        out = self.watch.pass_()
        self.assertIsNotNone(out)
        meta = self.markers(changelog.RENDERED)[-1]["meta"]
        self.assertEqual((meta["base"], meta["head"], meta["commits"]), (first, first, 0))
        self.assertIsNone(self.watch.pass_())

    def test_a_bad_object_still_fails_the_pass_loudly(self):
        self.assertIsNone(self.watch.pass_())
        self.commit("second", "fix A")
        self.watch.pass_()
        self.commit("third", "fix B")
        with mock.patch.object(changelog, "window_base", side_effect=changelog.ChangelogError("git merge-base exited 128: bad", 128)):
            with self.assertRaises(changelog.ChangelogError):
                self.watch.pass_()                                    # the pass calls the helper, and its failure is not hidden
        self.assertEqual(len(self.markers(changelog.RENDERED)), 1)

    def registry_file(self, *arcs):
        """A rooms.json holding tsar plus one room per arc, all on this repo (the first listed is the owner)."""
        root = pathlib.Path(self.tmp.name)
        path = root / "rooms.json"
        path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local")}):
            for arc in arcs:
                registry.create(f"Room {arc}", str(self.repo), arc=arc, path=path)
        return path

    def test_two_rooms_on_one_repo_write_two_changelog_files_and_a_lone_room_keeps_its_name(self):
        repo = self.repo.resolve()
        other_log = db.Log(pathlib.Path(self.tmp.name) / "other.db")
        self.addCleanup(other_log.close)
        one, two = changelog.Watch(self.log, self.store, repo, "arc_one"), changelog.Watch(other_log, Store(), repo, "arc_two")
        with mock.patch.object(registry, "PATH", self.registry_file("arc_one", "arc_two")):
            self.assertIsNone(one.pass_())
            self.assertIsNone(two.pass_())                       # each room's own baseline
            head = self.commit("second", "fix A")
            first, second = pathlib.Path(one.pass_()["path"]), pathlib.Path(two.pass_()["path"])
        self.assertEqual((first.name.endswith(f"_{head}_arc_one.md"), second.name.endswith(f"_{head}_arc_two.md")), (True, True))
        self.assertEqual(sorted(p.name for p in first.parent.glob("CHANGELOG_*.md")), sorted([first.name, second.name]))
        self.assertTrue(first.read_bytes() and second.read_bytes())
        lone = changelog.Watch(self.log, self.store, repo, "arc_alone")
        with mock.patch.object(registry, "PATH", self.registry_file("arc_alone")):
            self.assertIsNone(lone.pass_())
            head = self.commit("third", "fix B")
            self.assertEqual(pathlib.Path(lone.pass_()["path"]).name.split("_", 2)[2], f"{head}.md")      # today's name, no suffix


if __name__ == "__main__":
    unittest.main()
