"""P56-2: the switchboard's and the Steward's ports are one machine setting (room/ports.py). Real sockets on ephemeral ports stand in for a
stranger holding a port; no test touches 8780 or 8781, the live host or the live LOCALAPPDATA.

    python -m unittest room.tests.test_ports
"""
import contextlib
import io
import json
import os
import pathlib
import socket
import tempfile
import unittest
from unittest import mock

from room import ports, registry
from room.tests.registry_fixture import HISTORIC_TSAR

NEVER = lambda port: False          # noqa: E731: a product proof that never proves
ALWAYS = lambda port: True          # noqa: E731


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        self.file = self.dir / "machine" / "ports.json"


class Setting(Base):
    def test_nothing_saved_reads_the_defaults(self):
        self.assertEqual(ports.load(self.file), {"switchboard": 8780, "steward": 8781})

    def test_save_writes_whole_reads_back_and_returns_what_the_file_holds(self):
        self.assertEqual(ports.save({"switchboard": 8771, "steward": 8772}, self.file, taken=set()), {"switchboard": 8771, "steward": 8772})
        self.assertEqual(json.loads(self.file.read_text()), {"switchboard": 8771, "steward": 8772})
        self.assertEqual(ports.load(self.file), {"switchboard": 8771, "steward": 8772})
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["ports.json"], "no temp file is left behind")

    def test_one_key_keeps_the_other_stored_value(self):
        ports.save({"switchboard": 8771, "steward": 8772}, self.file, taken=set())
        self.assertEqual(ports.save({"steward": 8775}, self.file, taken=set()), {"switchboard": 8771, "steward": 8775})
        self.assertEqual(ports.save({"switchboard": 8774}, self.file, taken=set()), {"switchboard": 8774, "steward": 8775})

    def test_an_unknown_key_is_refused_by_name_and_nothing_is_written(self):
        with self.assertRaisesRegex(ports.PortsError, "unknown key 'sterward'"):
            ports.save({"sterward": 8772}, self.file, taken=set())
        self.assertFalse(self.file.exists())

    def test_a_bad_value_is_refused_by_key_and_nothing_is_written(self):
        for values, said in (({"switchboard": "8771"}, "switchboard must be an integer"), ({"switchboard": True}, "switchboard must be an integer"),
                             ({"steward": 80}, "steward must be an integer from 1024"), ({"steward": 70000}, "steward must be an integer"),
                             ({"steward": 8780}, "cannot share port 8780"), ({"switchboard": 8787}, "switchboard 8787 belongs to a room"),
                             ({"steward": 8790}, "steward 8790 belongs to a room")):
            with self.subTest(values=values), self.assertRaisesRegex(ports.PortsError, said):
                ports.save(values, self.file, taken={8790})
        self.assertFalse(self.file.exists())

    def test_a_hand_edited_file_that_is_wrong_refuses_loudly_naming_itself(self):
        self.file.parent.mkdir(parents=True)
        for text, said in (("{", "is not valid JSON"), ('{"switchboard": 8771}', "missing key 'steward'"),
                           ('{"switchboard": 8771, "steward": 8772, "x": 1}', "unknown key 'x'"), ("[]", "must be an object")):
            self.file.write_text(text)
            with self.subTest(text=text), self.assertRaisesRegex(ports.PortsError, f"ports.json.*{said}|{said}"):
                ports.load(self.file)

    def test_the_cli_shows_sets_and_echoes_and_refuses_by_name(self):
        env = {"LOCALAPPDATA": str(self.dir)}
        with mock.patch.dict(os.environ, env), mock.patch.object(ports, "room_ports", return_value=set()):
            quiet = {"proofs": {"switchboard": NEVER, "steward": NEVER}, "free": lambda p: True}      # nothing is running
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(ports.main(["--set", "switchboard=8771"], **quiet), 0)
            self.assertEqual(json.loads(out.getvalue()), {"switchboard": 8771, "steward": 8781})
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(ports.main(["--show"], **quiet), 0)
            self.assertEqual(json.loads(out.getvalue()), {"switchboard": 8771, "steward": 8781})
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(ports.main(["--set", "bogus=8772"], **quiet), 1)
                self.assertEqual(ports.main(["--set", "steward=abc"], **quiet), 1)
            self.assertIn("unknown key 'bogus'", err.getvalue())
            self.assertIn("whole number", err.getvalue())

    def test_set_refuses_while_the_product_is_running_on_a_current_port_and_changes_nothing(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}), mock.patch.object(ports, "room_ports", return_value=set()):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = ports.main(["--set", "steward=8775"], proofs={"switchboard": ALWAYS, "steward": NEVER}, free=lambda p: False)
            self.assertEqual(code, 1)
            self.assertIn("the switchboard of this product holds (or may hold: it did not answer in time) its current port; stop the host first", err.getvalue())
            self.assertFalse(ports.path().exists())
            self.assertEqual(ports.main(["--set", "steward=8775"], proofs={"switchboard": NEVER, "steward": NEVER}, free=lambda p: False), 0,
                             "a stranger holding a port is not the product running: the change that moves away from it is allowed")


class Resolve(Base):
    def holder(self):
        """A real listening socket on an ephemeral port: a stranger holding it."""
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        return sock.getsockname()[1]

    def test_free_defaults_are_kept_and_nothing_is_written(self):
        out = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, taken=set(), free=lambda p: True)
        self.assertEqual((out["switchboard"], out["steward"], out["source"], out["changed"]), (8780, 8781, "default", False))
        self.assertFalse(self.file.exists())

    def test_a_port_held_by_the_product_is_kept(self):
        out = ports.resolve({"switchboard": ALWAYS, "steward": ALWAYS}, self.file, taken=set(), free=lambda p: False)
        self.assertEqual((out["switchboard"], out["steward"], out["changed"]), (8780, 8781, False))
        self.assertIn("held by this product", out["why"]["switchboard"])
        self.assertFalse(self.file.exists())

    def test_a_stranger_on_a_port_gets_a_new_saved_choice_and_the_other_port_is_untouched(self):
        busy = {8780}
        out = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, taken=set(), free=lambda p: p not in busy)
        self.assertEqual((out["switchboard"], out["steward"], out["source"], out["changed"]), (8770, 8781, "picked", True))
        self.assertIn("8780 is held by another program; picked 8770", out["why"]["switchboard"])
        self.assertEqual(ports.load(self.file), {"switchboard": 8770, "steward": 8781})

    def test_a_reinstall_reuses_the_saved_choice(self):
        ports.save({"switchboard": 8770, "steward": 8781}, self.file, taken=set())
        busy = {8780}
        out = ports.resolve({"switchboard": ALWAYS, "steward": NEVER}, self.file, taken=set(), free=lambda p: p not in busy)
        self.assertEqual((out["switchboard"], out["source"], out["changed"]), (8770, "saved", False))

    def test_a_proof_that_raises_is_a_stranger(self):
        def boom(port):
            raise OSError("reset")
        out = ports.resolve({"switchboard": boom, "steward": NEVER}, self.file, taken=set(), free=lambda p: p not in {8780})
        self.assertEqual(out["switchboard"], 8770)

    def test_a_pick_skips_room_ports_and_the_other_pick_and_stays_in_the_reserved_range(self):
        busy = {8780, 8781}
        out = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, taken={8770, 8771}, free=lambda p: p not in busy)
        self.assertEqual((out["switchboard"], out["steward"]), (8772, 8773))
        self.assertTrue(all(ports.PICK_FROM <= p <= ports.PICK_TO for p in (out["switchboard"], out["steward"])))

    def test_the_reserved_range_sits_below_the_rooms_and_below_creates_first_port(self):
        """P56-2 condition 5: a pick can never be a port registry.create hands out (its first is TSAR_PORT + 1), nor the Room's own."""
        self.assertLess(ports.PICK_TO, registry.TSAR_PORT)
        self.assertLess(ports.PICK_TO, registry.TSAR_PORT + 1)
        self.assertNotIn(registry.TSAR_PORT, range(ports.PICK_FROM, ports.PICK_TO + 1))

    def test_no_free_port_in_the_range_is_a_named_refusal_and_writes_nothing(self):
        with self.assertRaisesRegex(ports.PortsError, "switchboard: port 8780 is held by another program and no port from 8770 to 8786 is free"):
            ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, taken=set(), free=lambda p: p > 8786 or p == 8781)
        self.assertFalse(self.file.exists())

    def test_held_port_with_real_sockets_the_holder_is_never_kept(self):
        """The held-port control: the saved port is held by a real listener. The real probe sees it and a new port is chosen; a probe that cannot
        see the holder (what the old fixed-port code amounted to) keeps the held port, which is the failure this item fixes."""
        held = self.holder()
        self.file.parent.mkdir(parents=True)
        self.file.write_text(json.dumps({"switchboard": held, "steward": 8781}))
        self.assertFalse(ports._bindable(held), "control: the port really is held")
        blind = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, taken=set(), free=lambda p: True)
        self.assertEqual(blind["switchboard"], held, "a blind probe keeps the held port")
        out = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, taken=set(), free=lambda p: ports._bindable(p) or p == 8781)
        self.assertNotEqual(out["switchboard"], held)
        self.assertTrue(ports.PICK_FROM <= out["switchboard"] <= ports.PICK_TO)
        self.assertEqual(ports.load(self.file)["switchboard"], out["switchboard"])


class FreshMachine(Base):
    """P56-2 f-r F2: a machine with no rooms.json (nothing registered yet) installs with free ports AND with a held default (the tester's case)."""

    def test_free_defaults_never_read_the_registry(self):
        with mock.patch.object(ports, "room_ports", side_effect=ports.PortsError("registry unreadable")) as rooms:
            out = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, free=lambda p: True)
        rooms.assert_not_called()
        self.assertEqual((out["source"], out["changed"]), ("default", False))

    def test_a_held_default_with_no_registry_file_picks_a_port_and_saves_it(self):
        with mock.patch.object(registry, "PATH", self.dir / "no-such" / "rooms.json"):
            out = ports.resolve({"switchboard": NEVER, "steward": NEVER}, self.file, free=lambda p: p != 8780)
        self.assertEqual((out["switchboard"], out["steward"], out["source"]), (8770, 8781, "picked"))
        self.assertEqual(ports.load(self.file), {"switchboard": 8770, "steward": 8781})

    def test_no_registry_file_is_no_room_ports_but_an_unreadable_one_refuses(self):
        with mock.patch.object(registry, "PATH", self.dir / "no-such" / "rooms.json"):
            self.assertEqual(ports.room_ports(), set())
        bad = self.dir / "rooms.json"
        bad.write_text("{", encoding="utf-8")
        with mock.patch.object(registry, "PATH", bad), self.assertRaisesRegex(ports.PortsError, "room registry would not read"):
            ports.room_ports()


class Timeout(Base):
    """P56-2 f-r F3: a holder that does not answer in time may be this product still starting: refuse by name, save nothing, let --set through never."""

    def unprovable(self, port):
        raise ports.Unprovable(f"port {port} did not answer in time")

    def test_a_timeout_refuses_the_install_by_name_and_saves_nothing(self):
        with self.assertRaisesRegex(ports.Unprovable, "port 8780 did not answer in time"):
            ports.resolve({"switchboard": self.unprovable, "steward": NEVER}, self.file, taken=set(), free=lambda p: p != 8780)
        self.assertFalse(self.file.exists())

    def test_a_timeout_on_the_second_port_voids_a_pick_made_on_the_first(self):
        with self.assertRaises(ports.Unprovable):
            ports.resolve({"switchboard": NEVER, "steward": self.unprovable}, self.file, taken=set(), free=lambda p: p not in (8780, 8781))
        self.assertFalse(self.file.exists(), "nothing was saved: the pair is chosen whole or not at all")

    def test_any_other_error_is_still_a_stranger(self):
        def reset(port):
            raise ConnectionResetError("reset")
        out = ports.resolve({"switchboard": reset, "steward": NEVER}, self.file, taken=set(), free=lambda p: p != 8780)
        self.assertEqual(out["switchboard"], 8770)

    def test_set_refuses_while_a_holder_timed_out(self):
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir)}), mock.patch.object(ports, "room_ports", return_value=set()):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = ports.main(["--set", "steward=8775"], proofs={"switchboard": self.unprovable, "steward": NEVER}, free=lambda p: False)
            self.assertEqual(code, 1)
            self.assertIn("holds (or may hold: it did not answer in time) its current port", err.getvalue())
            self.assertFalse(ports.path().exists())


class Rooms(Base):
    def test_create_never_hands_a_room_the_saved_switchboard_or_steward_port(self):
        path = self.dir / "rooms.json"
        path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        project = self.dir / "proj"
        project.mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir / "local")}), \
                mock.patch.object(registry, "_port_free", return_value=True), \
                mock.patch.object(registry.ports, "load", return_value={"switchboard": 8788, "steward": 8789}):
            entry = registry.create("Proj", str(project), path=path)
        self.assertEqual(entry["port"], 8790)

    def test_an_unreadable_ports_file_refuses_a_create_by_name(self):
        path = self.dir / "rooms.json"
        path.write_text(json.dumps({"version": 1, "rooms": {"tsar": dict(HISTORIC_TSAR)}}), encoding="utf-8")
        project = self.dir / "proj"
        project.mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.dir / "local")}), \
                mock.patch.object(registry.ports, "load", side_effect=ports.PortsError("x ports.json is not valid JSON")):
            with self.assertRaisesRegex(registry.RegistryError, "ports.json is not valid JSON"):
                registry.create("Proj", str(project), path=path)


if __name__ == "__main__":
    unittest.main()
