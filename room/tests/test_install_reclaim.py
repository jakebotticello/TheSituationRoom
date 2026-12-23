"""P23-268: room.install --reclaim removes old installed releases from the app folder, keeps what a launch, the rollback, a running room
or the recency floor still needs, and proves each removal; an install and a reclaim never overlap."""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

from room import install, registry, switchboard_ctl

FILES = {"room/a.py": "v0\n", "room/run_room.vbs": "launcher\n", "room/restart_room.vbs": "helper\n", "web/x.js": "x\n",
         "room/guest_launch.py": "guest\n"}         # every fixture release ships the guest launcher, so none is kept as a pre-launcher release
DAY = 86400


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def junction(link, target):
    """A directory junction at `link`; a scanner may hold a fresh folder for a moment (WinError 32), so a few tries."""
    import _winapi
    for attempt in range(8):
        try:
            return _winapi.CreateJunction(str(target), str(link))
        except PermissionError:
            if attempt == 7:
                raise
            with contextlib.suppress(OSError):
                os.rmdir(link)                  # a refused attempt can leave the bare folder, and the retry would find it (WinError 183)
            time.sleep(0.5)


class Base(unittest.TestCase):
    """Six real installs, oldest first, made once per class into a template app folder; each test works on its own copy. shas[-1] is
    selected, the rest are old by the clock reclaim is given."""
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = pathlib.Path(tmp.name)
        cls.repo, cls.template = cls.base / "repo", cls.base / "template"
        cls.repo.mkdir()
        git(cls.repo, "init", "-b", "main")
        cls.shas = []
        stamp = time.time()
        for n in range(6):
            for name, text in {**FILES, "room/a.py": f"v{n}\n"}.items():
                path = cls.repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            git(cls.repo, "add", "-A")
            git(cls.repo, "commit", "-m", f"c{n}")
            sha = git(cls.repo, "rev-parse", "HEAD")
            install.install(sha, repo=cls.repo, root=cls.template)
            os.utime(cls.template / sha / "INSTALLED_REF", (stamp + n, stamp + n))      # a known order, whatever the clock said
            cls.shas.append(sha)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.root = self.tmp / "app"
        shutil.copytree(self.template, self.root)                    # copy2 keeps the marker times
        self.old = self.shas[:4]                                  # neither selected nor the rollback
        patcher = mock.patch.object(install, "RECENT_KEEP", 1)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_reclaim(self, **kw):
        kw.setdefault("keep", [self.shas[4]])
        kw.setdefault("live", {})
        kw.setdefault("now", time.time() + 30 * DAY)
        return install.reclaim(root=self.root, repo=self.repo, **kw)

    def present(self):
        return [sha for sha in self.shas if (self.root / sha).is_dir()]

    def kept(self, out):
        return {row["sha"]: row["reason"] for row in out["kept"]}


class Reclaim(Base):
    def test_a_dry_run_reports_the_old_releases_and_removes_nothing(self):
        out = self.run_reclaim()
        self.assertEqual((out["dry_run"], out["selected"]), (True, self.shas[5]))
        self.assertEqual([row["sha"] for row in out["would_remove"]], self.old)           # oldest first
        self.assertEqual(self.kept(out), {self.shas[5]: "selected (current.txt)", self.shas[4]: "named as the rollback (--keep)"})
        self.assertGreater(out["bytes"], 0)
        self.assertEqual(self.present(), self.shas)
        self.assertEqual((self.root / "current.txt").read_text(), self.shas[5] + "\n")
        self.assertIn("restart-recoverable", out["note"])

    def test_execute_removes_exactly_those_leaves_no_rename_behind_and_reports_what_it_measured(self):
        dry = self.run_reclaim()
        out = self.run_reclaim(execute=True)
        self.assertEqual([row["sha"] for row in out["removed"]], self.old)
        self.assertEqual(out["bytes"], dry["bytes"])
        self.assertEqual((out["errors"], out["cleanup_failed"]), ([], []))
        self.assertEqual(self.present(), self.shas[4:])
        self.assertEqual([name for name in os.listdir(self.root) if name.startswith(".gone-")], [])
        self.assertEqual(install.current(self.root)["ref"], self.shas[5])

    def test_the_rollback_must_be_named_and_installed_and_the_limit_is_a_small_whole_number(self):
        for bad in ({"keep": []}, {"keep": ["abc"]}, {"keep": ["0" * 40]}, {"limit": 0}, {"limit": 501}, {"limit": True}):
            with self.subTest(bad=bad), self.assertRaises(install.InstallError):
                self.run_reclaim(**bad)
        self.assertEqual(self.present(), self.shas)

    def test_a_release_a_running_room_reports_is_kept_with_that_reason(self):
        out = self.run_reclaim(live={self.shas[1]: "room tsar runs it"}, execute=True)
        self.assertEqual(self.kept(out)[self.shas[1]], "room tsar runs it")
        self.assertEqual(self.present(), [self.shas[1], *self.shas[4:]])

    def test_the_recency_floor_keeps_what_was_installed_lately_and_the_newest(self):
        out = self.run_reclaim(now=time.time())
        self.assertEqual(out["would_remove"], [])
        self.assertIn("installed within 7 days", set(self.kept(out).values()))
        out = self.run_reclaim(now=time.time() + 30 * DAY, keep=[self.shas[0]])
        self.assertEqual(self.kept(out)[self.shas[5]], "selected (current.txt)")
        self.assertNotIn(self.shas[0], [row["sha"] for row in out["would_remove"]])

    def test_the_limit_bounds_a_run_and_counts_what_it_did_not_look_at(self):
        out = self.run_reclaim(limit=2, execute=True)
        self.assertEqual([row["sha"] for row in out["removed"]], self.old[:2])
        self.assertEqual(out["not_examined"], 2)
        self.assertEqual(self.present(), self.shas[2:])


class PreLauncher(Base):
    """P23-270: a guest connector pasted before the stable launcher names a release folder, and the app config is outside the room, so a
    release without the launcher is kept, and only an explicit per-run flag (never --execute) lets a run remove one."""

    def test_a_release_installed_before_the_guest_launcher_is_kept_unless_the_run_says_otherwise(self):
        with mock.patch.object(install, "GUEST_SOURCE", "no_such_launcher.py"):             # none of the fixture releases ships this one
            out = self.run_reclaim()
            self.assertEqual({self.kept(out)[sha] for sha in self.old}, {install.PRE_LAUNCHER})
            self.assertEqual(out["would_remove"], [])
            out = self.run_reclaim(execute=True)                                           # --execute alone never lifts it
            self.assertEqual((out["removed"], self.present()), ([], self.shas))
            out = self.run_reclaim(pre_launcher=True, execute=True)
            self.assertEqual([row["sha"] for row in out["removed"]], self.old)
            self.assertEqual(self.present(), self.shas[4:])

    def test_a_release_that_ships_the_launcher_is_not_kept_for_that_reason(self):
        out = self.run_reclaim()
        self.assertNotIn(install.PRE_LAUNCHER, set(self.kept(out).values()))
        self.assertEqual([row["sha"] for row in out["would_remove"]], self.old)


class Candidates(Base):
    def put(self, sha, name, text="x"):
        path = self.root / sha / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_only_a_whole_exactly_recognised_release_is_removed(self):
        (self.root / self.shas[0] / "room" / "a.py").unlink()                             # incomplete
        self.put(self.shas[1], "room/extra.txt")                                          # a stranger
        self.put(self.shas[2], "room/__pycache__/a.cpython-313.pyc")                      # a run's bytecode: known
        out = self.run_reclaim(execute=True)
        kept = self.kept(out)
        self.assertRegex(kept[self.shas[0]], "incomplete: 1 payload files missing")
        self.assertRegex(kept[self.shas[1]], "unrecognized extras: room/extra.txt")
        self.assertEqual([row["sha"] for row in out["removed"]], [self.shas[2], self.shas[3]])
        self.assertEqual(self.present(), [self.shas[0], self.shas[1], *self.shas[4:]])

    def test_a_marker_that_names_another_sha_or_none_and_a_foreign_folder_are_kept_not_removed(self):
        marker = self.root / self.shas[0] / "INSTALLED_REF"
        before = os.lstat(marker)
        marker.write_text(self.shas[1] + "\n", encoding="ascii")
        os.utime(marker, ns=(before.st_atime_ns, before.st_mtime_ns))      # keep its age: a fresh mtime would make it "the newest" and kept for that
        (self.root / self.shas[1] / "INSTALLED_REF").unlink()
        (self.root / ".tmp-abc").mkdir()
        (self.root / "notes").mkdir()
        out = self.run_reclaim(execute=True)
        self.assertEqual(self.kept(out)[self.shas[0]], "its INSTALLED_REF does not name it")
        self.assertIn("no INSTALLED_REF", self.kept(out)[self.shas[1]])
        self.assertEqual(out["left_alone"], [".tmp-abc"])
        self.assertTrue((self.root / ".tmp-abc").is_dir() and (self.root / "notes").is_dir())
        self.assertEqual([row["sha"] for row in out["removed"]], [self.shas[2], self.shas[3]])

    def test_a_junction_inside_a_release_keeps_it_and_its_target_is_never_touched(self):
        aim = self.tmp / "aim"
        aim.mkdir()
        (aim / "keep.txt").write_text("keep", encoding="utf-8")
        junction(self.root / self.shas[0] / "web" / "j", aim)
        out = self.run_reclaim(execute=True)
        self.assertEqual(self.kept(out)[self.shas[0]], "it holds a link or junction")
        self.assertTrue((aim / "keep.txt").exists() and (self.root / self.shas[0]).is_dir())


class LinkedMarker(Base):
    def test_a_marker_that_is_a_junction_is_kept_and_never_read_through(self):
        aim = self.tmp / "aim"
        aim.mkdir()
        (aim / "keep.txt").write_text("keep", encoding="utf-8")
        marker = self.root / self.shas[0] / "INSTALLED_REF"
        marker.unlink()
        junction(marker, aim)
        with mock.patch.object(pathlib.Path, "read_text", side_effect=AssertionError("read through a link")):
            out = install._verify_release(self.repo, self.root, self.shas[0])
        self.assertEqual(out[0], "its INSTALLED_REF is not a plain file")
        out = self.run_reclaim(execute=True)
        self.assertEqual(self.kept(out)[self.shas[0]], "its INSTALLED_REF is not a plain file")
        self.assertTrue((aim / "keep.txt").exists() and (self.root / self.shas[0]).is_dir())


class Execute(Base):
    def test_a_folder_a_process_holds_is_kept_as_in_use_and_nothing_is_left_renamed(self):
        with mock.patch.object(install.os, "rename", side_effect=PermissionError(13, "Access is denied")):
            out = self.run_reclaim(execute=True)
        self.assertEqual(out["removed"], [])
        self.assertTrue(all(self.kept(out)[sha].startswith("in use:") for sha in self.old))
        self.assertEqual(self.present(), self.shas)
        self.assertEqual([name for name in os.listdir(self.root) if name.startswith(".gone-")], [])

    def test_a_delete_that_fails_after_the_rename_is_reported_apart_and_the_next_run_only_reports_the_leftover(self):
        with mock.patch.object(install, "_sweep", return_value="PermissionError: Access is denied"):
            out = self.run_reclaim(execute=True, limit=1)
        self.assertEqual(out["removed"], [])
        self.assertEqual([row["sha"] for row in out["cleanup_failed"]], [self.shas[0]])
        self.assertFalse((self.root / self.shas[0]).exists())                             # out of service at once
        leftover = [name for name in os.listdir(self.root) if name.startswith(".gone-")]
        self.assertEqual(len(leftover), 1)
        again = self.run_reclaim(execute=True, limit=1)
        self.assertEqual(again["left_alone"], leftover)                                   # reported, never deleted by a later run
        self.assertEqual([name for name in os.listdir(self.root) if name.startswith(".gone-")], leftover)

    def test_a_foreign_folder_with_the_gone_prefix_survives_a_run(self):
        foreign = self.root / ".gone-notes"
        foreign.mkdir()
        (foreign / "keep.txt").write_text("keep", encoding="utf-8")
        out = self.run_reclaim(execute=True)
        self.assertEqual(out["left_alone"], [".gone-notes"])
        self.assertTrue((foreign / "keep.txt").exists())
        self.assertEqual([row["sha"] for row in out["removed"]], self.old)

    def test_a_probe_that_fails_refuses_the_whole_run_before_anything_moves(self):
        with mock.patch.object(install, "live_refs", side_effect=install.InstallError("room x gave no usable identity")):
            with self.assertRaisesRegex(install.InstallError, "no usable identity"):
                install.reclaim(root=self.root, repo=self.repo, keep=[self.shas[4]], execute=True, now=time.time() + 30 * DAY)
        self.assertEqual(self.present(), self.shas)

    def test_a_selection_that_moves_mid_run_stops_it_before_the_next_rename(self):
        real, calls = install.current, []

        def moving(root):
            calls.append(1)
            return real(root) if len(calls) < 3 else {"ref": self.shas[0], "error": None}
        with mock.patch.object(install, "current", moving):
            out = self.run_reclaim(execute=True)
        self.assertEqual(len(out["removed"]), 1)
        self.assertRegex(out["errors"][0], "stopped before .*changed")
        self.assertRegex(out["errors"][-1], "current.txt changed during the run")
        self.assertEqual(self.present(), self.shas[1:])


class LiveRefs(unittest.TestCase):
    A, B, C = "a" * 40, "b" * 40, "c" * 40

    ROOMS = {"tsar": {"id": "tsar", "port": 8787}, "beta": {"id": "beta", "port": 8791}}

    SLOW = "a closed port Windows refuses only after ~2 s"

    def refs(self, answers, host=None, steward=None, rooms=None):
        """`answers` is {port: the /api/identity dict, or None for a refused port, or SLOW}; a value that is an exception is raised. SLOW
        is refused when the supplied timeout outlasts the 2 s Windows takes to refuse, and times out otherwise. `self.timeouts` keeps
        every timeout the probes were handed."""
        self.timeouts = []

        def identity(port, timeout):
            self.timeouts.append(timeout)
            answer = steward if port == 8781 else answers.get(port)
            if answer == self.SLOW:
                answer = None if timeout > 2.1 else TimeoutError("timed out")
            if isinstance(answer, Exception):
                raise answer
            return answer
        return install.live_refs(entries=lambda: self.ROOMS if rooms is None else rooms, health=lambda port: host, identity=identity)

    def test_a_refusal_that_takes_two_seconds_skips_and_every_probe_gets_the_longer_window(self):
        self.assertEqual(self.refs({8787: self.SLOW, 8791: self.SLOW}, steward=self.SLOW), {})
        self.assertEqual(self.timeouts, [switchboard_ctl.PROBE_S] * 3)
        self.assertGreater(switchboard_ctl.PROBE_S, 2.1)

    def test_a_real_hang_still_times_out_and_refuses_the_run_whatever_the_window(self):
        text = self.refusal({8787: self.SLOW, 8791: TimeoutError("timed out")})
        self.assertIn("room beta port 8791: timed out", text)
        self.assertNotIn("room tsar", text)

    def test_every_up_room_and_the_host_name_their_release(self):
        found = self.refs({8787: {"room_id": "tsar", "code_ref": self.A}, 8791: None}, host={"version": self.B}, steward={"code_ref": self.C})
        self.assertEqual(set(found), {self.A, self.B, self.C})
        self.assertEqual(found[self.A], "room tsar port 8787 runs it")

    def test_a_down_room_and_a_refused_port_run_nothing(self):
        self.assertEqual(self.refs({8787: None, 8791: None}), {})

    def test_an_answer_that_is_missing_or_names_no_sha_refuses_the_run(self):
        for answers in ({8787: TimeoutError("no answer"), 8791: None}, {8787: {"room_id": "other", "code_ref": self.A}, 8791: None},
                        {8787: {"room_id": "tsar", "code_ref": "unknown"}, 8791: None}):
            with self.subTest(answers=answers), self.assertRaises(install.InstallError):
                self.refs(answers)
        with self.assertRaises(install.InstallError):
            self.refs({8787: None, 8791: None}, host={"version": None})
        with mock.patch.object(switchboard_ctl, "_health", side_effect=switchboard_ctl.SwitchboardError("held by another")):
            with self.assertRaisesRegex(install.InstallError, "no usable identity"):
                install.live_refs(entries=lambda: {}, identity=lambda port, timeout: None)

    def refusal(self, answers, **kw):
        with self.assertRaises(install.InstallError) as caught:
            self.refs(answers, **kw)
        return str(caught.exception)

    def test_a_hung_port_is_named_with_its_room_and_port_and_the_other_probes_still_run(self):
        hung = urllib.error.URLError(TimeoutError("timed out"))
        text = self.refusal({8787: {"room_id": "tsar", "code_ref": self.A}, 8791: hung})
        self.assertIn("room beta port 8791: timed out", text)
        self.assertNotIn("room tsar", text)                                       # the healthy room is not blamed
        self.assertIn("nothing reclaimed", text)

    def test_every_failure_is_named_in_the_one_refusal_host_and_steward_included(self):
        host = switchboard_ctl.SwitchboardError("port 8780 did not answer /api/health cleanly (TimeoutError); not touching it")
        text = self.refusal({8787: {"room_id": "other", "code_ref": self.A}, 8791: {"room_id": "beta", "code_ref": "unknown"}},
                            steward=OSError("connection reset"))
        self.assertIn("room tsar port 8787: answers as 'other'", text)
        self.assertIn("room beta port 8791: is up but reports no full sha", text)
        self.assertIn("steward port 8781: bad answer (OSError: connection reset)", text)
        with mock.patch.object(switchboard_ctl, "_health", side_effect=host):
            with self.assertRaisesRegex(install.InstallError, r"host port 8780: bad answer \(SwitchboardError: .*\(TimeoutError\)"):
                install.live_refs(entries=lambda: {}, identity=lambda port, timeout: None)

    def test_a_refused_port_is_not_a_hang_and_a_registry_failure_is_its_own_refusal(self):
        self.assertEqual(self.refs({8787: None, 8791: None}), {})
        def broken():
            raise registry.RegistryError("rooms.json is not valid")
        with self.assertRaisesRegex(install.InstallError, "room registry would not read.*no room was asked"):
            install.live_refs(entries=broken, identity=lambda port, timeout: None)


class Lock(Base):
    def test_a_second_holder_is_refused_by_name_and_nothing_changes(self):
        with install._locked(self.root, "test"):
            with self.assertRaisesRegex(install.InstallError, "holds .*; reclaim refused"):
                self.run_reclaim(execute=True)
            with self.assertRaisesRegex(install.InstallError, "install refused"):
                install.install(self.shas[0], repo=self.repo, root=self.root)
        self.assertEqual(self.present(), self.shas)
        self.assertEqual(install.current(self.root)["ref"], self.shas[5])
        self.assertEqual(install.install(self.shas[0], repo=self.repo, root=self.root)["action"], "selected existing version")   # released


class Command(Base):
    def main(self, *argv):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            try:
                return install.main(list(argv)), err.getvalue()
            except SystemExit as exc:
                return exc.code, err.getvalue()

    def test_reclaim_flags_belong_together_and_a_missing_rollback_is_refused_by_name(self):
        self.assertEqual(self.main("--execute")[0], 2)
        self.assertEqual(self.main("--keep", "a" * 40)[0], 2)
        self.assertEqual(self.main("--reclaim", "somewhere")[0], 2)
        self.assertEqual(self.main("--reclaim", "--status")[0], 2)
        self.assertEqual(self.main("--pre-launcher")[0], 2)                       # a reclaim flag, never a plain install's
        code, err = self.main("--reclaim")
        self.assertEqual(code, 1)
        self.assertIn("--keep", err)


class AfterInstall(Base):
    """P23-268: a successful CLI install or accepted activation runs the reclaim itself, keeping the new and the previous version; it never
    fails the install and never lifts the pre-launcher guard. shas[4] is selected before the install, shas[5] is what the install selects."""

    def setUp(self):
        super().setUp()
        stamp = time.time() - 30 * DAY
        for n, sha in enumerate(self.shas):
            os.utime(self.root / sha / "INSTALLED_REF", (stamp + n, stamp + n))     # old by the real clock: the 7-day floor keeps none
        install._point(self.root, self.shas[4])
        resolved = {"switchboard": 8780, "steward": 8781, "source": "default", "why": {}, "changed": False}      # P56-2: no real port is probed
        for name, value in (("default_root", lambda: self.root), ("live_refs", lambda **kw: {}), ("_resolve_ports", lambda: resolved)):
            patcher = mock.patch.object(install, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(install.coderef, "ROOT", self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)

    def select_new(self, *args, **kwargs):
        install._point(self.root, self.shas[5])
        return {"sha": self.shas[5], "state": "accepted"}

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            code = install.main(list(argv))
        return code, (json.loads(out.getvalue()) if out.getvalue() else None), err.getvalue()

    def test_a_plain_install_reclaims_keeping_the_new_and_the_previous_and_reports_it_compactly(self):
        with mock.patch.object(install, "install", side_effect=self.select_new):
            code, result, _ = self.main(self.shas[5])
        report = result["reclaim"]
        self.assertEqual((code, report["removed"], report["kept"], report["errors"], report["cleanup_failed"]), (0, 4, 2, [], []))
        self.assertGreater(report["bytes"], 0)
        self.assertEqual(report["kept_by_reason"], {"selected (current.txt)": 1, "named as the rollback (--keep)": 1})
        self.assertIn("restart-recoverable", report["note"])                               # the accepted residual travels with the report
        self.assertEqual(self.present(), self.shas[4:])

    def test_an_accepted_activation_is_reclaimed_after_and_its_result_stands(self):
        with mock.patch.object(install, "activate", side_effect=self.select_new):
            code, result, _ = self.main(self.shas[5], "--restart", "alpha")
        self.assertEqual((code, result["state"], result["reclaim"]["removed"]), (0, "accepted", 4))
        self.assertEqual(self.present(), self.shas[4:])

    def test_a_failed_activation_runs_no_reclaim(self):
        with mock.patch.object(install, "activate", side_effect=install.InstallError("preflight refused")), \
                mock.patch.object(install, "reclaim") as reclaim:
            code, result, err = self.main(self.shas[5], "--restart", "alpha")
        self.assertEqual((code, result), (1, None))
        reclaim.assert_not_called()
        self.assertEqual(self.present(), self.shas)

    def test_a_refused_reclaim_never_fails_the_install(self):
        with mock.patch.object(install, "install", side_effect=self.select_new), \
                mock.patch.object(install, "live_refs", side_effect=install.InstallError("room alpha port 8801: timed out")):
            code, result, err = self.main(self.shas[5])
        self.assertEqual(code, 0)
        self.assertIn("timed out", result["reclaim"]["error"])
        self.assertIn("restart-recoverable", result["reclaim"]["note"])
        self.assertIn("reclaim after the install refused", err)
        self.assertEqual(self.present(), self.shas)
        self.assertEqual(install.current(self.root)["ref"], self.shas[5])

    def test_the_run_keeps_the_new_and_a_distinct_previous_and_never_asks_for_the_pre_launcher_lift(self):
        quiet = {"kept": [], "removed": [], "bytes": 0, "not_examined": 0, "cleanup_failed": [], "errors": [], "note": install.RESIDUAL}
        new, old = self.shas[5], self.shas[4]
        for previous, keep in ((old, [new, old]), (new, [new]), (None, [new])):
            with self.subTest(previous=previous), mock.patch.object(install, "reclaim", return_value=quiet) as reclaim:
                install._reclaim_after({"sha": new}, previous)
            reclaim.assert_called_once_with(keep=keep, execute=True, ports=None)

    def test_a_release_before_the_guest_launcher_survives_the_automatic_run(self):
        with mock.patch.object(install, "GUEST_SOURCE", "no_such_launcher.py"), mock.patch.object(install, "install", side_effect=self.select_new):
            code, result, _ = self.main(self.shas[5])
        self.assertEqual((code, result["reclaim"]["removed"]), (0, 0))
        self.assertEqual(result["reclaim"]["kept_by_reason"][install.PRE_LAUNCHER], 4)
        self.assertEqual(self.present(), self.shas)

    def test_status_and_a_manual_reclaim_run_no_post_step(self):
        with mock.patch.object(install, "_reclaim_after") as after:
            code, result, _ = self.main("--status")
            self.assertEqual((code, "reclaim" in result), (0, False))
            code, result, _ = self.main("--reclaim", "--keep", self.shas[4])
            self.assertEqual((code, result["dry_run"], "removed" in result), (0, True, False))
        after.assert_not_called()
        self.assertEqual(self.present(), self.shas)


if __name__ == "__main__":
    unittest.main()
