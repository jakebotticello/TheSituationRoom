"""The probe behind /api/state's delivery rows (P54-50 Fix 5): the unresolved and unconfirmed scans split their time into the wait for
store.lock, the work under it, the row work and the cold Log.get reads; the open claims' batch ids are remembered; a long lock wait is
sampled while still blocked.

    python -m unittest room.tests.test_scan_probe
"""
import threading
import types
import unittest
from unittest import mock

from room import batches, bridge, native_watch, scanprobe
from room.tests.test_delivery_scans import Rig


class Probed(Rig):
    def room(self, *chairs):
        return types.SimpleNamespace(store=self.store, occupancy=types.SimpleNamespace(adapters={c: 1 for c in chairs}))

    def evict(self, batch_ids):
        """Make these batches cold: out of the hot dict, so Store.get reads them back through the log."""
        self.store.cold = self.log
        for b in batch_ids:
            del self.store.events[b]


class Laps(Probed):
    def test_the_phases_are_named_per_scan_and_add_up_to_the_unresolved_total(self):
        for _ in range(3):
            self.claimed("c1")
        laps = {}
        probe = scanprobe.Probe(laps)
        native_watch.delivery_rows(self.room("c1", "c2"), laps=laps, probe=probe)
        parts = laps["unresolved_acquire"] + laps["unresolved_scan"] + laps["unresolved_rows"]
        self.assertLessEqual(parts, laps["unresolved"] + 0.005)
        self.assertGreater(parts, 0)
        self.assertGreaterEqual(laps["unconfirmed"] + 0.005, laps["unconfirmed_acquire"] + laps["unconfirmed_work"])
        self.assertEqual(probe.open, {"c1": 3, "c2": 0})
        notes = probe.notes()
        self.assertTrue(notes["open_claims"].startswith("c1=3 c2=0 hit=0 miss=0 cold=0"))
        self.assertIn("c1 open=3", notes["by_chair"])
        self.assertNotIn("room:", " ".join(notes.values()))                    # no batch, claim or mail id in what is sent


class Memo(Probed):
    def test_an_evicted_batch_is_read_once_cold_and_then_served_from_the_memo(self):
        with mock.patch.object(batches, "BY_ID_KEEP", 2):
            made = [self.claimed("c1")[0] for _ in range(5)]
            batches._fold(self.store, "batch", batches._Batches)
        self.evict(made[:3])                                                  # out of the 2-record window and out of memory
        reads = []
        real = self.log.get
        self.log.get = lambda rowid: (reads.append(self.store.lock._is_owned()), real(rowid))[1]
        first = scanprobe.Probe({})
        got = batches.unresolved(self.store, "c1", first)
        self.assertEqual((first.counts["miss"], first.counts["cold"], len(reads)), (3, 3, 3))
        self.assertFalse(any(reads), "a cold read never runs with store.lock held")
        second = scanprobe.Probe({})
        self.assertEqual(batches.unresolved(self.store, "c1", second), got)
        self.assertEqual((second.counts["hit"], second.counts["miss"], second.counts["cold"], len(reads)), (5, 0, 0, 3))
        self.assertGreaterEqual(first.laps["unresolved_cold"], 0.0)

    def test_a_batch_found_nowhere_raises_every_time_and_is_never_remembered(self):
        self.event(event="batch_claim", chair="c1", batch_id="room:nowhere")
        for _ in range(2):
            with self.assertRaises(KeyError):
                batches.unresolved(self.store, "c1", scanprobe.Probe({}))
        self.assertEqual(batches._fold(self.store, "batch_claim", batches._Claims).ids.get("c1"), {})

    def test_the_memo_of_a_closed_claim_is_dropped_and_one_chair_never_prunes_another(self):
        b1, _ = self.claimed("c1")
        b2, _ = self.claimed("c2")
        batches.unresolved(self.store, "c1")
        batches.unresolved(self.store, "c2")
        memo = batches._fold(self.store, "batch_claim", batches._Claims).ids
        self.assertEqual((sorted(memo["c1"]), sorted(memo["c2"])), ([b1], [b2]))
        self.release("c1", b1)
        batches.unresolved(self.store, "c1")
        self.assertEqual((memo["c1"], sorted(memo["c2"])), ({}, [b2]))


class Sample(Probed):
    def hold(self, seconds):
        """A thread that holds store.lock for `seconds`: -> (thread, its ident)."""
        up, ident = threading.Event(), []

        def run():
            with self.store.lock:
                ident.append(threading.get_ident())
                up.set()
                threading.Event().wait(seconds)
        t = threading.Thread(target=run, name="holder-thread", daemon=True)
        t.start()
        up.wait(5)
        return t, ident[0]

    def test_a_wait_past_the_threshold_is_sampled_while_still_blocked_and_names_the_holder(self):
        self.claimed("c1")
        holder, ident = self.hold(0.6)
        probe = scanprobe.Probe({})
        batches._open_claims(self.store, "c1", probe)
        holder.join(5)
        self.assertGreaterEqual(len(probe.samples), 1)
        self.assertIn(f"owner={ident}(holder-thread) at ", probe.samples[0])
        self.assertRegex(probe.samples[0], r"\w+\.py:\w+:\d+")                # basename:function:line, nothing else
        self.assertGreaterEqual(probe.laps["unresolved_acquire"], scanprobe.SLOW_S)
        self.assertTrue(probe.notes()["lock_sample"].startswith("a sample, a hint and not a proof"))

    def test_an_uncontended_or_reentrant_call_takes_no_sample_and_captures_no_stack(self):
        self.claimed("c1")
        probe = scanprobe.Probe({})
        with mock.patch.object(scanprobe.sys, "_current_frames", side_effect=AssertionError("no stack on the free path")):
            batches._open_claims(self.store, "c1", probe)
            with self.store.lock:                                              # already held by this thread: reentrant
                batches._open_claims(self.store, "c1", probe)
                self.assertTrue(self.store.lock._is_owned())
            bridge.unconfirmed(self.store, "c1", probe)
        self.assertEqual(probe.samples, [])
        self.assertTrue(self.store.lock.acquire(timeout=1))                   # and nothing was left held
        self.store.lock.release()

    def test_an_owner_the_repr_cannot_name_is_unknown_and_a_free_lock_says_free(self):
        probe = scanprobe.Probe({})
        class Opaque:
            def __repr__(self):
                return "<opaque lock>"
        probe._sample(Opaque(), "unresolved", scanprobe.time.perf_counter())
        probe._sample(self.store.lock, "unresolved", scanprobe.time.perf_counter())
        self.assertIn("owner=unknown", probe.samples[0])
        self.assertIn("owner=free", probe.samples[1])


class Unchanged(Probed):
    def test_no_probe_is_the_scan_as_it_was(self):
        b, c = self.claimed("c1")
        [row] = batches.unresolved(self.store, "c1")
        self.assertEqual((row["batch_id"], row["claim_id"], row["ids"]), (b, c, ["m"]))
        self.assertEqual(bridge.unconfirmed(self.store, "c1"), {})


if __name__ == "__main__":
    unittest.main()
