"""New-seat allocation and ordinary remove/re-add preserve the room's identity boundary."""
import dataclasses
from unittest import mock

from room import __main__ as daemon
from room import bridge, config, db, guests, jsonstore, mcp, requests, roomconfig, seatreg, spawn, titles
from room.adapter import AdapterError
from room.occupancy import Occupancy
from room.seating import Seating
from room.store import Store
from room.tests.test_seatreg import Base


class NewIds(Base):
    def test_allocation_and_guest_collisions_use_one_series_across_vendors(self):
        events = Store()
        log = db.Log(self.tmp / "guests.db")
        self.addCleanup(log.close)
        namespace = guests.Guests(events, log, directory=self.tmp / "guests")
        namespace.add("engi2")
        namespace.add("engi4")
        namespace.revoke("engi4")
        self.seats.guest_names = lambda: namespace.names(strict=True)
        first = self.seats.apply("jake", "add", {"vendor": "claude", "roles": ["ENG"]})
        second = self.seats.apply("jake", "add", {"vendor": "codex", "roles": ["Engineer"]})
        self.assertEqual((first["seat"], second["seat"]), ("engi", "engi3"))
        before = self.path.read_bytes()
        for name in ("engi2", "engi4", "eng_cc", "eng_cx8", "rev_cc8", "eng_cc08", "engi1", "engi02"):
            with self.subTest(name=name), self.assertRaises(seatreg.SeatError):
                self.seats.apply("jake", "add", {"name": name, "vendor": "claude", "roles": ["ENG"]})
            self.assertEqual(self.path.read_bytes(), before)
        self.assertIn("cc1", roomconfig.current().chairs)
        self.assertIsNone(roomconfig.id_label("cc1"))

    def test_labels_addresses_and_remote_name_use_the_launch_vendor(self):
        self.seats.apply("jake", "add", {"name": "engi2", "vendor": "codex", "roles": ["ENG"]})
        cfg = roomconfig.current()
        self.assertEqual(roomconfig.id_label("engi2"), "ENGI2 [CX]")
        for address in ("engi2", "ENGI2", "ENGI2 [CX]", "engi2@" + config.ROOM_TAG):
            self.assertEqual(roomconfig.resolve_address(address), "engi2")
        self.assertTrue(all(roomconfig.CHAIR_ID.fullmatch(a.split("@", 1)[0])
                            for a in roomconfig.qualified_names("engi2")))
        alternate = dataclasses.replace(cfg, chairs={**cfg.chairs,
            "engi2": dataclasses.replace(cfg.chairs["engi2"], vendor="claude")})
        self.assertEqual(roomconfig.remote_label("engi2", alternate), "ENGI2-cc")
        remote = spawn.key(roomconfig.remote_label("engi2", cfg), 3)
        self.assertEqual(remote, "ENGI2-cx.g3")
        self.assertRegex(remote, r"^[A-Za-z0-9_.-]{1,64}$")


class RemoveReadd(Base):
    def setUp(self):
        super().setUp()
        self.log = db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.chairs = mcp.Chairs(self.tmp / "tokens.json")
        self.room = mcp.Room(self.store, self.log, config.ROOM_ARC, chairs=self.chairs)
        self.seating = Seating(self.tmp / "seating.json")
        self.occ = Occupancy(self.seating, self.adapters, self.chairs, self.room,
                             relay_seated=lambda _: False, stopper=lambda fn: fn())
        self.room.occupancy = self.occ
        self.room.guests = guests.Guests(self.store, self.log, directory=self.tmp / "guests")
        self.reqs = requests.Requests(self.room, self.occ, "http://127.0.0.1:1",
                                      path=self.tmp / "requests.json", docs=self.tmp / "docs")
        self.seats = seatreg.Seats(self.occ, self.adapters, lambda name, chair: ("adapter", name),
                                  lambda name, chair: self.dropped.append(name), self.record_event,
                                  path=self.path, errors=self.errs.__setitem__, **daemon.seat_services(self.room))
        self.seats.requests = self.reqs
        self.title_path = self.path.parent / "chair_titles.json"

    def record_event(self, to, body, meta):
        return db.record(self.log, self.store, frm="room", to=to, kind="system",
                         arc=config.ROOM_ARC, body=body, meta=meta)

    def mail(self, to):
        return db.record(self.log, self.store, frm="jake", to=to, kind="say",
                         arc=config.ROOM_ARC, body="mail remains in the log")

    def test_remove_readd_closes_only_direct_unread_mail_and_requires_fresh_start(self):
        self.check_remove_readd("engi")

    def test_legacy_remove_readd_requires_fresh_start_and_preserves_mail_boundary(self):
        self.check_remove_readd("eng_cc19")

    def check_remove_readd(self, name):
        self.seats.apply("jake", "add", {"name": name, "vendor": "claude", "roles": ["ENG"]})
        self.seating.update(name, session_id="old-session", generation=2, generation_high=4)
        titles.set_title(name, "old title", path=self.title_path)
        self.reqs._save({})
        data = {"requests": {}, "holds": {name: {"generation": 2, "session": "old-session"}}}
        jsonstore.write_atomic(self.reqs.path, data)
        direct = [self.mail([name]), self.mail([roomconfig.id_label(name)]),
                  self.mail([name + "@" + config.ROOM_TAG]), self.mail([name, "@ENG"])]
        read = self.mail([name])
        role, room, all_mail = self.mail(["@ENG"]), self.mail(["room"]), self.mail(["all"])
        bridge.deliver(self.store, self.log, name, config.ROOM_ARC, [direct[0]["id"]], "nudge")
        bridge.deliver(self.store, self.log, name, config.ROOM_ARC, [read["id"]], "batch")
        removed = self.seats.apply("jake", "remove", {"name": name})
        self.assertEqual(set(removed["closed_unread"]), {e["id"] for e in direct})
        self.assertEqual(set(self.store.events[removed["event"]]["meta"]["closed_unread"]),
                         {e["id"] for e in direct})
        self.assertIsNone(titles.of(name, path=self.title_path))
        self.assertNotIn(name, self.reqs._holds())
        self.assertTrue(self.seating.last(name)["fresh_required"])
        self.seats.apply("jake", "add", {"name": name, "vendor": "claude", "roles": ["ENG"]})
        with self.assertRaisesRegex(AdapterError, "cannot resume|start fresh"):
            self.occ.spawn(name, "http://127.0.0.1:1", resume=True)
        self.assertEqual(self.chairs.generations(name), set())
        self.assertEqual(self.occ._next_generation(name), 5)
        unread = {e["id"] for e in bridge.unread(self.store, name, bridge.NO_CUTOFF)}
        self.assertTrue(unread.isdisjoint({e["id"] for e in direct} | {read["id"]}))
        self.assertIn(role["id"], unread)
        self.assertIn(room["id"], unread)
        self.assertIn(direct[-1]["id"], {e["id"] for e in bridge.unread(self.store, "cc1", bridge.NO_CUTOFF)})
        self.assertIn(all_mail["id"], self.store.events)
        cfg, _ = seatreg.boot(self.toml, self.path)
        self.assertIn(name, cfg.chairs)

    def test_open_handoff_refuses_removal_before_cleanup(self):
        self.seats.apply("jake", "add", {"name": "engi", "vendor": "claude", "roles": ["ENG"]})
        before = self.path.read_bytes()
        for source in ("self", "cockpit", "lifecycle"):
            self.reqs._save({"rq-engi": {"id": "rq-engi", "chair": "engi", "kind": "handoff",
                                         "source": source, "state": "pending", "created_at": 1}})
            with self.subTest(source=source), mock.patch.object(self.occ, "revoke_stale") as revoke, \
                    mock.patch.object(titles, "set_title") as clear, \
                    mock.patch.object(bridge, "close_directed") as close:
                with self.assertRaisesRegex(seatreg.SeatError, "rq-engi|handoff"):
                    self.seats.apply("jake", "remove", {"name": "engi"})
                revoke.assert_not_called()
                clear.assert_not_called()
                close.assert_not_called()
                self.assertEqual(self.path.read_bytes(), before)
