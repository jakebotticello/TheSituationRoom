"""G98: the on-demand memory sizing (memsize.read) on a synthetic Store: aggregates only, both attributions, the remainder named."""
import collections
import json
import os
import pathlib
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from room import db, memsize, projections, relay
from room.store import MAIL, Store


class MemSize(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = db.Log(pathlib.Path(tmp.name) / "room.db")
        self.addCleanup(self.log.close)
        self.store = Store()
        self.store.cold = self.log
        self.store.register_fold("mail", MAIL, projections._Mail)
        self.secret = "SECRET-BODY-TEXT"
        for n in range(6):
            db.record(self.log, self.store, frm="c1", to=["c9"], kind="say", arc="A", body=f"{self.secret} {n}" + "x" * 500)
        for n in range(4):
            db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc="A", body="b" * 300,
                      meta={"event": "wake_held", "chair": "c1"})

    def test_it_sizes_the_hot_events_both_ways_and_names_the_unattributed_rest(self):
        out = memsize.read(self.store, private_bytes=10_000_000)
        self.assertEqual(out["hot_events"], 10)
        by_key = {r["name"]: r for r in out["by_key_first_key_attribution"]}
        by_kind = {r["name"]: r for r in out["by_kind_meta_event"]}
        self.assertEqual((by_key["mail"]["rows"], by_key["event:wake_held"]["rows"]), (6, 4))
        self.assertEqual((by_kind["kind:say"]["rows"], by_kind["wake_held"]["rows"]), (6, 4))
        self.assertGreater(by_kind["kind:say"]["bytes"], 6 * 500)
        self.assertGreater(by_kind["wake_held"]["bytes"], 4 * 300)
        self.assertIn("_index", out["structures"])
        self.assertIn("mail", out["folds"])
        self.assertEqual(out["unattributed_bytes"], 10_000_000 - out["counted_bytes"])
        self.assertEqual(out["tracemalloc"], {"tracing": False})              # it never starts tracing
        self.assertGreater(out["threads"], 0)

    def test_the_live_events_table_shell_is_counted_once_and_the_probe_copy_is_not(self):
        for n in range(40):
            db.record(self.log, self.store, frm="c1", to=["c9"], kind="say", arc="A", body=f"extra {n}")
        with self.store.lock:                                                  # evictions leave the live dict at its peak capacity
            for eid in list(self.store.events)[-40:-5]:
                del self.store.events[eid]
        live = sys.getsizeof(self.store.events)
        self.assertGreater(live, sys.getsizeof(dict(self.store.events)))      # the copy memsize makes is compact: sizing it is the defect
        out = memsize.read(self.store, private_bytes=10_000_000)
        self.assertEqual(out["structures"]["events_table_shell"], live)
        ints = [v for part in (out["structures"], out["folds"], out["runtime_roots"]) for v in part.values() if isinstance(v, int)]
        self.assertEqual(out["counted_bytes"], out["events_bytes"] + sum(ints))   # the shell is in the total exactly once
        self.assertEqual(out["unattributed_bytes"], 10_000_000 - out["counted_bytes"])

    def test_an_event_under_two_keys_or_none_keeps_its_bytes_in_by_kind_and_only_keyed_ones_are_counted(self):
        store = Store()
        store.cold = self.log
        db.record(self.log, store, frm="c1", to=["c9"], kind="say", arc="A", body="h" * 3000, meta={"huddle": True})
        db.record(self.log, store, frm="room", to=["c1"], kind="system", arc="A", body="u" * 5000)       # no index key
        out = memsize.read(store, private_bytes=1)
        by_kind = {r["name"]: r["bytes"] for r in out["by_kind_meta_event"]}
        self.assertGreater(by_kind["kind:say"], 3000)                        # mail and huddle: the later 0 never overwrites
        self.assertGreater(by_kind["kind:system"], 5000)
        self.assertEqual(out["events_bytes"], by_kind["kind:say"])           # the unindexed row is in neither total
        ints = [v for part in (out["structures"], out["folds"]) for v in part.values() if isinstance(v, int)]
        self.assertEqual(out["counted_bytes"], out["events_bytes"] + sum(ints))

    def test_a_relay_row_is_sized_by_its_stored_bytes_not_a_decoded_copy(self):
        body = "\U0001f534" * 1000 + "x" * 9000                     # 13,000 bytes as UTF-8, four a character as a str
        row = relay.RelayRow({"id": "relay:A/f.md", "body": body})
        self.assertGreater(memsize.deep(row, set()), 13_000)
        self.assertLess(memsize.deep(row, set()), sys.getsizeof(body))

    def test_it_prints_aggregates_only_and_leaves_the_store_unchanged(self):
        before = (self.store.seq, self.store.version, len(self.store.events))
        out = memsize.read(self.store)
        self.assertNotIn(self.secret, json.dumps(out))
        self.assertNotIn("room:1", json.dumps(out))
        self.assertEqual((self.store.seq, self.store.version, len(self.store.events)), before)
        self.assertNotIn("unattributed_bytes", out)                           # no private_bytes given: no invented remainder

    def test_a_name_outside_the_allowlist_is_summed_as_other_and_never_printed(self):
        db.record(self.log, self.store, frm="room", to=["c1"], kind="system", arc="SECRETARC", body="b",
                  meta={"event": "secret-shaped-event-9f3a", "chair": "c1"})
        db.record(self.log, self.store, frm="c1", to=["c9"], kind="say", arc="SECRETARC", body="h", meta={"huddle": True})
        out = memsize.read(self.store, private_bytes=1)
        text = json.dumps(out)
        self.assertNotIn("secret-shaped-event-9f3a", text)
        self.assertNotIn("SECRETARC", text)
        by_key = {r["name"]: r for r in out["by_key_first_key_attribution"]}
        by_kind = {r["name"]: r for r in out["by_kind_meta_event"]}
        self.assertEqual((by_key["event:other"]["rows"], by_kind["other"]["rows"]), (1, 1))
        self.assertEqual(by_key["huddle:*"]["rows"], 1)
        self.assertEqual(by_kind["wake_held"]["rows"], 4)                     # a known name still prints by name

    def test_it_finds_a_set_that_kept_its_peak_capacity_and_names_its_owner(self):
        class Holder:
            def __init__(self):
                self.ghost = set(range(300_000))
                self.by_name = {"SECRET-KEY-9f3a": set(range(1, 150_000))}
        holder = Holder()
        for i in range(299_000):
            holder.ghost.discard(i)
        for i in range(2, 149_000):
            holder.by_name["SECRET-KEY-9f3a"].discard(i)
        out = memsize.read(self.store, private_bytes=1)
        top = {r["owner"]: r for r in out["containers"]["sets"]["top"]}
        ghost = top["Holder.ghost"]
        self.assertEqual(ghost["len"], 1000)
        self.assertGreater(ghost["bytes"], 100 * ghost["rebuilt_bytes"])           # dead capacity shows as bytes over a rebuild
        self.assertEqual(ghost["rebuilt_bytes"], sys.getsizeof(set(holder.ghost)))
        self.assertIn("Holder.by_name[*]", top)                                    # through a data dict: the key is never printed
        self.assertNotIn("SECRET-KEY-9f3a", json.dumps(out))
        self.assertGreater(out["containers"]["dicts"]["count"], 0)

    @unittest.skipIf(os.environ.get("PYTHONMALLOC") == "malloc", "tsar runs PYTHONMALLOC=malloc: no pymalloc arenas to report")
    def test_it_reports_the_allocator_summary_as_numbers_and_gives_stderr_back(self):
        fd = os.dup(2)
        self.addCleanup(os.close, fd)
        out = memsize.read(self.store, private_bytes=1)
        alloc = out["allocator"]
        self.assertGreater(alloc["allocated_blocks"], 0)
        self.assertTrue(all(isinstance(v, int) for v in alloc.values()), alloc)
        self.assertIn("bytes in allocated arenas", alloc)
        self.assertEqual(os.fstat(2).st_ino, os.fstat(fd).st_ino)                  # fd 2 is the same file it was

    def test_a_stderr_line_that_is_not_a_pymalloc_label_never_becomes_a_key(self):
        text = "# bytes in allocated blocks        =            1,481,840\n" \
               "# bytes in SECRET-LINE-77 = 123\n" \
               "4 arenas * 1048576 bytes/arena     =            4,194,304\n" \
               "some other thread wrote this = 9\n"
        self.assertEqual(memsize.parse_malloc_stats(text),
                         {"bytes in allocated blocks": 1481840, "bytes in allocated arenas": 4194304})

    def test_a_malformed_number_line_is_dropped_not_fatal(self):
        text = "# bytes in allocated blocks        =            1,481,840\nfoo = ,\nbytes in available blocks = ,,\n"
        self.assertEqual(memsize.parse_malloc_stats(text), {"bytes in allocated blocks": 1481840})

    def test_two_reads_at_once_each_give_fd2_back(self):
        fd = os.dup(2)
        self.addCleanup(os.close, fd)
        threads = [threading.Thread(target=memsize.allocator_stats) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(os.fstat(2).st_ino, os.fstat(fd).st_ino)

    def test_an_owner_walk_that_hits_a_changing_dict_is_named_not_fatal(self):
        keep = set(range(100_000))
        with mock.patch.object(memsize, "_owner", side_effect=RuntimeError("SECRET-IN-EXCEPTION-TEXT")):
            out = memsize.read(self.store, private_bytes=1)
        self.assertTrue(all(r["owner"] == memsize.CHANGED for r in out["containers"]["sets"]["top"]))
        self.assertNotIn("SECRET-IN-EXCEPTION-TEXT", json.dumps(out))                 # the exception's own text never reaches the output
        self.assertTrue(keep)

    @unittest.skipIf(os.environ.get("PYTHONMALLOC") == "malloc", "tsar runs PYTHONMALLOC=malloc: no arenas, so no split")
    def test_the_scratch_is_reported_and_the_split_names_its_parts(self):
        out = memsize.read(self.store, private_bytes=10_000_000_000)
        self.assertGreater(out["probe_scratch"]["seen_members"], 0)
        self.assertEqual(out["split"]["private"], 10_000_000_000)
        arenas, large = out["split"]["pymalloc_arenas"], out["split"]["event_objects_over_512"]
        self.assertEqual(out["split"]["rest"], 10_000_000_000 - arenas - large)
        self.assertGreater(large, 6 * 500)                                       # the six ~500-char bodies plus overhead are over 512 B each
        self.assertIn("working_set", out["process"])

    def test_a_dict_subclass_is_in_the_census(self):
        marker = collections.OrderedDict((i, None) for i in range(50_000))
        out = memsize.read(self.store, private_bytes=1)
        self.assertTrue(any(r["len"] == 50_000 for r in out["containers"]["dicts"]["top"]))
        self.assertTrue(marker)

    def test_a_fold_that_changes_while_walked_is_named_not_fatal(self):
        class Boom(dict):
            def values(self):
                raise RuntimeError("dictionary changed size during iteration")

        self.store._eager["boom"] = (("event", "boom"), Boom(a=1))
        out = memsize.read(self.store, private_bytes=1)
        self.assertEqual(out["folds"]["boom"], "changed during read: RuntimeError")          # fixed text, never the exception's own
        self.assertIsInstance(out["folds"]["mail"], int)                      # the other folds still count

    def test_runtime_roots_are_named_paths_walked_plain_and_counted_once(self):
        class Service:                                                         # stands for an adapter/client/config held by a value
            def __init__(self):
                self.api_token = "TOKEN-VALUE-1234"
                self.payload = "P" * 100_000

        svc = Service()
        occupancy = types.SimpleNamespace(_refs={"c1": svc}, _active={"c1": 1.5, "c2": 2.5}, _held_next={"k": 3.0})
        room = types.SimpleNamespace(occupancy=occupancy, seats=svc)           # `seats` is a whole service: not a path, never read
        out = memsize.read(self.store, private_bytes=1, room=room)
        rr = out["runtime_roots"]
        self.assertEqual(set(rr), set(memsize.ROOT_PATHS))
        self.assertGreater(rr["occupancy._active"], 0)
        self.assertEqual(rr["anchor_service.activity._rings"], "absent")
        self.assertLess(rr["occupancy._refs"], 10_000)                         # the Service counts as its shell: its attributes are not entered
        self.assertGreaterEqual(out["counted_bytes"], rr["occupancy._active"])
        text = json.dumps(out)
        for leaked in ("TOKEN-VALUE-1234", "PPPP", "seats"):
            self.assertNotIn(leaked, text)

    def test_a_root_that_changes_while_walked_is_named_not_fatal(self):
        class Boom(dict):
            def values(self):
                raise RuntimeError("dictionary changed size during iteration")

        room = types.SimpleNamespace(occupancy=types.SimpleNamespace(_active=Boom(a=1)))
        out = memsize.read(self.store, private_bytes=1, room=room)
        self.assertEqual(out["runtime_roots"]["occupancy._active"], memsize.CHANGED)

    def test_evict_guards_split_each_capped_keys_hot_rows_by_the_first_shape_guard_they_fail(self):
        store = Store()
        store.cold = self.log
        store.register_fold("mail", MAIL, projections._Mail, cap=1000, hysteresis=500)      # capped, never trims this few rows
        for n in range(3):
            db.record(self.log, store, frm="c1", to=["c9"], kind="say", arc="A", body=f"plain {n}")
        db.record(self.log, store, frm="jake", to=["c1"], kind="say", arc="A", body="owner's words")
        db.record(self.log, store, frm="c1", to=["jake"], kind="ask", arc="A", body="- A1: x?")
        db.record(self.log, store, frm="c1", to=["c9"], kind="say", arc="A", body="m", meta={"relay_files": ["a.md"]})
        out = memsize.read(store, private_bytes=1)
        rows = {r["name"]: r["rows"] for r in out["evict_guards"]["mail"]}
        self.assertEqual(rows, {"evictable": 3, "jake": 1, "keys_desk": 1, "relay_files": 1})
        self.assertEqual(sum(rows.values()), len(store.bucket(MAIL)))                       # every hot row of the key is classed once
        self.assertEqual(set(out["evict_guards"]), {"mail"})                               # an uncapped key is not split
        self.assertTrue(all(r["bytes"] > 0 for r in out["evict_guards"]["mail"]))
        self.assertNotIn("owner's words", json.dumps(out))                                   # aggregates only
