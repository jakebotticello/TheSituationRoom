"""P40-1 (the owner 875245): the OC's response voice. state/voice.json holds one key from a fixed table; a bad file reads as the default
with source "error"; the OC's boot read carries the chosen voice's text once and the default adds nothing; no other chair's boot
read carries it; a changed choice is said once to the seated OC, and with no OC seated it says so.

    python -m unittest room.tests.test_voice
"""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, ledger, roomconfig, voice
from room.store import Store

ARC = "T_arc"
CONFIG = "".join(f'[chairs.{chair}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{arc}"\n'
                 for chair, role, arc in (("c1", "ENG", ARC), ("o1", "OC", ARC)))


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.path = self.root / "voice.json"
        patch = mock.patch.object(voice, "PATH", self.path)
        patch.start()
        self.addCleanup(patch.stop)
        was = roomconfig.freeze(roomconfig.parse(CONFIG))
        self.addCleanup(roomconfig.freeze, was)
        self.store, self.log = Store(), db.Log(self.root / "room.db")
        self.addCleanup(self.log.close)


class Settings(Fixture):
    def test_no_file_is_the_default_and_each_voice_round_trips(self):
        self.assertEqual(voice.settings(), {"voice": "default", "source": "default", "options": voice.OPTIONS})
        self.assertEqual([o["key"] for o in voice.OPTIONS], ["default", "simple_technical", "items_first"])
        for key in voice.VOICES:
            with self.subTest(key=key):
                voice.save(key)
                self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"voice": key})
                self.assertEqual((voice.settings()["voice"], voice.settings()["source"]), (key, "state"))

    def test_an_unknown_voice_is_refused_by_name_and_writes_nothing(self):
        for bad in ("loud", "", None, 5, ["items_first"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as e:
                    voice.save(bad)
                self.assertIn("voice must be one of", str(e.exception))
        self.assertFalse(self.path.exists())

    def test_a_file_that_cannot_be_trusted_reads_as_the_default_with_the_error_named(self):
        for text in ("{not json", "[]", '{"voice": "loud"}', '{"voice": 5}', '{"voice": "items_first", "x": 1}', "{}"):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                got = voice.settings()
                self.assertEqual((got["voice"], got["source"]), ("default", "error"))
                self.assertIn(str(self.path), got["error"])
                self.assertEqual(voice.boot_lines(), [], "a bad file never half-applies a voice")


class BootRead(Fixture):
    def test_the_default_adds_nothing_and_each_voice_lands_once_before_the_notes(self):
        plain = ledger.boot_slice(self.store, ARC)
        self.assertNotIn("Response voice", plain)
        voice.save("default")
        self.assertEqual(ledger.boot_slice(self.store, ARC), plain, "an explicit default boots byte-for-byte as no file")
        for key in ("simple_technical", "items_first"):
            with self.subTest(key=key):
                voice.save(key)
                text = ledger.boot_slice(self.store, ARC)
                self.assertEqual(text.count("## Response voice"), 1)
                self.assertEqual(text.count(voice.VOICES[key][1]), 1)
                self.assertLess(text.index("## Standing Orders"), text.index("## Response voice"))
                self.assertLess(text.index("## Response voice"), text.index("## Notes"))

    def test_no_other_chairs_boot_read_carries_it(self):
        voice.save("items_first")
        self.assertNotIn("Response voice", ledger.seat_slice(self.store, ARC, "c1") or "")


class Notice(Fixture):
    def test_a_change_is_said_once_to_the_seated_oc(self):
        out = voice.tell_oc(self.store, self.log, ARC, "items_first")
        self.assertEqual(out["to"], ["o1"])
        ev = self.store.events[out["told"]]
        self.assertEqual((ev["to"], ev["kind"], ev["meta"]["event"], ev["meta"]["voice"]), (["o1"], "say", "voice_changed", "items_first"))
        self.assertIn(voice.VOICES["items_first"][1], ev["body"])
        back = self.store.events[voice.tell_oc(self.store, self.log, ARC, "default")["told"]]
        self.assertIn("Back to your usual voice", back["body"])

    def test_with_no_oc_seated_nothing_is_recorded_and_it_says_so(self):
        before = len(self.store.events)
        out = voice.tell_oc(self.store, self.log, "Nobody_arc", "items_first")
        self.assertEqual(out["told"], None)
        self.assertIn("no OC is seated", out["why"])
        self.assertIn("at boot", out["why"])
        self.assertEqual(len(self.store.events), before)


if __name__ == "__main__":
    unittest.main()
