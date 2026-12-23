"""P55-3 rank 3: a note's event may leave memory. ledger._Notes keeps what readers pick rows by; the text is read back
from the log for the rows shown. Every reader must answer as it does from a store that dropped nothing. A real log, store
and MCP room over a temp root, the cap scaled to 3; no pane or process is touched.

    python -m unittest room.tests.test_note_memory
"""
import itertools
import pathlib
import tempfile
import unittest
from unittest import mock

from room import db, drift, eviction, ledger, mcp, roomconfig
from room.occupancy import Principal
from room.store import Store, StoreError

ARC = "T_arc"
KEY = ("event", ledger.EVENT)
TOML = "".join(f'[chairs.{name}]\nvendor = "claude"\nroles = ["{role}"]\narc = "{ARC}"\n'
               for name, role in (("oc1", "OC"), ("e1", "ENG"), ("e2", "ENG")))


def evicting(log, store):
    with mock.patch.multiple(eviction, CAP=3, HYSTERESIS=0):
        eviction.register(store, log)
    return store


class NoteMemory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.addCleanup(roomconfig.freeze, roomconfig.freeze(roomconfig.parse(TOML)))
        self.store = evicting(self.log, Store())
        self.room = mcp.Room(self.store, self.log, ARC)

    def note(self, who, gen, ruling, **more):
        return self.room.call(Principal(who, gen), "note", {"ruling": ruling, "refs": ["room:1"], **more})["id"]

    def bulk(self, who="e1", gen=9, n=8):
        return [self.note(who, gen, f"bulk {i}") for i in range(n)]

    def mixed(self):
        ids = {"first": self.note("e1", 1, "first call", why="because"), "stale": self.note("e1", 2, "stale state")}
        ids["other"] = self.note("e2", 7, "e2 call")
        ids["none"] = self.room.call(Principal("e1", 3), "note", {"none": True})["id"]
        ids["old"] = self.note("e1", 3, "old ruling")
        ids["new"] = self.note("e1", 3, "replaces old", refs=[ids["old"]], supersedes=[ids["old"]])
        ids["tomb"] = self.room.call(Principal("e1", 4), "note", {"retire": [ids["stale"]]})["id"]
        ids["canon"] = self.note("oc1", 1, "promoted", canon="abc1234")
        self.note("oc1", 1, "after the promotion")
        self.room.call(Principal("e1", 5), "change", {"op": "record", "line": "a change", "files": ["a.py"]})
        ids["five"] = self.note("e1", 5, "this generation")
        self.bulk()
        self.bulk("e2", 7, 2)
        self.note("oc1", 2, "newest from the OC")
        return ids

    def whole(self):
        control = Store()
        db.replay(self.log, control)
        return control

    def answers(self, store):
        axes = ("all", "note", "change"), (None, "e1", "e2", "oc1"), (None, "ENG"), (False, True), (1, 3, 50)
        out = {}
        for kind, chair, role, history, limit in itertools.product(*axes):
            out[kind, chair, role, history, limit] = ledger.rows_view(store, ARC, chair, role, kind, history, limit)
        out["boot"] = ledger.boot_slice(store, ARC), ledger.boot_slice(store, ARC, notes=2)
        for chair, gen in (("e1", 1), ("e1", 5), ("e1", 9), ("e2", 7), ("oc1", 1)):
            p = ledger.project(store, ARC, own=(chair, gen))
            out["doc", chair, gen] = (ledger.render(p, chair, gen, "next"), ledger.digest(p, chair, gen),
                                      drift.claims(p, chair, gen, ""))
            out["seat", chair] = ledger.seat_slice(store, ARC, chair)
            out["noted", chair, gen] = ledger.noted(store, chair, gen), ledger.own_note_texts(store, chair, gen)
        return out

    def test_every_reader_answers_as_a_store_that_dropped_nothing(self):
        ids, control = self.mixed(), self.whole()
        for name in ("first", "old", "canon", "five"):
            self.assertNotIn(ids[name], self.store.events, f"{name} must be evicted or this proves nothing")
        with self.assertRaises(StoreError):
            self.store.bucket(KEY)
        want, got = self.answers(control), self.answers(self.store)
        for key in want:
            with self.subTest(key=key):
                self.assertEqual(got[key], want[key])
        self.assertIn("first call — because", [r["text"] for r in got["note", "e1", None, False, 50]["rows"]])
        self.assertEqual(got["noted", "e1", 1], (True, ["first call because"]))

    def test_a_relay_word_is_still_cut_at_an_evicted_promotion(self):
        canon = self.note("oc1", 1, "promoted", canon="abc1234")
        self.bulk("oc1", 1)
        for name, ts in (("before", "2000-01-01T00:00:00Z"), ("after", "2999-01-01T00:00:00Z")):
            self.store.upsert_event({"id": f"relay:{name}", "ts": ts, "arc": ARC, "from": "jake", "to": ["oc1"],
                                     "kind": "say", "subject": "", "body": name, "refs": [], "meta": {},
                                     "source": {"type": "relay_file"}})
        self.assertNotIn(canon, self.store.events)
        p = ledger.project(self.store, ARC)
        self.assertEqual(([j["body"] for j in p["jake"]], p["promoted"]["id"]), (["after"], canon))

    def test_a_successor_retires_an_evicted_note_and_another_chairs_is_still_refused(self):
        mine, theirs = self.note("e1", 1, "mine"), self.note("e2", 1, "theirs")
        self.bulk()
        self.bulk("e2", 9)
        self.assertFalse({mine, theirs} & set(self.store.events))
        self.room.call(Principal("e1", 2), "note", {"retire": [mine]})
        for bad in (theirs, "room:999999"):
            with self.subTest(bad=bad), self.assertRaisesRegex(mcp.ToolError, "your own notes"):
                self.room.call(Principal("e1", 2), "note", {"retire": [bad]})

    def test_a_note_the_log_lost_is_named_never_skipped(self):
        lost = self.note("e1", 1, "about to vanish")
        self.bulk()
        self.assertNotIn(lost, self.store.events)
        # the log is append-only, so the loss is played by its cold read leaving the row out
        real = self.log.get_many
        short = lambda rowids, *a: {r: e for r, e in real(rowids, *a).items() if r != int(lost[5:])}  # noqa: E731
        with mock.patch.object(self.log, "get_many", short):
            for read in (lambda: ledger.rows_view(self.store, ARC, "e1", kind="note", limit=50),
                         lambda: ledger.own_note_texts(self.store, "e1", 1),
                         lambda: ledger.owned(self.store, "e1", ARC, [lost])):
                with self.assertRaisesRegex(StoreError, lost):
                    read()
        self.store.cold = None
        with self.assertRaisesRegex(StoreError, "no cold reader"):
            ledger.own_note_texts(self.store, "e1", 1)

    def test_a_replay_folds_what_the_live_store_folded_and_upto_cuts_the_same_rows(self):
        self.mixed()
        replayed = evicting(self.log, Store())
        db.replay(self.log, replayed)
        self.assertEqual(replayed.eager("notes").by_arc, self.store.eager("notes").by_arc)
        control = self.whole()
        cut = ledger.project(control, ARC)["notes"][4]["id"]
        for store in (self.store, replayed):
            self.assertEqual(ledger.project(store, ARC, upto=int(cut[5:]))["notes"],
                             ledger.project(control, ARC, upto=int(cut[5:]))["notes"])

    def test_each_authors_newest_note_stays_in_memory(self):
        self.mixed()
        newest = {}
        for e in self.whole().bucket(KEY):
            newest[e["from"], e["arc"]] = e["id"]
        self.assertGreater(len(newest), 2)
        self.assertLessEqual(set(newest.values()), set(self.store.events))

    def test_only_an_immutable_room_note_line_is_evictable(self):
        ev = self.store.get(self.note("e1", 1, "shape"))
        self.assertIsNone(Store.evict_guard(ev, KEY))
        for word, bad in (("shape", dict(ev, kind="say")),
                          ("read_by", dict(ev, read_by=["e2"])),
                          ("relay_files", dict(ev, meta=dict(ev["meta"], relay_files=["x.md"]))),
                          ("not_room", dict(ev, source={"type": "relay_file"}))):
            with self.subTest(word=word):
                self.assertEqual(Store.evict_guard(bad, KEY), word)


if __name__ == "__main__":
    unittest.main()
