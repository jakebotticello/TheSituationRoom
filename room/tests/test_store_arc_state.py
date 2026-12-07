"""R2 arc state keeps room defaults and exposes configured project state."""
import pathlib
import tempfile
import unittest
from unittest import mock

from room import arcid, config, hidden_arcs
from room.store import Store


class StoreArcStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        patch = mock.patch.object(arcid, "PATH", self.root / "arc_identity.json")
        patch.start()
        self.addCleanup(patch.stop)
        patch_hidden = mock.patch.object(hidden_arcs, "PATH", self.root / "hidden_arcs.json")
        patch_hidden.start()
        self.addCleanup(patch_hidden.stop)
        self.repo = self.root / "repo"
        self.foundation = self.root / "foundation"
        self.repo.mkdir()
        self.foundation.mkdir()
        arcid.create("PROJECT_B", "Project B", repo_root=str(self.repo),
                     canon_foundation=str(self.foundation))
        self.store = Store()
        self.store.set_arcs([{"arc": "RELAY_ONLY", "writable": False}])

    def test_arc_rows_expose_configuration_and_paths(self):
        arcs = {row["arc"]: row for row in self.store.state()["arcs"]}
        self.assertEqual((arcs[config.ROOM_ARC]["configured"], arcs[config.ROOM_ARC]["repo_root"],
                          arcs[config.ROOM_ARC]["canon_foundation"]),
                         (True, str(config.PROJECT_DIR), str(config.CANON_SOURCES["tsar"]["foundation"])))
        self.assertEqual((arcs["PROJECT_B"]["configured"], arcs["PROJECT_B"]["repo_root"],
                          arcs["PROJECT_B"]["canon_foundation"]),
                         (True, str(self.repo), str(self.foundation)))
        self.assertEqual((arcs["RELAY_ONLY"]["configured"], arcs["RELAY_ONLY"]["repo_root"],
                          arcs["RELAY_ONLY"]["canon_foundation"], arcs["RELAY_ONLY"]["writable"]),
                         (False, None, None, False))

    def test_arc_snapshots_and_sse_keep_legacy_room_fields(self):
        events = self.store.subscribe()
        self.addCleanup(self.store.unsubscribe, events)
        self.store.set_tests([{"suite": "A"}])
        self.store.set_tests([{"suite": "B"}], arc="PROJECT_B")
        self.store.set_reviews({"due": ["A"]})
        self.store.set_reviews({"due": ["B"]}, arc="PROJECT_B")
        state = self.store.state()
        self.assertEqual(state["tests"], [{"suite": "A"}])
        self.assertEqual(state["reviews"], {"due": ["A"]})
        self.assertEqual(state["tests_by_arc"], {config.ROOM_ARC: [{"suite": "A"}],
                                                  "PROJECT_B": [{"suite": "B"}]})
        self.assertEqual(state["reviews_by_arc"], {config.ROOM_ARC: {"due": ["A"]},
                                                    "PROJECT_B": {"due": ["B"]}})
        published = [events.get_nowait() for _ in range(events.qsize())]
        self.assertEqual([name for name, _ in published],
                         ["tests", "tests_by_arc", "tests_by_arc", "reviews", "reviews_by_arc", "reviews_by_arc"])
        self.assertEqual(published[-1][1], state["reviews_by_arc"])

    def test_a_repeated_source_error_keeps_its_onset(self):
        clock = iter(["T1", "T2", "T3", "T4"])
        with mock.patch("room.store.utc_now", lambda: next(clock)):
            self.store.set_error("push_broker", "Refused: a")
            self.store.set_error("push_broker", "Refused: a")       # the same failure again: still since T1
            self.assertEqual(self.store.errors["push_broker"]["at"], "T1")
            self.store.set_error("push_broker", "Refused: b")       # a different failure is a new onset
            self.assertEqual(self.store.errors["push_broker"], {"detail": "Refused: b", "at": "T2"})
            self.store.set_error("push_broker", None)
            self.store.set_error("push_broker", "Refused: b")       # cleared, then failing again: a new onset
            self.assertEqual(self.store.errors["push_broker"]["at"], "T3")


if __name__ == "__main__":
    unittest.main()
