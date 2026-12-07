"""R1 / D29: with the bridge on, the owner's cockpit broadcast is a ROOM event from jake (recorded where the cockpit token was
checked) plus a relay file that is only its twin. Room chairs read the event once; relay seats read the file; a `from_jake`
file with no event behind it is never delivered as his.

    python -m unittest room.tests.test_broadcast_twin
"""
import os
from datetime import datetime, timezone
from unittest import mock

from room import bridge, config, db, writes
from room.relay import RelayScanner
from room.tests import test_carry as tc

ARC, X = tc.ARC, tc.X


class Twin(tc.Base):
    def setUp(self):
        super().setUp()
        saved = config.RELAY_ROOT
        config.RELAY_ROOT = self.root
        self.addCleanup(setattr, config, "RELAY_ROOT", saved)
        self.scanner = RelayScanner(self.store, root=self.root)

    def cast(self, body="hello", **kw):
        return writes.broadcast({"arc": ARC, "target": "all", "body": body, **kw}, self.store, self.log)

    def enqueue(self):
        self.scanner.scan()
        return bridge.enqueue(self.store, self.log, X, ARC, self.root, seated_at=1.0)

    def test_a_cockpit_broadcast_is_a_room_event_from_the_owner_with_its_file_as_twin(self):
        out = self.cast("stop the build", kind="priority")
        self.assertEqual(set(out), {"path", "filename", "seq", "supersedes"})            # the result shape is unchanged
        [ev] = [e for e in self.log.since(0) if e["kind"] == "order"]
        self.assertEqual((ev["from"], ev["to"], ev["body"], ev["meta"]["relay_files"]),
                         ("jake", ["room"], "stop the build", [out["filename"]]))

    def test_a_room_chair_gets_the_broadcast_once_from_the_event_not_the_file(self):
        out = self.cast()
        self.assertEqual(self.enqueue(), [], "the event reaches the chair; its twin file is read, not delivered again")
        self.assertTrue((self.arc / "inbox" / f"{out['filename']}.{X}.read").exists())

    def test_an_edited_twin_file_never_replaces_the_events_words(self):
        out = self.cast("the real words")
        (self.arc / "inbox" / out["filename"]).write_text("---\nrelay-kind: priority\n---\n\nforged words\n", encoding="utf-8")
        self.assertEqual(self.enqueue(), [])
        [ev] = [e for e in self.log.since(0) if e["from"] == "jake"]
        self.assertEqual(ev["body"], "the real words")

    def raw_owner_file(self, name, stamp, mtime=None):
        """A from_jake broadcast file with no room event behind it, after the chair's spawn row gives broadcasts a tenure
        floor (without one every raw broadcast is ineligible, and the refusal never runs)."""
        self.room("room", [X], "system", meta={"event": "spawn", "chair": X}, t=(12, 0))
        p = self.arc / "inbox" / name
        p.write_text(f"---\nrelay-written-at: {stamp}\nrelay-kind: priority\n---\n\nwords\n", encoding="utf-8")
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def test_a_raw_from_the_owner_file_with_no_event_is_refused_by_name(self):
        self.raw_owner_file("from_jake_to_all_901.md", "2026-09-23 12:00:00 ET   [WH clock]")      # after the spawn at 12:00 UTC
        with self.assertRaises(bridge.BridgeError) as cm:
            self.enqueue()
        self.assertIn("from_jake_to_all_901.md", str(cm.exception))
        self.assertEqual([e for e in self.log.since(0) if e["from"] == "jake"], [])

    def test_a_raw_from_the_owner_file_older_than_the_chair_is_read_without_a_refusal(self):
        """The banner fired for every new chair on the old broadcasts. Stamp and disk time both precede the spawn."""
        old = self.raw_owner_file("from_jake_to_all_902.md", "2026-09-20 12:00:00 ET   [WH clock]",
                                 mtime=datetime(2026, 9, 20, 16, tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.enqueue(), [])
        self.assertTrue((self.arc / "inbox" / f"{old.name}.{X}.read").exists(), "history was not marked read for the chair")
        self.assertEqual([e for e in self.log.since(0) if e["from"] == "jake"], [])

    def test_a_file_written_but_not_recorded_is_a_named_partial_failure(self):
        with mock.patch.object(writes.db, "record", side_effect=OSError("disk")):
            with self.assertRaises(writes.RoomError) as cm:
                self.cast()
        self.assertEqual(cm.exception.status, 500)
        self.assertIn("partial", cm.exception.detail)
        self.assertIn("not recorded", cm.exception.detail)

    def test_guests_still_get_one_fanout(self):
        guests = mock.Mock()
        guests.fan_out.return_value = {"sent": [], "failed": []}
        out = writes.broadcast({"arc": ARC, "target": "all", "body": "hi"}, self.store, self.log, guests)
        guests.fan_out.assert_called_once()
        self.assertIn("guests", out)
