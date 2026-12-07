"""orch#335: seatreg's `rename` gives a vacant seat that was never started a new name, one atomic registry write."""
import json
import shutil
from unittest import mock

from room import config, jsonstore, roomconfig, seatreg, titles
from room.tests import test_seatreg as T


class Seating:
    def __init__(self):
        self.rows = {}

    def last(self, name):
        return self.rows.get(name)


class Chairs:
    def __init__(self):
        self.names = set()

    def minted(self, name):
        return name in self.names


class Requests:
    def __init__(self):
        self.open = {}

    def open_for(self, name):
        return self.open.get(name, [])


class ShippedSeed(T.unittest.TestCase):
    def test_a_new_room_seeds_its_oc_as_orch_with_the_orch_label(self):          # G106
        seed = roomconfig.load(config.REPO / "room" / "room.toml")
        self.assertEqual([n for n, c in seed.chairs.items() if "OC" in c.roles], ["orch"])
        self.assertEqual(list(seed.chairs), ["orch", "desk", "revw", "qc_a", "vali", "engi"])
        with mock.patch.object(roomconfig, "current", return_value=seed):
            self.assertEqual({n: roomconfig.id_label(n) for n in seed.chairs},
                             {"orch": "ORCH [CC]", "desk": "DESK [CC]", "revw": "REVW [CX]", "qc_a": "QC_A [CX]", "vali": "VALI [CC]", "engi": "ENGI [CC]"})


class Rename(T.Base):
    def setUp(self):
        super().setUp()
        self.occ.seating, self.occ.chairs = Seating(), Chairs()
        self.requests, self.mail = Requests(), {}
        self.seats.requests, self.seats.directed_mail = self.requests, lambda name: self.mail.get(name, [])
        self.seats.apply("jake", "add", {"vendor": "claude", "roles": ["ENG"]})       # engi: own tree, never started
        self.before = roomconfig.current().chairs["engi"]

    def test_a_vacant_never_started_seat_keeps_every_field_and_moves_its_adapter_and_folder(self):
        self.seats.apply("jake", "permission", {"name": "engi", "permission": "delete", "enabled": True})
        before = roomconfig.current().chairs["engi"]
        order = list(roomconfig.current().chairs)
        out = self.seats.apply("oc", "rename", {"name": "engi", "to": "engi3"})
        chairs = roomconfig.current().chairs
        self.assertEqual((out["op"], out["seat"], out["renamed_from"], out["by"]), ("rename", "engi3", "engi", "oc"))
        self.assertEqual(chairs["engi3"], before)
        self.assertEqual(list(chairs), [("engi3" if k == "engi" else k) for k in order], "the key keeps its place")
        self.assertEqual(self.on_disk(), set(chairs))
        self.assertEqual((sorted(self.adapters), self.dropped), (["engi3"], ["engi"]))
        self.assertTrue((config.CHAIRS_ROOT / "engi3" / "work").is_dir())
        self.assertFalse((config.CHAIRS_ROOT / "engi").exists())
        to, body, meta = self.rows[-1]
        self.assertEqual((to, meta["event"], meta["seat"], meta["old"], meta["new"]), (["room"], "seat_renamed", "engi3", "engi", "engi3"))
        self.assertIn("engi renamed to engi3", body)
        self.assertNotIn("folder_left", out)

    def test_a_seeded_seat_with_no_folder_reports_nothing_left_behind(self):          # f-r F1
        shutil.rmtree(config.CHAIRS_ROOT / "engi")
        out = self.seats.apply("jake", "rename", {"name": "engi", "to": "engi3"})
        self.assertNotIn("folder_left", out)
        self.assertIn("engi3", roomconfig.current().chairs)

    def test_a_populated_old_folder_is_kept_and_reported(self):
        (config.CHAIRS_ROOT / "engi" / "work" / "notes.txt").write_text("keep", encoding="utf-8")
        out = self.seats.apply("jake", "rename", {"name": "engi", "to": "engi3"})
        self.assertIn("left behind", out["folder_left"])
        self.assertTrue((config.CHAIRS_ROOT / "engi" / "work" / "notes.txt").exists())

    def test_the_oc_seat_takes_the_orch_stem_label_for_the_owner_and_for_the_steward(self):
        for by in ("jake", "steward"):
            with self.subTest(by=by):
                self.seats.apply(by, "rename", {"name": "oc", "to": "orch"})
                self.assertEqual(roomconfig.id_label("orch"), "ORCH [CC]")
                self.assertEqual(roomconfig.current().roles_of("orch"), ("OC",))
                self.assertNotIn("oc", roomconfig.current().chairs)
                self.seats.apply(by, "rename", {"name": "orch", "to": "oc"})           # put the fixture back for the next principal
        self.assertEqual(roomconfig.id_label("oc"), "OC_cc")

    def test_authority(self):
        self.refused("oc", "rename", {"name": "oc", "to": "orch"}, 403, "own seat")        # an OC cannot rename the OC seat
        self.refused("engi", "rename", {"name": "cc1", "to": "engi3"}, 403, "holds no OC")
        self.seats.apply("steward", "rename", {"name": "engi", "to": "engi3"})
        self.assertIn("engi3", roomconfig.current().chairs)

    def test_a_seat_with_any_trace_is_refused_by_name_and_nothing_changes(self):
        self.occ.busy["engi"] = ["it has a current occupant"]
        self.occ.seating.rows["engi"] = {"chair": "engi"}
        self.occ.chairs.names.add("engi")
        self.requests.open["engi"] = [{"id": "r1"}]
        self.mail["engi"] = ["room:1"]
        titles.set_title("engi", "a title", path=str(self.path.with_name("chair_titles.json")))
        jsonstore.write_atomic(self.path.with_name("huddle.json"), {"ARC": {"members": ["engi"]}})
        with self.assertRaises(seatreg.SeatError) as cm:
            self.seats.apply("jake", "rename", {"name": "engi", "to": "engi3"})
        self.assertEqual(cm.exception.status, 409)
        for word in ("occupant", "seating record", "token", "open request", "title", "huddle", "unread"):
            self.assertIn(word, cm.exception.detail)
        self.assertEqual((set(roomconfig.current().chairs), self.adapters.keys()), ({"oc", "cc1", "occ", "cxc2", "engi"}, {"engi"}))
        self.assertEqual(self.on_disk(), set(roomconfig.current().chairs))
        self.assertTrue((config.CHAIRS_ROOT / "engi").exists())

    def test_each_trace_alone_refuses(self):
        traces = {"seating record": lambda: self.occ.seating.rows.update(engi={"chair": "engi"}),
                  "token": lambda: self.occ.chairs.names.add("engi"),
                  "open request": lambda: self.requests.open.update(engi=[{"id": "r1"}]),
                  "unread": lambda: self.mail.update(engi=["room:1"]),
                  "title": lambda: titles.set_title("engi", "t", path=str(self.path.with_name("chair_titles.json"))),
                  "huddle": lambda: jsonstore.write_atomic(self.path.with_name("huddle.json"), {"ARC": {"members": ["engi"]}}),
                  "occupant": lambda: self.occ.busy.update(engi=["it has a current occupant"])}
        for word, make in traces.items():
            with self.subTest(trace=word):
                make()
                self.refused("jake", "rename", {"name": "engi", "to": "engi3"}, 409, word)
                self.assertEqual(set(roomconfig.current().chairs) & {"engi", "engi3"}, {"engi"})
                self.assertEqual(list(self.adapters), ["engi"])
                self.occ.busy.clear(), self.occ.seating.rows.clear(), self.occ.chairs.names.clear(), self.requests.open.clear()
                self.mail.clear()
                self.path.with_name("chair_titles.json").unlink(missing_ok=True)
                self.path.with_name("huddle.json").unlink(missing_ok=True)
        self.seats.apply("jake", "rename", {"name": "engi", "to": "engi3"})          # the red control: clean, it passes

    def test_a_new_name_a_removed_seat_once_used_is_refused(self):          # revw 948650
        traces = {"seating record": lambda: self.occ.seating.rows.update(engi3={"chair": "engi3"}),
                  "token": lambda: self.occ.chairs.names.add("engi3"),
                  "open request": lambda: self.requests.open.update(engi3=[{"id": "r1"}]),
                  "unread": lambda: self.mail.update(engi3=["room:1"]),
                  "title": lambda: titles.set_title("engi3", "t", path=str(self.path.with_name("chair_titles.json"))),
                  "huddle": lambda: jsonstore.write_atomic(self.path.with_name("huddle.json"), {"ARC": {"members": ["engi3"]}})}
        for word, make in traces.items():
            with self.subTest(trace=word):
                make()
                self.refused("jake", "rename", {"name": "engi", "to": "engi3"}, 409, "cannot be the new name")
                self.assertEqual((set(roomconfig.current().chairs) & {"engi", "engi3"}, list(self.adapters)), ({"engi"}, ["engi"]))
                self.occ.seating.rows.clear(), self.occ.chairs.names.clear(), self.requests.open.clear(), self.mail.clear()
                self.path.with_name("chair_titles.json").unlink(missing_ok=True)
                self.path.with_name("huddle.json").unlink(missing_ok=True)
        self.seats.apply("jake", "rename", {"name": "engi", "to": "engi3"})          # the red control: clean, it passes

    def test_a_new_name_whose_folder_exists_is_refused_and_the_folder_is_left_alone(self):
        (config.CHAIRS_ROOT / "engi3" / "work").mkdir(parents=True)
        self.refused("jake", "rename", {"name": "engi", "to": "engi3"}, 409, "already exists")
        self.assertEqual((list(self.adapters), (config.CHAIRS_ROOT / "engi3" / "work").is_dir(), (config.CHAIRS_ROOT / "engi" / "work").is_dir()),
                         (["engi"], True, True))

    def test_a_daemon_that_cannot_check_refuses(self):
        self.seats.directed_mail = None
        self.refused("jake", "rename", {"name": "engi", "to": "engi3"}, 503, "cannot check")

    def test_bad_requests_are_refused_by_name(self):
        for req, status, word in (({"name": "engi"}, 400, "needs to"), ({"name": "engi", "to": "engi"}, 400, "already has that name"),
                                  ({"name": "engi", "to": "Engi3"}, 400, "lowercase"), ({"name": "engi", "to": "cc1"}, 409, "already a seat"),
                                  ({"name": "engi", "to": "engi_x"}, 400, "not a seat name"), ({"name": "engi", "to": "oc"}, 409, "already a seat"),
                                  ({"name": "engi", "to": "engi1"}, 400, "not a seat name"),
                                  ({"name": "nobody", "to": "engi3"}, 404, "not a seat"), ({"name": "engi", "to": "x", "role": "OC"}, 400, "does not take")):
            with self.subTest(req=req):
                self.refused("jake", "rename", req, status, word)
        self.assertEqual(set(roomconfig.current().chairs), {"oc", "cc1", "occ", "cxc2", "engi"})

    def test_a_failed_registry_write_changes_nothing_and_takes_the_new_folder_back(self):
        with mock.patch.object(seatreg, "_save", side_effect=OSError("disk")):
            self.refused("jake", "rename", {"name": "engi", "to": "engi3"}, 500, "not written")
        self.assertEqual((roomconfig.current().chairs["engi"], "engi3" in roomconfig.current().chairs), (self.before, False))
        self.assertEqual(list(self.adapters), ["engi"])
        self.assertEqual((self.dropped, (config.CHAIRS_ROOT / "engi3").exists(), (config.CHAIRS_ROOT / "engi" / "work").is_dir()),
                         (["engi3"], False, True))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["chairs"].keys(), {"oc", "cc1", "occ", "cxc2", "engi"})


class QueuedRename(T.Base):
    """G113 (P45-18): `rename oc -> orch at_boot=true` on a STARTED OC queues the marker chair_rename applies at the room's next boot.
    It changes nothing now: no registry write, no adapter move."""
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(config, "PROJECT", "dune")          # another project's room: not tsar, not the Steward
        patch.start()
        self.addCleanup(patch.stop)
        self.occ.seating, self.occ.chairs, self.requests = Seating(), Chairs(), Requests()
        self.seats.requests, self.seats.directed_mail = self.requests, lambda name: []
        self.occ.seating.rows["oc"] = {"chair": "oc", "generation": 4}          # started once
        self.marker = self.path.with_name("chair_rename.json")
        self.start = (dict(roomconfig.current().chairs), self.on_disk())

    def queue(self, by="jake", **over):
        return self.seats.apply(by, "rename", {"name": "oc", "to": "orch", "at_boot": True, **over})

    def unchanged(self, marker=False):
        self.assertEqual((self.marker.exists(), dict(roomconfig.current().chairs), self.on_disk()), (marker, *self.start))

    def test_a_started_oc_is_queued_never_renamed_and_nothing_moves_now(self):          # also the red control: clean, it passes
        for by in ("jake", "steward"):
            with self.subTest(by=by):
                out = self.queue(by)
                self.assertEqual((out["op"], out["seat"], out["to"], out["queued"], out["by"]), ("rename", "oc", "orch", True, by))
                self.assertNotIn("renamed_from", out)
                self.assertEqual(json.loads(self.marker.read_text(encoding="utf-8")), {"from": "oc", "to": "orch", "room": "dune"})
                self.unchanged(marker=True)
                to, body, meta = self.rows[-1]
                self.assertEqual((to, meta["event"], meta["old"], meta["new"]), (["room"], "seat_rename_queued", "oc", "orch"))
                self.assertIn("next boot", body)
                self.marker.unlink()

    def test_every_refusal_is_by_name_and_writes_nothing(self):
        def tsar(): return mock.patch.object(config, "PROJECT", "tsar")
        def stew(): return mock.patch.object(config, "PROJECT", "steward")
        def two_ocs(): return mock.patch.object(seatreg, "scoped_holders", return_value=("oc", "orch9"))
        cases = {
            "tsar's own room": (tsar, {}, 409, "tsar's OC is already orch"),
            "the Steward's room": (stew, {}, 409, "automatic"),
            "another seat": (None, {"name": "cc1"}, 400, "moves only the OC"),
            "another new name": (None, {"to": "chief"}, 400, "moves only the OC"),
            "not the sole OC": (two_ocs, {}, 409, "sole OC"),
            "an occupant": (lambda: self.occ.busy.update(oc=["it has a current occupant"]), {}, 409, "stop it first"),
            "an open request": (lambda: self.requests.open.update(oc=[{"id": "r1"}]), {}, 409, "open request r1"),
            "a pending handoff exchange": (lambda: self.occ.seating.rows["oc"].update(prev={"exchange": {"status": "pending"}}), {}, 409, "exchange is still pending"),
            "orch used before": (lambda: self.occ.chairs.names.add("orch"), {}, 409, "cannot be the new name"),
            "at_boot not a bool": (None, {"at_boot": "yes"}, 400, "true or false"),
        }
        for label, (make, over, status, word) in cases.items():
            with self.subTest(label):
                self.setUp()
                made = make() if make else None
                if hasattr(made, "__enter__"):
                    with made:
                        self.refused("jake", "rename", {"name": "oc", "to": "orch", "at_boot": True, **over}, status, word)
                else:
                    self.refused("jake", "rename", {"name": "oc", "to": "orch", "at_boot": True, **over}, status, word)
                self.unchanged()

    def test_a_second_request_and_an_oc_asking_for_itself_are_refused(self):
        self.queue()
        self.refused("jake", "rename", {"name": "oc", "to": "orch", "at_boot": True}, 409, "already queued")
        self.unchanged(marker=True)
        self.marker.unlink()
        self.refused("oc", "rename", {"name": "oc", "to": "orch", "at_boot": True}, 403, "own seat")
        self.unchanged()

    def test_without_at_boot_a_started_oc_is_still_refused_as_before(self):
        for req in ({"name": "oc", "to": "orch"}, {"name": "oc", "to": "orch", "at_boot": False}):
            with self.subTest(req=req):
                self.refused("jake", "rename", req, 409, "seating record")
                self.unchanged()
