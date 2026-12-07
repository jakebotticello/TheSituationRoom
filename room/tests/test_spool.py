"""The receipt spool (room/spool.py) and the receipts it feeds (room/receipts.py): outage fix, oc#209. Run from the repo root:
    python -m unittest room.tests.test_spool"""
import json
import os
import pathlib
import tempfile
import time
import unittest
from unittest.mock import patch

from room import commands, db, receipts, spool
from room.store import Store

HERE = pathlib.Path(__file__).parent

NONCE = "a" * 32
USE = {"input_tokens": 3, "output_tokens": 40, "cache_read_input_tokens": 9000, "cache_creation_input_tokens": 0}


def row(i, sid="s1"):
    return {"kind": "step", "key": f"{sid}:main:t1:{i}", "ts": 1790000000000 + i, "turn_id": "t1", "index": i, "usage": USE}


def batch_file(seq, *rows, nonce=NONCE, dropped=0, sid="s1", gen=1):
    return {"nonce": nonce, "seq": seq, "generation": gen, "batch": {"v": 1, "session_id": sid, "counts": {"sent": 0, "queued": len(rows), "dropped": dropped}, "rows": list(rows)}}


def marker_file(rev, dropped, nonce=NONCE, gen=1):
    return {"nonce": nonce, "rev": rev, "generation": gen, "batch": {"v": 1, "session_id": "s1", "counts": {"dropped": dropped}, "rows": []}}


class SpoolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(self.tmp / "room.db")
        self.addCleanup(self.log.close)
        self.dir = self.tmp / "c1" / "g1"                    # a generation's runtime dir, as spawn makes it
        (self.dir / spool.DIR).mkdir(parents=True)
        self.running = {}                                    # a fake shim: {"g1": True|False|None}; None = no parsable report
        self.reach = spool.Reach(running=lambda d: self.running.get(os.path.basename(d)))
        self.boot()

    def boot(self):
        """A daemon restart: new memory, primed from the log."""
        self.r = receipts.Receipts(self.log, self.store)
        self.r.prime(self.logged())
        self.s = spool.Spool(self.r, events=self.logged)

    def logged(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "usage_receipt"]

    def put(self, name, obj):
        (self.dir / spool.DIR / name).write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")

    def left(self):
        return sorted(os.listdir(self.dir / spool.DIR))

    def scan(self):
        return self.s.scan("c1", "T_arc", 1, str(self.dir))

    def test_a_batch_is_recorded_with_its_file_id_and_deleted(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0), row(1)))
        out = self.scan()
        self.assertEqual((out["taken"], self.left()), (1, []))
        (ev,) = self.logged()
        self.assertEqual((ev["meta"]["spool"], len(ev["meta"]["rows"])), (f"{NONCE}-00000001", 2))

    def test_red_crash_between_take_and_delete_then_restart_takes_nothing_twice(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0), row(1)))
        with patch.object(os, "remove", side_effect=OSError("crash")):
            self.assertEqual(self.scan()["bad"], 1)
        self.assertEqual(len(self.left()), 1)               # taken, not deleted
        self.boot()                                          # the daemon restarts: _seen and _files are gone, then primed
        out = self.scan()
        self.assertEqual((out["known"], out["taken"], self.left()), (1, 0, []))
        self.assertEqual(len(self.logged()), 1)

    def test_red_more_than_the_key_window_of_newer_keys_then_restart_and_rescan(self):
        receipts.KEYS_KEPT, was = 3, receipts.KEYS_KEPT
        self.addCleanup(setattr, receipts, "KEYS_KEPT", was)
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0), row(1)))
        with patch.object(os, "remove", side_effect=OSError("crash")):
            self.scan()
        for i in range(10):                                  # far more than KEYS_KEPT newer keys, over the HTTP path's take
            self.r.take("c1", "T_arc", 1, {"v": 1, "session_id": "s2", "counts": {}, "rows": [row(i, "s2")]})
        self.boot()
        self.assertNotIn(("c1", "s1:main:t1:0"), self.r._seen)   # the row keys really are out of the window
        before = len(self.logged())
        out = self.scan()
        self.assertEqual((out["known"], out["taken"], len(self.logged()), self.left()), (1, 0, before, []))

    def test_a_torn_file_is_kept_counted_and_not_retried_and_its_neighbour_is_taken(self):
        self.put(f"{NONCE}-00000001.json", '{"nonce": "aa", "seq": 1, "batch": {"v": 1, "sess')
        self.put(f"{NONCE}-00000002.json", batch_file(2, row(5)))
        out = self.scan()
        self.assertEqual((out["bad"], out["taken"], self.left()), (1, 1, [f"{NONCE}-00000001.json"]))
        self.assertEqual(self.scan()["bad"], 1)              # unchanged: skipped, still counted, still on disk
        self.assertEqual(len(self.logged()), 1)

    def test_red_a_torn_file_the_writer_finishes_is_read_on_the_next_pass_once_with_no_restart(self):
        name, full = f"{NONCE}-00000001.json", json.dumps(batch_file(1, row(0), row(1)))
        self.put(name, full[:40])                            # the reader sees partial JSON
        self.assertEqual((self.scan()["bad"], self.logged()), (1, []))
        self.put(name, full)                                 # the writer finishes the SAME file
        out = self.scan()
        self.assertEqual((out["taken"], out["bad"], self.left(), self.s.bad), (1, 0, [], {}))
        self.assertEqual(len(self.logged()), 1)
        self.assertEqual(self.scan()["taken"], 0)            # and it is not read again

    def test_red_a_writer_that_finishes_between_the_partial_read_and_the_failure_is_read_on_the_next_pass(self):
        name, full = f"{NONCE}-00000001.json", json.dumps(batch_file(1, row(0), row(1)))
        self.put(name, full[:40])
        real = json.loads

        def finish_then_fail(raw, *a, **k):
            self.put(name, full)                             # the writer completes after the bytes were read, before the bookkeeping
            return real(raw, *a, **k)                        # and the partial bytes still fail to parse
        with patch.object(spool.json, "loads", side_effect=finish_then_fail):
            self.assertEqual((self.scan()["bad"], self.logged()), (1, []))
        out = self.scan()                                    # no restart, no further write
        self.assertEqual((out["taken"], out["bad"], self.left(), self.s.bad), (1, 0, [], {}))
        self.assertEqual(len(self.logged()), 1)

    def test_red_a_transient_read_error_recovers_with_a_bounded_backoff(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        with patch.object(spool.os.path, "getsize", side_effect=OSError("sharing violation")):
            self.assertEqual(self.scan()["bad"], 1)          # fail 1: retried next pass
        self.assertEqual(self.scan()["taken"], 1)
        self.assertEqual((self.s.bad, self.left()), ({}, []))
        self.put(f"{NONCE}-00000002.json", batch_file(2, row(1)))
        with patch.object(spool.os.path, "getsize", side_effect=OSError("locked")):
            for _ in range(12):
                self.scan()
        (entry,) = self.s.bad.values()
        self.assertGreaterEqual(entry["fails"], 3)           # it kept trying, with growing waits between tries
        self.assertLess(entry["fails"], 12)                  # not on every pass: the backoff skipped some
        self.assertLessEqual(entry["skip"], spool.BACKOFF_MAX)
        for _ in range(spool.BACKOFF_MAX + 1):
            if self.scan()["taken"]:
                break
        self.assertEqual((self.left(), self.s.bad), ([], {}))    # and the file was read when the error cleared

    def test_a_permanent_bad_file_is_named_not_remembered_after_it_goes_and_never_resets_silence(self):
        self.put(f"{NONCE}-00000001.json", '{"nonce": "aa", "seq": ')
        sil, shown = spool.Silence(), []
        for turn, now in ((1, 0), (2, 200), (3, 300), (4, 400)):
            shown.append(self.pass_(sil, turn, now)["silent"])
        self.assertEqual(shown, [[], [], [], ["c1"]])        # the unchanged bad file is not a file seen
        self.assertEqual(len(self.s.bad), 1)
        os.remove(self.dir / spool.DIR / f"{NONCE}-00000001.json")
        self.scan()
        self.assertEqual(self.s.bad, {})                     # it went, and so did what was remembered of it

    def test_a_listing_that_fails_is_unknown_not_empty_and_is_no_evidence_for_silence(self):
        real = os.scandir

        def broken(path):
            if str(path).endswith(spool.DIR):
                raise PermissionError("denied")
            return real(path)
        sil, shown = spool.Silence(), []
        with patch.object(spool.os, "scandir", side_effect=broken):
            for turn, now in ((1, 0), (2, 200), (3, 300), (4, 400)):
                out = self.pass_(sil, turn, now)
                shown.append(out["silent"])
        self.assertEqual(shown, [[], [], [], []])            # turns advance, but a failed listing proves nothing
        self.assertIn("could not be listed", out["errors"][0])
        self.assertEqual(self.scan()["state"], "ok")         # outside the patch the same dir lists fine

    def test_a_commit_that_succeeded_but_whose_publish_failed_is_not_recorded_twice(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        with patch.object(self.store, "upsert_event", side_effect=RuntimeError("stream down")), \
                patch.object(os, "remove", side_effect=OSError("crash")):
            out = self.scan()
        self.assertEqual((len(self.logged()), out["taken"], out["bad"]), (1, 0, 1))     # committed; the delete failed
        self.assertIn("stream down", self.store.errors["publish"]["detail"])
        first = self.logged()[0]["id"]
        self.assertNotIn(first, self.store.events)                  # committed, not yet in the stream
        self.assertEqual((self.scan()["known"], len(self.logged()), self.left()), (1, 1, []))   # retried: no double record
        self.assertNotIn(first, self.store.events)                  # a retry that takes nothing publishes nothing

    def test_red_an_idle_recovery_tick_puts_the_first_receipt_in_the_stream_with_no_new_receipt_and_no_restart(self):
        sub = self.store.subscribe()                                # a live browser's queue
        self.addCleanup(self.store.unsubscribe, sub)
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        with patch.object(self.store, "upsert_event", side_effect=RuntimeError("stream down")):
            self.scan()
        first = self.logged()[0]["id"]
        self.assertIn("publish", self.store.errors)
        self.assertNotIn(first, self.store.events)
        self.assertTrue(sub.empty())
        commands.deliver_pending(self.log, self.store)              # the daemon's idle board pass: no say, no receipt, no restart
        self.assertIn(first, self.store.events)                     # the exact event id, in the Store
        name, ev = sub.get_nowait()
        self.assertEqual((name, ev["id"]), ("append", first))       # and delivered to the subscriber, once
        self.assertTrue(sub.empty())
        self.assertEqual(len(self.logged()), 1)                     # one DB event, never recorded twice
        self.assertNotIn("publish", self.store.errors)
        self.assertEqual(db.catch_up(self.log, self.store), 0)      # and exactly once

    def test_a_marker_reread_after_restart_adds_zero_and_a_newer_revision_is_its_own_file(self):
        self.put(f"{NONCE}-overflow-00000001.json", marker_file(1, 5))
        with patch.object(os, "remove", side_effect=OSError("crash")):
            self.scan()
        self.assertEqual(self.r._files, {("c1", f"{NONCE}-overflow-00000001")})   # unlink failed: the id stays
        self.boot()
        self.assertEqual((self.scan()["known"], len(self.logged())), (1, 1))     # same file id: zero added
        self.put(f"{NONCE}-overflow-00000002.json", marker_file(2, 9))
        self.scan()
        self.assertEqual([e["meta"]["counts"]["dropped"] for e in self.logged()], [5, 9])
        self.assertEqual(self.left(), [])

    def test_red_a_newer_marker_written_between_the_read_and_the_delete_survives(self):
        self.put(f"{NONCE}-overflow-00000001.json", marker_file(1, 5))
        real = os.remove

        def remove_after_rev2(path):
            self.put(f"{NONCE}-overflow-00000002.json", marker_file(2, 9))     # the mod writes rev 2 mid-delete
            real(path)
        with patch.object(os, "remove", side_effect=remove_after_rev2):
            self.scan()
        self.assertEqual(self.left(), [f"{NONCE}-overflow-00000002.json"])      # rev 1 gone, rev 2 never read, never lost
        self.scan()
        self.assertEqual([e["meta"]["counts"]["dropped"] for e in self.logged()], [5, 9])

    def test_the_id_memory_holds_only_files_still_on_disk(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        self.put(f"{NONCE}-00000002.json", batch_file(2, row(1)))
        self.scan()
        self.assertEqual((self.r._files, self.left()), (set(), []))
        self.boot()                                          # a restart with nothing on disk keeps no ids at all
        self.assertEqual(self.r._files, set())

    def test_dropped_is_a_max_per_load_then_added_across_loads(self):
        other = "b" * 32
        for name, obj in ((f"{NONCE}-overflow-00000001.json", marker_file(1, 5)), (f"{NONCE}-overflow-00000002.json", marker_file(2, 9)),
                          (f"{other}-overflow-00000001.json", marker_file(1, 3, nonce=other))):
            self.put(name, obj)
        self.scan()
        out = receipts.compare(self.logged(), "c1", "s1", None)
        self.assertEqual((out["dropped_total"], out["dropped_max"]), (12, 9))   # 9 + 3, not 5+9+3 and not one max of 9

    def test_at_cap_and_the_per_pass_limit(self):
        for n in range(spool.CAP_FILES):
            self.put(f"{NONCE}-{n + 1:08d}.json", batch_file(n + 1, row(n)))
        self.s.per_pass = 40
        out = self.scan()
        self.assertEqual((out["at_cap"], out["taken"], out["left"], len(self.left())), (True, 40, 60, 60))
        self.assertEqual(self.scan()["at_cap"], False)       # 60 files left, under the cap
        for n in range(spool.CAP_MARKERS):
            self.put(f"{'b' * 32}-overflow-{n + 1:08d}.json", marker_file(n + 1, n + 1, nonce="b" * 32))
        self.assertEqual(self.scan()["at_cap"], True)        # the markers' own cap

    def test_a_file_that_fails_validation_is_kept_and_named_not_raised(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, {"kind": "step", "key": "k", "bogus": 1}))
        out = self.scan()
        self.assertEqual((out["bad"], self.logged()), (1, []))
        self.assertIn("bogus", next(iter(self.s.bad.values()))["why"])

    def test_no_spool_dir_is_the_normal_case(self):
        self.assertEqual(self.s.scan("c2", "T_arc", 1, str(self.tmp / "nowhere"))["taken"], 0)

    def pass_(self, silence, turn, now, mods=True, handle=None, on_silent=None):
        h = {"c1": handle or {"dir": str(self.dir), "generation": 1}}
        return spool.run_pass(self.s, silence, h, {"c1": turn}, lambda c: mods, lambda c: "T_arc", now, on_silent, reach=self.reach)

    def test_silence_opens_once_after_three_turns_and_the_grace_and_clears_on_the_next_file(self):
        sil, calls = spool.Silence(), []
        on = lambda *a: calls.append(a)                      # noqa: E731
        shown = [self.pass_(sil, t, 100 + t * 10, on_silent=on)["silent"] for t in (1, 2, 3)]
        self.assertEqual((shown, calls), ([[], [], []], []))     # 3 turns, but under the 120 s grace
        self.assertEqual(self.pass_(sil, 4, 300, on_silent=on)["silent"], ["c1"])
        self.assertEqual((len(calls), calls[0][:2]), (1, ("c1", 1)))
        self.pass_(sil, 5, 400, on_silent=on)
        self.assertEqual(len(calls), 1)                      # one event per episode
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        self.assertEqual(self.pass_(sil, 6, 500, on_silent=on)["silent"], [])   # a file clears it
        self.assertEqual(sil.state("c1", 1)["turns_seen"], 0)

    def test_silence_ignores_a_chair_without_the_mod_a_codex_handle_and_a_turn_that_does_not_advance(self):
        sil = spool.Silence()
        for t in (1, 2, 3, 4):
            self.assertEqual(self.pass_(sil, t, 100 * t, mods=False)["silent"], [])
        self.assertEqual(self.pass_(sil, 9, 900, handle=object())["silent"], [])      # not a dict: skipped
        sil = spool.Silence()
        for now in (0, 200, 400, 600):                       # one long turn: the counter never moves
            self.assertEqual(self.pass_(sil, 7, now)["silent"], [])

    def test_red_a_predecessors_file_read_after_its_successor_is_seated_keeps_its_generation_and_session(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0, "old-s"), sid="old-s"))     # g1 wrote it as it exited
        g2 = self.tmp / "c1" / "g2"
        (g2 / spool.DIR).mkdir(parents=True)
        self.pass_(spool.Silence(), 1, 0, handle={"dir": str(g2), "generation": 2})          # g2 is the seated handle
        (ev,) = self.logged()
        self.assertEqual((ev["meta"]["generation"], ev["meta"]["session_id"]), (1, "old-s"))
        self.assertEqual(self.left(), [])

    def gen_dir(self, n):
        d = self.tmp / "c1" / f"g{n}"
        (d / spool.DIR).mkdir(parents=True, exist_ok=True)
        return d

    def visited(self, handle_dir, silence=None):
        """The directories one pass scans, in order."""
        seen = []
        real = self.s.scan
        with patch.object(self.s, "scan", side_effect=lambda chair, arc, g, d: (seen.append(os.path.basename(d)), real(chair, arc, g, d))[1]):
            self.pass_(silence or spool.Silence(), 1, 0, handle={"dir": str(handle_dir), "generation": None})
        return seen

    def test_red_an_empty_live_predecessor_that_writes_later_is_still_listed_and_read(self):
        g2 = self.gen_dir(2)
        self.running["g1"] = True                            # g1 still runs, though its spool is empty
        self.assertEqual(self.visited(g2), ["g2", "g1"])
        self.assertEqual(self.reach.listed("c1"), [1])
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        self.pass_(spool.Silence(), 1, 0, handle={"dir": str(g2), "generation": 2})
        self.assertEqual((len(self.logged()), self.left()), (1, []))      # written after an empty scan, picked up

    def test_many_ended_empty_predecessors_are_listed_once_then_never_again(self):
        for n in range(2, 51):
            self.gen_dir(n)
        cur = self.gen_dir(60)
        self.running.update({f"g{n}": False for n in range(1, 51)})
        first = self.visited(cur)
        self.assertEqual((first[0], len(first)), ("g60", 51))            # the one sweep of history
        self.assertEqual((self.visited(cur), self.reach.listed("c1")), (["g60"], []))   # then the current dir alone

    def test_an_ended_predecessor_with_files_stays_until_they_are_read_and_a_scan_finds_it_empty(self):
        g2 = self.gen_dir(2)
        self.running["g1"] = False
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        self.pass_(spool.Silence(), 1, 0, handle={"dir": str(g2), "generation": 2})
        self.assertEqual(self.reach.listed("c1"), [1])                   # it had files this pass: not retired yet
        self.pass_(spool.Silence(), 1, 0, handle={"dir": str(g2), "generation": 2})
        self.assertEqual(self.reach.listed("c1"), [])                    # ended, then seen empty

    def test_red_a_dir_with_no_report_is_never_retired_and_a_late_write_after_an_old_mtime_is_read(self):
        g2 = self.gen_dir(2)                                              # running["g1"] is None: no parsable report
        old = time.time() - 30 * 86400
        os.utime(self.dir, (old, old))                                    # the parent has sat untouched for a month
        handle = {"dir": str(g2), "generation": 2}
        sil = spool.Silence()
        self.pass_(sil, 1, 0, handle=handle)
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))        # a late, valid write by a process nobody proved gone
        for _ in range(spool.UNKNOWN_EVERY):
            self.pass_(sil, 1, 0, handle=handle)
        self.assertEqual((len(self.logged()), self.left()), (1, []))      # read within one monitoring cycle
        self.assertEqual(self.reach.listed("c1"), [1])                   # and still listed: unknown is not ended

    def test_red_an_ended_predecessor_with_files_recovers_from_a_temporary_listing_error(self):
        g2 = self.gen_dir(2)
        self.running["g1"] = False
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        real, handle, state = os.scandir, {"dir": str(g2), "generation": 2}, {"fail": True}

        def flaky(path):
            if str(path).endswith(os.path.join("g1", spool.DIR)) and state["fail"]:
                state["fail"] = False
                raise PermissionError("temporarily denied")
            return real(path)
        with patch.object(spool.os, "scandir", side_effect=flaky):
            out = self.pass_(spool.Silence(), 1, 0, handle=handle)
        self.assertEqual((self.reach.listed("c1"), len(self.logged())), ([1], 0))   # unknown: not cleared, not retired
        self.assertIn("could not be listed", out["errors"][0])
        self.pass_(spool.Silence(), 1, 0, handle=handle)
        self.assertEqual((len(self.logged()), self.reach.listed("c1")), (1, [1]))   # read; listed once more to see it empty
        self.pass_(spool.Silence(), 1, 0, handle=handle)
        self.assertEqual(self.reach.listed("c1"), [])                    # ended, then seen empty with a listing that worked

    def test_a_succession_adds_the_old_current_and_a_flat_dir_has_no_predecessors(self):
        self.running["g1"] = True
        self.assertEqual(self.visited(self.dir), ["g1"])                  # first sight: g1 is current, nothing before it
        g2 = self.gen_dir(2)
        self.assertEqual(self.visited(g2), ["g2", "g1"])                  # g2 seated: g1 is a predecessor now, still running
        flat = self.tmp / "flat"
        (flat / spool.DIR).mkdir(parents=True)
        self.assertEqual(self.reach.visit("c9", str(flat)), [(None, os.path.normpath(str(flat)))])

    def test_a_file_whose_generation_is_not_its_directorys_is_kept_and_named(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0), gen=7))               # says g7, sits in g1
        out = self.scan()
        self.assertEqual((out["bad"], self.logged(), len(self.left())), (1, [], 1))
        self.assertIn("generation 7", next(iter(self.s.bad.values()))["why"])

    def test_two_files_that_share_rows_after_a_write_that_landed_then_threw_count_each_row_once(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0), row(1)))              # landed, though the mod was told it failed
        self.put(f"{NONCE}-00000002.json", batch_file(2, row(0), row(1), row(2)))      # the retry under the next seq
        self.assertEqual(self.scan()["taken"], 2)
        kept = [r["key"] for e in self.logged() for r in e["meta"]["rows"]]
        self.assertEqual(sorted(kept), ["s1:main:t1:0", "s1:main:t1:1", "s1:main:t1:2"])
        self.assertEqual(self.logged()[1]["meta"]["duplicate"], 2)

    def test_a_scan_that_raises_is_named_and_does_not_stop_the_pass(self):
        with patch.object(self.s, "scan", side_effect=RuntimeError("boom")):
            out = self.pass_(spool.Silence(), 1, 0)
        self.assertEqual(out["errors"], ["c1: RuntimeError: boom"])

    def test_a_deeply_nested_file_is_stable_bad_and_does_not_block_the_files_after_it(self):
        self.put(f"{NONCE}-00000001.json", "[" * 200000)                    # json.loads raises RecursionError, under FILE_MAX
        self.put(f"{NONCE}-00000002.json", batch_file(2, row(0)))
        out = self.scan()
        self.assertEqual((out["taken"], out["bad"], self.left()), (1, 1, [f"{NONCE}-00000001.json"]))
        again = self.scan()
        self.assertEqual((again["stale"], len(self.logged())), (1, 1))      # skipped unchanged, not re-read every pass

    def test_a_taken_file_already_gone_is_removed_not_bad_and_its_id_is_forgotten(self):
        self.put(f"{NONCE}-00000001.json", batch_file(1, row(0)))
        with patch.object(os, "remove", side_effect=FileNotFoundError("gone")):
            out = self.scan()
        self.assertEqual((out["taken"], out["bad"], self.r._files), (1, 0, set()))

    def test_an_id_whose_delete_failed_is_forgotten_when_its_file_later_vanishes(self):
        name = f"{NONCE}-00000001.json"
        self.put(name, batch_file(1, row(0)))
        with patch.object(os, "remove", side_effect=OSError("crash")):
            self.scan()
        self.assertEqual(self.r._files, {("c1", name[:-len(".json")])})
        os.unlink(self.dir / spool.DIR / name)                               # something else removed it
        self.scan()
        self.assertEqual(self.r._files, set())

    def test_the_http_path_still_takes_without_a_spool_id(self):
        out = self.r.take("c1", "T_arc", 1, batch_file(1, row(0))["batch"])
        self.assertEqual((out["accepted"], "spool" in self.logged()[0]["meta"]), (1, False))


class WiringTests(unittest.TestCase):
    """No test boots room/runtime.py, so a later merge could drop the spool's glue without a red test."""

    def test_main_runs_the_spool_pass_and_the_idle_publish_owner(self):
        text = (HERE.parent / "runtime.py").read_text(encoding="utf-8")
        for needle in ("receipt_spool.run_pass(", "commands.deliver_pending(log, store)", "room.receipts.prime("):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
