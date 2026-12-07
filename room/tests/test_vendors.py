"""P11-14 phase 1 (oc#241, Codex only): the candidate registry, the rollout plan and job, the launch row's `exe`, a generation's own
pins, and the `vendor_gen_ready` event. No binary is run and nothing is installed.

    python -m unittest room.tests.test_vendors
"""
import hashlib
import os
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from room import canon, codex, roomconfig, vendors
from room.occupancy import OccupantRef, Occupancy, Principal
from room.tests import codex_pin
from room.tests.test_canon import FakeAdapter, FakeRoom, Tree
from room.tests.universal_fixture import set_up as setUpModule, tear_down as tearDownModule

REL = pathlib.Path("node_modules") / "@openai" / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"


def fake_run(version="9.9.9", schema=b"{}", rc=0):
    """subprocess.run stand-in: `--version` prints the version; generate-json-schema writes the schema file."""
    def run(argv, **kw):
        if argv[-1] == "--version":
            return SimpleNamespace(returncode=rc, stdout=f"codex-cli {version}\n", stderr="")
        if "generate-json-schema" in argv:
            out = argv[argv.index("--out") + 1]
            (pathlib.Path(out) / codex.MANIFEST["schema_file"]).write_bytes(schema)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv[1:3] == ["view", "@openai/codex"]:
            return SimpleNamespace(returncode=rc, stdout=f"{version}\n", stderr="")
        raise AssertionError(argv)
    return run


class Registry(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "codex-room"
        exe = self.home / "9.9.9" / REL
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"MZ candidate")
        self.exe = exe
        patch = mock.patch.object(vendors, "REGISTRY", self.root / "vendor_candidates.json")
        patch.start()
        self.addCleanup(patch.stop)

    def reg(self, **kw):
        return vendors.register("9.9.9", fake_run(**kw), home=self.home)

    def test_register_records_the_binary_its_hash_and_its_schema_hash_under_a_derived_id(self):
        e = self.reg(schema=b'{"a":1}')
        digest = hashlib.sha256(b"MZ candidate").hexdigest().upper()
        self.assertEqual((e["id"], e["version"], e["exe"], e["exe_sha256"]),
                         (f"codex-9.9.9-{digest[:8].lower()}", "9.9.9", str(self.exe), digest))
        self.assertEqual(e["schema_sha256"], hashlib.sha256(b'{"a":1}').hexdigest().upper())
        self.assertTrue(roomconfig.EXE_ID.fullmatch(e["id"]))
        self.assertEqual([c["id"] for c in vendors.candidates()], [e["id"]])

    def test_register_refuses_a_missing_install_a_wrong_version_and_a_bad_name(self):
        with self.assertRaisesRegex(vendors.VendorError, "no side install"):
            vendors.register("1.2.3", fake_run(), home=self.home)
        with self.assertRaisesRegex(vendors.VendorError, "reports version"):
            self.reg(version="9.9.8")
        for bad in ("..\\x", "9.9", "9.9.9; calc", None):
            with self.assertRaisesRegex(vendors.VendorError, "not a version"):
                vendors.register(bad, fake_run(), home=self.home)

    def test_candidate_rechecks_the_disk_against_the_recorded_hash(self):
        e = self.reg()
        self.assertEqual(vendors.candidate(e["id"])["exe"], str(self.exe))
        self.exe.write_bytes(b"MZ tampered")
        with self.assertRaisesRegex(vendors.VendorError, "registered as"):
            vendors.candidate(e["id"])
        self.exe.unlink()
        with self.assertRaisesRegex(vendors.VendorError, "binary is gone"):
            vendors.candidate(e["id"])

    def test_an_unregistered_or_malformed_id_is_refused_never_resolved_as_a_path(self):
        with self.assertRaisesRegex(vendors.VendorError, "not a candidate id"):
            vendors.candidate(r"D:\evil\codex.exe")
        with self.assertRaisesRegex(vendors.VendorError, "not a registered candidate"):
            vendors.candidate("codex-1.0.0-00000000")

    def test_manifest_of_is_the_fleet_manifest_with_only_this_identitys_pins_changed(self):
        e = self.reg()
        m = vendors.manifest_of(e["id"])
        self.assertEqual((m["exe"], m["exe_sha256"], m["schema_sha256"]), (e["exe"], e["exe_sha256"], e["schema_sha256"]))
        for k in ("instructions", "schema_file"):
            self.assertEqual(m[k], codex.MANIFEST[k])
        self.assertNotEqual(m["exe"], codex.MANIFEST["exe"])

    def test_available_is_npms_latest_or_unknown_and_never_another_channel(self):
        with mock.patch.object(vendors.shutil, "which", return_value="npm.cmd"):
            self.assertEqual(vendors.available(fake_run(version="0.201.0")), "0.201.0")
            self.assertEqual(vendors.available(fake_run(rc=1)), "unknown")
            self.assertEqual(vendors.available(lambda *a, **k: SimpleNamespace(returncode=0, stdout="not a version", stderr="")),
                             "unknown")
        with mock.patch.object(vendors.shutil, "which", return_value=None):
            self.assertEqual(vendors.available(fake_run()), "unknown")

    def test_check_reports_installed_available_and_the_candidates(self):
        codex_pin.use(self)
        e = self.reg()
        with mock.patch.object(vendors.shutil, "which", return_value="npm.cmd"):
            got = vendors.check(fake_run(version="0.160.1"))["codex"]
        self.assertEqual((got["installed"], got["available"], got["candidates"]), ("0.160.1", "0.160.1", [e["id"]]))

    def test_with_no_pinned_build_check_reports_installed_unknown_and_runs_no_version_probe(self):
        e = self.reg()
        probes = []
        run = fake_run(version="0.160.1")
        with mock.patch.dict(codex.MANIFEST, {"exe": None}), mock.patch.object(vendors.shutil, "which", return_value="npm.cmd"):
            got = vendors.check(lambda argv, **kw: probes.append(argv) or run(argv, **kw))["codex"]
            self.assertIsNone(vendors.version_of(codex.MANIFEST["exe"], lambda *a, **k: probes.append(a)))
        self.assertEqual((got["pinned_exe"], got["installed"], got["candidates"]), (None, "unknown", [e["id"]]))
        self.assertEqual([p for p in probes if p[-1] == "--version"], [])

    def test_register_takes_the_machine_configs_codex_home_and_a_registered_build_passes_check_binary(self):
        with mock.patch.object(vendors, "CODEX_HOME", str(self.home)), mock.patch.dict(codex.MANIFEST, {"exe": None, "exe_sha256": None, "schema_sha256": None}):
            e = vendors.register("9.9.9", fake_run(schema=b'{"a":1}'))
            self.assertEqual(e["exe"], str(self.exe))
            manifest = vendors.manifest_of(e["id"])
            codex.check_binary(manifest)                                             # the person's own path, its own hash: no default pin needed
            codex.check_schema(manifest, run=fake_run(schema=b'{"a":1}'))

    def test_register_with_no_codex_home_refuses_by_name_and_touches_nothing(self):
        with mock.patch.object(vendors, "CODEX_HOME", None):
            with self.assertRaisesRegex(vendors.VendorError, "codex_home"):
                vendors.register("9.9.9", fake_run())
        self.assertEqual(vendors.candidates(), [])


class Plan(unittest.TestCase):
    def test_preflight_needs_the_retained_pin_evidenced_for_every_seat_model(self):
        seats = [{"chair": "a", "model": "gpt-6.1-sol"}, {"chair": "b", "model": "gpt-6-sol"}, {"chair": "c", "model": "mystery"}]
        problems = vendors.preflight(seats, "0.160.1")
        self.assertEqual(len(problems), 1, "gpt-6-sol ran on 0.160.1 (10-26-26), so it can roll back to it")
        self.assertTrue(problems[0].startswith("c:") and "no evidenced Codex version" in problems[0])
        self.assertEqual(vendors.preflight(seats[:2], "0.160.1"), [])
        self.assertEqual(vendors.preflight(seats[:2], "0.164.0"), [])
        self.assertEqual(len(vendors.preflight(seats[:1], "0.157.0")), 1, "gpt-6.1-sol is not evidenced on 0.157")

    def test_plan_picks_a_non_oc_non_desk_canary_and_moves_desk_alone_and_oc_last(self):
        seats = [{"chair": "oc", "roles": ["OC"]}, {"chair": "desk", "roles": ["DESK"]}, {"chair": "e1", "roles": ["ENG"]},
                 {"chair": "e2", "roles": ["ENG"]}, {"chair": "e3", "roles": ["ENG"]}, {"chair": "e4", "roles": ["ENG"]},
                 {"chair": "e5", "roles": ["ENG"]}, {"chair": "r", "roles": ["REV"]}]
        canary, batches = vendors.plan(seats)
        self.assertEqual(canary, ["e1"])
        self.assertEqual(batches, [["e2", "e3", "e4"], ["e5", "r"], ["desk"], ["oc"]])
        flat = [c for b in batches for c in b]
        self.assertEqual(sorted(flat + canary), sorted(s["chair"] for s in seats), "every seat moves exactly once")

    def test_a_seat_holding_both_oc_and_desk_moves_with_oc_never_beside_another_seat(self):
        canary, batches = vendors.plan([{"chair": "both", "roles": ["OC", "DESK"]}, {"chair": "e", "roles": ["ENG"]}])
        self.assertEqual((canary, batches), (["e"], [["both"]]))


class FakeOps:
    def __init__(self, seats=None, probe=None, ready=None, conflict=None):
        self._seats = seats or [{"chair": "e1", "roles": ["ENG"], "model": "gpt-6.1-sol"},
                                {"chair": "desk", "roles": ["DESK"], "model": "gpt-6.1-sol"},
                                {"chair": "oc", "roles": ["OC"], "model": "gpt-6.1-sol"}]
        self._probe, self._ready, self._conflict = {"ok": True} if probe is None else probe, ready or {}, conflict or {}
        self.moved, self.order = [], []

    def seats(self):
        return self._seats

    def retained_version(self):
        return "0.160.1"

    def probe(self, entry):
        self.order.append("probe")
        return self._probe

    def conflict(self, chair):
        return self._conflict.get(chair)

    def move(self, chair, cid):
        self.order.append(("move", chair))
        self.moved.append((chair, cid))

    def ready(self, chair, cid, since):
        return self._ready.get(chair, "ready")


class JobRun(unittest.TestCase):
    CID = "codex-9.9.9-deadbeef"

    def setUp(self):
        self.notes, self.now = [], [1000.0]
        patch = mock.patch.object(vendors, "candidate", return_value={"id": self.CID})
        patch.start()
        self.addCleanup(patch.stop)

    def job(self, ops):
        return vendors.Job(self.CID, ops, lambda kind, text: self.notes.append((kind, text)), clock=lambda: self.now[0])

    def run_to_end(self, job, limit=40):
        for _ in range(limit):
            if job.step() in ("done", "stopped"):
                break
        return job

    def test_a_clean_rollout_probes_first_then_moves_canary_batches_desk_and_oc_in_order(self):
        ops = FakeOps()
        job = self.run_to_end(self.job(ops))
        self.assertEqual(job.state, "done", job.why)
        self.assertEqual(ops.order, ["probe", ("move", "e1"), ("move", "desk"), ("move", "oc")])
        self.assertEqual(job.done, ["e1", "desk", "oc"])
        self.assertEqual([k for k, _ in self.notes], ["preflight", "probe", "moving", "batch_ready", "moving", "batch_ready",
                                                       "moving", "batch_ready", "done"])

    def test_nothing_moves_when_a_seat_has_no_evidenced_rollback(self):
        ops = FakeOps(seats=[{"chair": "e1", "roles": ["ENG"], "model": "mystery"}])
        job = self.run_to_end(self.job(ops))
        self.assertEqual((job.state, ops.order), ("stopped", []))
        self.assertIn("preflight", job.why)

    def test_a_failed_or_unknown_probe_blocks_every_move(self):
        for res in ({"ok": False}, {"ok": None}, {}):
            ops = FakeOps(probe=res)
            job = self.run_to_end(self.job(ops))
            self.assertEqual((job.state, ops.moved), ("stopped", []), res)
            self.assertIn("probe", job.why)

    def test_a_conflicting_transition_stops_before_that_batch_moves(self):
        ops = FakeOps(conflict={"desk": "a handoff is already open on this chair"})
        job = self.run_to_end(self.job(ops))
        self.assertEqual(job.state, "stopped")
        self.assertEqual([c for c, _ in ops.moved], ["e1"], "the canary moved, DESK did not")
        self.assertIn("desk: a handoff is already open", job.why)

    def test_a_failed_boot_stops_the_run_and_no_later_seat_moves(self):
        ops = FakeOps(ready={"e1": "failed:e1 generation 2 failed: no boot ack"})
        job = self.run_to_end(self.job(ops))
        self.assertEqual((job.state, [c for c, _ in ops.moved]), ("stopped", ["e1"]))
        self.assertIn("no boot ack", job.why)

    def test_a_seat_that_never_comes_back_stops_the_run_at_the_timeout(self):
        ops = FakeOps(ready={"e1": "pending"})
        job = self.job(ops)
        for _ in range(4):
            job.step()
        self.assertEqual(job.state, "wait")
        self.now[0] += vendors.MOVE_TIMEOUT_S + 1
        self.assertEqual(job.step(), "stopped")
        self.assertIn("did not come back", job.why)

    def test_a_stopped_job_stays_stopped_and_an_unexpected_error_is_a_named_stop(self):
        class Boom(FakeOps):
            def seats(self):
                raise RuntimeError("registry unreadable")
        job = self.job(Boom())
        self.assertEqual(job.step(), "stopped")
        self.assertIn("RuntimeError: registry unreadable", job.why)
        self.assertEqual(job.step(), "stopped")


class Ops(unittest.TestCase):
    CID = "codex-9.9.9-deadbeef"

    def setUp(self):
        chairs = {"cx1": roomconfig.Chair("codex", roles=("ENG",), models={"codex": "gpt-6.1-sol"}),
                  "cc1": roomconfig.Chair("claude", roles=("OC",))}
        self.cfg = SimpleNamespace(chairs=chairs, model_of=lambda c: (chairs[c].models or {}).get(chairs[c].vendor))
        self.occ = SimpleNamespace(ref=lambda chair, role="current": object() if role == "current" else None)
        self.targets = {}
        self.reqs = SimpleNamespace(target_for=lambda c: self.targets.get(c),
                                    set_target=lambda chair, vendor, models, launch, note=None, by=None: self.targets.update(
                                        {chair: {"vendor": vendor, "models": models, "launch": launch, "note": note, "by": by}}))
        self.events = []
        self.ops = vendors.RoomOps(lambda: self.cfg, self.occ, lambda: self.reqs, lambda: self.events, run=fake_run("0.160.1"))

    def test_seats_are_the_occupied_codex_seats_with_their_models(self):
        self.assertEqual(self.ops.seats(), [{"chair": "cx1", "roles": ["ENG"], "model": "gpt-6.1-sol"}])

    def test_seats_are_this_rooms_arc_only_and_a_none_arc_chair_is_still_this_rooms(self):
        self.cfg.chairs["cx2"] = roomconfig.Chair("codex", roles=("OC",), models={"codex": "gpt-6-sol"}, arc="jade_lab")
        self.cfg.chairs["cx3"] = roomconfig.Chair("codex", roles=("ENG",), models={"codex": "gpt-6.1-sol"}, arc=vendors.config.ROOM_ARC)
        self.assertIsNone(self.cfg.chairs["cx1"].arc)
        self.assertEqual([s["chair"] for s in self.ops.seats()], ["cx1", "cx3"], "jade_lab's seat is not swept into the rollout")

    def test_move_sets_the_pending_target_with_only_the_candidate_id_added(self):
        self.ops.move("cx1", self.CID)
        t = self.targets["cx1"]
        self.assertEqual(t["by"], "room", "a vendor-update target is never the owner's pick, so the promotion checks it")
        self.assertEqual(t["launch"]["exe"], self.CID)
        self.assertEqual({k: v for k, v in t["launch"].items() if k != "exe"}, roomconfig.chair_row(self.cfg.chairs["cx1"]))
        self.assertIn(self.CID, t["note"])
        self.assertNotIn("Jake", t["note"])

    def test_move_refuses_a_candidate_that_is_not_an_id(self):
        with self.assertRaises(roomconfig.RoomConfigError):
            self.ops.move("cx1", r"D:\evil\codex.exe")

    def test_conflict_sees_an_open_handoff_or_a_pending_target(self):
        self.assertIsNone(self.ops.conflict("cx1"))
        self.targets["cx1"] = {"vendor": "codex"}
        self.assertIn("pending target", self.ops.conflict("cx1"))
        self.targets.clear()
        self.occ.ref = lambda chair, role="current": object()
        self.assertIn("handoff is already open", self.ops.conflict("cx1"))

    def ev(self, chair, ts, event, **meta):
        return {"to": [chair], "ts": ts, "body": f"{event} body", "meta": dict(meta, event=event)}

    def test_ready_needs_a_vendor_gen_ready_for_this_chair_and_candidate_after_the_move(self):
        since = 1_800_000_000.0
        later, earlier = "2027-01-15T08:00:10Z", "2027-01-15T07:59:00Z"          # 1_800_000_000 = 2027-01-15T08:00:00Z
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending")
        active = self.ev("cx1", later, "occupant_activated", generation=3)
        self.events = [self.ev("cx1", earlier, "vendor_gen_ready", candidate=self.CID, generation=3), active]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending", "an older ready is not this move's")
        self.events = [self.ev("cx2", later, "vendor_gen_ready", candidate=self.CID, generation=3), active]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending", "another chair's")
        self.events = [self.ev("cx1", later, "vendor_gen_ready", candidate="codex-1.0.0-00000000", generation=3), active]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending", "another identity")
        self.events = [self.ev("cx1", later, "vendor_gen_ready", candidate=self.CID, generation=3), active]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "ready")

    def test_ready_joins_the_ready_event_and_the_promotion_by_generation_in_either_order(self):
        since, later = 1_800_000_000.0, "2027-01-15T08:00:10Z"
        up = self.ev("cx1", later, "vendor_gen_ready", candidate=self.CID, generation=3, promoted=False)
        self.events = [up]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending", "acked while the predecessor was busy")
        self.events = [up, self.ev("cx1", later, "occupant_activated", generation=3)]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "ready", "the later promotion completes it, no second ready")
        self.events = [self.ev("cx1", later, "occupant_activated", generation=3), up]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "ready", "activation before ready")
        self.events = [up, self.ev("cx1", later, "occupant_activated", generation=4)]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending", "another generation's promotion")
        self.events = [self.ev("cx1", later, "vendor_gen_ready", candidate=self.CID),
                       self.ev("cx1", later, "occupant_activated")]
        self.assertEqual(self.ops.ready("cx1", self.CID, since), "pending", "missing generations never match each other")

    def test_ready_reports_a_failed_candidate_generation(self):
        self.events = [self.ev("cx1", "2027-01-15T08:00:10Z", "occupant_candidate_failed")]
        self.assertTrue(self.ops.ready("cx1", self.CID, 1_800_000_000.0).startswith("failed:"))


class Service(unittest.TestCase):
    def test_one_rollout_at_a_time_and_a_status_for_the_terminal(self):
        notes = []
        with mock.patch.object(vendors, "candidate", return_value={"id": "c"}):
            svc = vendors.Service(FakeOps(), lambda event, text, **meta: notes.append((event, meta.get("candidate"))))
            self.assertEqual(svc.status(), {"state": "none"})
            st = svc.start("codex-9.9.9-deadbeef", by={"chair": "oc", "generation": 3})
            self.assertEqual((st["state"], st["by"]), ("new", {"chair": "oc", "generation": 3}))
            with self.assertRaisesRegex(vendors.VendorError, "already"):
                svc.start("codex-9.9.9-deadbeef", by={"chair": "oc", "generation": 3})
            for _ in range(30):
                svc.pass_()
            self.assertEqual(svc.status()["state"], "done")
            self.assertEqual(notes[0][0], "vendor_started")
            svc.start("codex-9.9.9-deadbeef", by={"chair": "oc", "generation": 3})      # a finished job frees the slot


class LaunchRow(unittest.TestCase):
    def row(self, **kw):
        return dict({"vendor": "codex", "roles": ["ENG"]}, **kw)

    def test_exe_is_a_codex_candidate_id_and_nothing_else(self):
        c = roomconfig.parse_chair("cx1", self.row(exe="codex-0.200.0-0123abcd"))
        self.assertEqual(c.exe, "codex-0.200.0-0123abcd")
        for bad in (r"D:\x\codex.exe", "codex-0.200.0-NOTHEX!!", "../x", "", 7):
            with self.assertRaises(roomconfig.RoomConfigError, msg=repr(bad)):
                roomconfig.parse_chair("cx1", self.row(exe=bad))
        with self.assertRaises(roomconfig.RoomConfigError):
            roomconfig.parse_chair("cc1", {"vendor": "claude", "roles": ["ENG"], "exe": "codex-0.200.0-0123abcd"})

    def test_rows_without_exe_are_byte_for_byte_what_they_were_and_with_it_the_id_round_trips(self):
        plain = roomconfig.chair_row(roomconfig.parse_chair("cx1", self.row()))
        self.assertNotIn("exe", plain)
        pinned = roomconfig.chair_row(roomconfig.parse_chair("cx1", self.row(exe="codex-0.200.0-0123abcd")))
        self.assertEqual(pinned["exe"], "codex-0.200.0-0123abcd")
        self.assertEqual(roomconfig.chair_row(roomconfig.parse_chair("cx1", pinned)), pinned)

    def test_the_seat_registry_adds_seats_from_named_keys_so_a_request_cannot_carry_an_exe(self):
        from room import seatreg
        src = pathlib.Path(seatreg.__file__).read_text(encoding="utf-8")
        self.assertNotIn('req.get("exe")', src)
        self.assertNotIn('req["exe"]', src)


class OwnPins(unittest.TestCase):
    """A candidate generation checks and runs ITS binary and schema; the fleet's, and another identity's, are never reused."""

    def adapter(self, manifest):
        fleet = codex.Fleet(("cx1",), lambda c: "w", lambda *a, **k: {}, model_of=lambda c: "gpt-6.1-sol")
        return fleet, fleet.make("cx1", None, manifest)

    def test_a_candidate_adapter_checks_its_own_manifest_and_its_own_schema_once(self):
        m = {**codex.MANIFEST, "exe": r"D:\c\codex.exe"}
        fleet, a = self.adapter(m)
        with mock.patch.object(codex, "check_binary") as cb, mock.patch.object(codex, "check_schema") as cs:
            a._check()
            a._check()
        self.assertEqual([c.args[0] for c in cb.call_args_list], [m, m], "the binary every spawn")
        self.assertEqual([c.args[0] for c in cs.call_args_list], [m], "the schema once for this identity")
        self.assertFalse(fleet._schema_ok, "the fleet's own success is untouched")

    def test_a_candidate_never_borrows_the_fleets_schema_success(self):
        fleet, a = self.adapter({**codex.MANIFEST, "exe": r"D:\c\codex.exe"})
        fleet._schema_ok = True
        with mock.patch.object(codex, "check_binary"), mock.patch.object(codex, "check_schema") as cs:
            a._check()
        cs.assert_called_once()

    def test_an_adapter_without_a_manifest_is_the_fleets_check(self):
        fleet, a = self.adapter(None)
        with mock.patch.object(fleet, "check") as fc:
            a._check()
        fc.assert_called_once_with()

    def test_a_candidate_failing_its_hash_check_raises_codex_error_for_the_spawn(self):
        _, a = self.adapter({**codex.MANIFEST, "exe": r"D:\no\codex.exe"})
        with self.assertRaises(codex.CodexError):
            a._check()

    def test_current_adapter_rechecks_a_changed_exe_and_its_schema(self):
        first = {**codex.MANIFEST, "exe": r"D:\first\codex.exe", "schema_sha256": "A" * 64}
        second = {**codex.MANIFEST, "exe": r"D:\second\codex.exe", "schema_sha256": "B" * 64}
        selected = [first]
        fleet = codex.Fleet(("cx1",), lambda c: "w", lambda *a, **k: {},
                            manifest_of=lambda c: selected[0])
        current = fleet.adapter("cx1")  # the boot/live-add singleton, reused by recover and plain starts
        with mock.patch.object(codex, "check_binary") as binary, mock.patch.object(codex, "check_schema") as schema:
            current._check()
            selected[0] = second
            current._check()
            selected[0] = first
            current._check()
            selected[0] = codex.MANIFEST  # rollback to the fleet pin
            with mock.patch.object(fleet, "check") as pinned:
                current._check()
            pinned.assert_called_once_with()
        self.assertEqual([c.args[0] for c in binary.call_args_list], [first, second, first])
        self.assertEqual([c.args[0] for c in schema.call_args_list], [first, second, first])

    def test_target_adapter_uses_its_target_until_promotion_then_follows_the_row(self):
        target = {**codex.MANIFEST, "exe": r"D:\target\codex.exe"}
        current = {**codex.MANIFEST, "exe": r"D:\current\codex.exe"}
        selected = [current]
        fleet = codex.Fleet(("cx1",), lambda c: "w", lambda *a, **k: {},
                            manifest_of=lambda c: selected[0])
        a = fleet.make("cx1", manifest=target)
        self.assertIs(a._manifest(), target)
        selected[0] = codex.MANIFEST
        self.assertIs(a._manifest(), target, "the candidate has not promoted")
        a.promoted()
        self.assertIs(a._manifest(), codex.MANIFEST)


class GenReady(Tree):
    """occupancy.boot_ack records what a generation LAUNCHED: its accepted boot ack is its own-generation tool echo."""

    def setUp(self):
        super().setUp()
        self.room = FakeRoom(self._tmp.name)
        self.a = FakeAdapter()
        self.o = Occupancy(seating=None, adapters={"c1": self.a}, chairs=None, room=self.room,
                           canon=lambda chair, g: canon.manifest("proj", chair, g, sources=self.sources, folder=self.out))
        self.me = Principal("c1", 3)

    def events(self, name):
        return [e for e in self.room.store.events.values() if (e.get("meta") or {}).get("event") == name]

    def boot(self, echo, launch=None):
        ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, echo, launch=launch)
        self.o._set("c1", "current", ref)
        self.o.arm(ref, "ROOM IGNITION.")
        self.o.ignite("c1")
        self.assertEqual(self.o.boot_ack(self.me, self.o.booting("c1")["ack"]), {"booted": True})

    def test_a_generation_that_launched_a_candidate_records_the_binary_and_the_candidate(self):
        self.boot({"exe": {"path": r"D:\c\codex.exe", "sha256": "AB" * 32}}, launch={"exe": "codex-9.9.9-deadbeef"})
        (ev,) = self.events("vendor_gen_ready")
        self.assertEqual((ev["meta"]["generation"], ev["meta"]["exe"], ev["meta"]["exe_sha256"], ev["meta"]["candidate"]),
                         (3, r"D:\c\codex.exe", "AB" * 32, "codex-9.9.9-deadbeef"))

    def test_a_fleet_binary_generation_records_it_with_no_candidate(self):
        self.boot({"exe": {"path": r"D:\f\codex.exe", "sha256": "CD" * 32}})
        (ev,) = self.events("vendor_gen_ready")
        self.assertIsNone(ev["meta"]["candidate"])

    def test_a_generation_that_reports_no_exe_records_nothing(self):
        self.boot({})
        self.assertEqual(self.events("vendor_gen_ready"), [])

    def test_a_refused_ack_records_no_ready(self):
        ref = OccupantRef("c1", 3, "sess", {"dir": "x"}, {"exe": {"path": "p", "sha256": "s"}})
        self.o._set("c1", "current", ref)
        self.o.arm(ref, "ROOM IGNITION.")
        self.o.ignite("c1")
        self.assertEqual(self.o.boot_ack(self.me, "booted proj 4 " + "0" * 64)["booted"], False)
        self.assertEqual(self.events("vendor_gen_ready"), [])


if __name__ == "__main__":
    unittest.main()
