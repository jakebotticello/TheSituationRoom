"""POST /api/chair/receipt: the room's side of the room-receipts mod (receipts.py)."""
import json
import pathlib
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

from room import codex, db, mcp, receipts
from room.server import make_server
from room.store import Store

USE = {"input_tokens": 3, "output_tokens": 40, "cache_read_input_tokens": 9000, "cache_creation_input_tokens": 0}


def step(i, **extra):
    return {"kind": "step", "key": f"s1:main:t1:{i}", "ts": 1790000000000 + i, "turn_id": "t1", "index": i,
            "model": "claude-sonnet-5-5", "stop_reason": "tool_use", "tool_uses": 1, "message_count": 5, "usage": USE,
            "agent_id": None, **extra}


def batch(*rows, **extra):
    return {"v": 1, "session_id": "s1", "counts": {"sent": 0, "queued": len(rows), "dropped": 0}, "rows": list(rows), **extra}


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        self.store, self.log = Store(), db.Log(tmp / "room.db")
        self.addCleanup(self.log.close)       # cleanups run last-in first: the db closes before its folder goes
        self.chairs = mcp.Chairs(tmp / "chair_tokens.json")
        self.tok = self.chairs.mint("c1")
        self.room = mcp.Room(self.store, self.log, "T_arc", chairs=self.chairs)
        self.srv = make_server(self.store, "browser-token", port=0, room=self.room, chairs=self.chairs)
        self.port = self.srv.server_address[1]
        self.srv.origin = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def post(self, body, chair="c1", token=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/chair/receipt", data=json.dumps(body).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "X-Room-Chair": chair,
                                                             "Authorization": f"Bearer {self.tok if token is None else token}"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def receipts_logged(self):
        return [e for e in self.log.since(0) if (e.get("meta") or {}).get("event") == "usage_receipt"]

    def test_a_batch_is_recorded_once_and_the_echo_says_so(self):
        st, out = self.post(batch(step(0), step(1)))
        self.assertEqual((st, out["accepted"], out["duplicate"]), (200, 2, 0))
        (ev,) = self.receipts_logged()
        self.assertEqual((ev["meta"]["chair"], ev["meta"]["v"], len(ev["meta"]["rows"])), ("c1", 1, 2))
        self.assertEqual(ev["meta"]["counts"], {"sent": 0, "queued": 2, "dropped": 0})

    def test_a_retried_batch_cannot_inflate_totals(self):
        self.post(batch(step(0), step(1)))
        st, out = self.post(batch(step(1), step(2)))
        self.assertEqual((st, out["accepted"], out["duplicate"]), (200, 1, 1))
        kept = [r["key"] for e in self.receipts_logged() for r in e["meta"]["rows"]]
        self.assertEqual(sorted(kept), sorted(set(kept)))
        self.assertEqual(len(kept), 3)

    def test_nothing_new_and_no_counts_records_nothing(self):
        self.post(batch(step(0)))
        st, out = self.post({**batch(step(0)), "counts": {}})
        self.assertEqual((st, out["accepted"], out["event"]), (200, 0, None))
        self.assertEqual(len(self.receipts_logged()), 1)

    def test_unknown_keys_versions_and_shapes_are_refused_by_name(self):
        cases = [({**batch(step(0)), "bogus": 1}, "bogus"), ({**batch(step(0)), "v": 2}, "version"),
                 (batch(step(0, prompt="secret text")), "prompt"), (batch({**step(0), "kind": "other"}), "kind"),
                 (batch({**step(0), "usage": {"input_tokens": 1, "note": 2}}), "usage"),
                 (batch({**step(0), "index": True}), "index"), (batch({**step(0), "model": "x" * 300}), "model"),
                 (batch(*[step(i) for i in range(201)]), "at most")]
        for body, word in cases:
            st, out = self.post(body)
            self.assertEqual(st, 400, word)
            self.assertIn(word, out["detail"])
        self.assertEqual(self.receipts_logged(), [])

    def test_a_refused_batch_keeps_none_of_its_rows(self):
        self.post(batch(step(0), {**step(1), "bogus": 1}))
        st, out = self.post(batch(step(0)))
        self.assertEqual((st, out["accepted"]), (200, 1))      # step 0 was never taken

    def test_bad_token_and_wrong_chair_are_refused(self):
        self.assertEqual(self.post(batch(step(0)), token="nope")[0], 403)
        self.assertEqual(self.post(batch(step(0)), chair="c2")[0], 403)

    def test_the_dedupe_memory_is_bounded(self):
        r = receipts.Receipts(self.log, self.store)
        receipts.KEYS_KEPT, was = 3, receipts.KEYS_KEPT
        self.addCleanup(setattr, receipts, "KEYS_KEPT", was)
        for i in range(5):
            r.take("c1", "T_arc", 1, batch(step(i)))
        self.assertEqual(len(r._seen), 3)

    def test_a_failed_write_forgets_nothing_so_the_retry_is_taken(self):
        r = receipts.Receipts(self.log, self.store)
        with patch.object(self.log, "transact", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                r.take("c1", "T_arc", 1, batch(step(0), step(1)))
        self.assertEqual(r.take("c1", "T_arc", 1, batch(step(0), step(1)))["accepted"], 2)

    def test_a_key_repeated_inside_one_batch_is_one_row_and_one_duplicate(self):
        st, out = self.post(batch(step(0), step(0), step(1)))
        self.assertEqual((st, out["accepted"], out["duplicate"]), (200, 2, 1))
        self.assertEqual([r["key"] for r in self.receipts_logged()[0]["meta"]["rows"]], ["s1:main:t1:0", "s1:main:t1:1"])

    def test_the_same_key_from_two_chairs_is_not_a_duplicate(self):
        r = receipts.Receipts(self.log, self.store)
        self.assertEqual(r.take("c1", "T_arc", 1, batch(step(0)))["accepted"], 1)
        self.assertEqual(r.take("c2", "T_arc", 1, batch(step(0)))["accepted"], 1)
        self.assertEqual(r.take("c1", "T_arc", 1, batch(step(0)))["duplicate"], 1)

    def test_a_non_finite_number_is_refused_by_name(self):
        nan, inf = float("nan"), float("inf")
        cases = [(batch({**step(0), "ts": nan}), "ts"), (batch({**step(0), "duration_ms": inf}), "duration_ms"),
                 (batch({"kind": "measure", "key": "m", "ts": 1, "rate_limits": [{"kind": "five_hour", "percent_used": nan}]}),
                  "rate_limits")]
        for body, word in cases:
            st, out = self.post(body)
            self.assertEqual(st, 400, word)
            self.assertIn(word, out["detail"])
        self.assertEqual(self.receipts_logged(), [])

    def test_a_negative_usage_count_is_refused_and_zero_passes(self):
        """f-r 551869 F2: a negative count would pull a vendor total under its floor. New rows only: nothing recorded is repaired."""
        st, out = self.post(batch(step(0, usage=dict(USE, input_tokens=-1))))
        self.assertEqual(st, 400)
        self.assertIn("non-negative", out["detail"])
        self.assertEqual(self.receipts_logged(), [])
        self.assertEqual(self.post(batch(step(1, usage={k: 0 for k in USE})))[1]["accepted"], 1)

    def test_a_codex_row_passes_with_its_own_fields(self):
        row = {"kind": "step", "key": "codex:x1.1:b:0:1", "ts": 1, "source": "codex_app_server", "turn_source": "inferred",
               "epoch": 0, "total_tokens": 30537, "turn_id": "t",
               "usage": {"input_tokens": 20906, "cache_read_input_tokens": 9472, "output_tokens": 159}}
        self.assertEqual(self.post(batch(row))[1]["accepted"], 1)

    def test_rate_limits_and_compaction_rows_pass(self):
        rows = [{"kind": "measure", "key": "s1:measure:1", "ts": 1, "context_tokens": 50000, "context_window": 200000,
                 "context_percent": 25, "cost_usd": 0.4,
                 "rate_limits": [{"kind": "five_hour", "percent_used": 23.5, "resets_at": "2026-10-02T21:00:00Z"}]},
                {"kind": "compact", "key": "s1:main:compact:2", "ts": 2, "trigger": "auto", "tokens_before": 180000,
                 "tokens_after": 20000}]
        self.assertEqual(self.post(batch(*rows))[1]["accepted"], 2)


def event(chair, *rows, dropped=0, spool=None):
    meta = {"event": receipts.EVENT, "chair": chair, "counts": {"dropped": dropped}, "rows": list(rows)}
    return {"meta": dict(meta, spool=spool) if spool else meta}


CX = {"input_tokens": 1084, "cache_read_input_tokens": 9472, "output_tokens": 56}      # a Codex step: no cache-write count is sent


def cx(i, **extra):
    return {"kind": "step", "key": f"codex:x1.thr:b:0:{i}", "ts": 1790000000000 + i, "source": "codex_app_server", "epoch": 0,
            "total_tokens": 30000 + i, "usage": CX, **extra}


class RoomTokens(unittest.TestCase):
    """P23-2 N4 (REV room:547694): recorded step tokens per vendor, by row source, each (chair, key) once, gaps named."""

    def vendors(self, out):
        return {v["id"]: (v["tokens"], v["steps"], v["incomplete"]) for v in out["vendors"]}

    def test_steps_sum_by_source_and_cumulative_totals_compacts_and_turns_never_count(self):
        out = receipts.room_tokens([event("x1", cx(1), cx(2),
                                          {"kind": "compact", "key": "codex:x1.thr:b:1:0", "source": "codex_app_server", "epoch": 1,
                                           "total_tokens": 5}),
                                    event("c1", step(1), {"kind": "turn", "key": "s1:main:t1", "turn_id": "t1", "usage": USE})])
        self.assertEqual(self.vendors(out), {"codex": (2 * 10612, 2, 0), "claude": (9043, 1, 0)})
        self.assertEqual(receipts.TOKEN_SOURCES[codex.USAGE_SOURCE][0], "codex")      # the literal there is codex's own source name

    def test_a_row_is_attributed_by_its_source_never_by_the_chair(self):
        out = receipts.room_tokens([event("x1", step(1)), event("c1", cx(1))])     # a Claude-sourced row on a Codex chair, and back
        self.assertEqual(self.vendors(out), {"codex": (10612, 1, 0), "claude": (9043, 1, 0)})

    def test_an_unknown_source_is_unattributed_never_claude(self):
        out = receipts.room_tokens([event("x1", cx(1, source="jev_server"))])
        self.assertEqual(self.vendors(out), {"codex": (None, 0, 0), "claude": (None, 0, 0)})
        self.assertEqual(out["gaps"]["unattributed"], 1)

    def test_a_duplicate_key_counts_once_across_events_but_not_across_chairs(self):
        out = receipts.room_tokens([event("c1", step(1)), event("c1", step(1), step(2)), event("c2", step(1))])
        self.assertEqual(self.vendors(out)["claude"], (3 * 9043, 3, 0))

    def test_incomplete_usage_is_a_floor_or_unknown_never_zero(self):
        flagged = cx(2, reason="zero components with a nonzero total: compaction",
                     usage={"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0})
        out = receipts.room_tokens([event("x1", cx(1), flagged, cx(3, usage={"output_tokens": 5}), cx(4, usage=None))])
        self.assertEqual(self.vendors(out)["codex"], (10612, 4, 3))
        alone = receipts.room_tokens([event("x1", flagged)])
        self.assertEqual(self.vendors(alone)["codex"], (None, 1, 1))
        real = receipts.room_tokens([event("c1", step(1, usage={k: 0 for k in USE}))])
        self.assertEqual(self.vendors(real)["claude"], (0, 1, 0))                     # a real zero, from usable counters

    def test_completeness_is_per_source(self):
        """Claude's producer sends all four counts, so a Claude step without its cache counts is partial; a Codex step needs
        input and output, and a cache-write count it does carry is summed (REV 548964)."""
        claude_partial = receipts.room_tokens([event("c1", step(1, usage={"input_tokens": 0, "output_tokens": 0}))])
        self.assertEqual(self.vendors(claude_partial)["claude"], (None, 1, 1))
        with_write = receipts.room_tokens([event("x1", cx(1, usage=dict(CX, cache_creation_input_tokens=7)))])
        self.assertEqual(self.vendors(with_write)["codex"], (10612 + 7, 1, 0))

    def test_no_receipts_is_none_for_both_vendors_and_since_is_the_first_attributed_step(self):
        empty = receipts.room_tokens([])
        self.assertEqual((self.vendors(empty), empty["since"]), ({"codex": (None, 0, 0), "claude": (None, 0, 0)}, None))
        out = receipts.room_tokens([event("c1", step(5)), event("x1", cx(2))])
        self.assertEqual(out["since"], "2026-09-21T14:13:20+00:00")        # 1790000000.002 s, to the second

    def test_a_recorded_ts_with_no_date_never_raises_and_its_tokens_still_count(self):
        """f-r 551869 F1: a recorded row replays at every boot, so a ts no clock can date (far before 1970, past year 9999)
        must not stop the roster tick. Its step and tokens count; since comes from the rows that can be dated, or is None."""
        bad = [step(1, ts=-1e12), step(2, ts=1e15)]
        out = receipts.room_tokens([event("c1", *bad), event("c1", step(3))])
        self.assertEqual(self.vendors(out)["claude"], (3 * 9043, 3, 0))
        self.assertEqual(out["since"], "2026-09-21T14:13:20+00:00")
        only_bad = receipts.room_tokens([event("c1", *bad)])
        self.assertEqual((self.vendors(only_bad)["claude"], only_bad["since"]), ((2 * 9043, 2, 0), None))

    def test_gaps_name_drops_per_chair_and_load_failures_and_silences(self):
        evs = [event("c1", step(1), dropped=2, spool="a" * 40), event("c1", step(2), dropped=5, spool="a" * 40),
               event("c1", step(3), dropped=1, spool="b" * 40), event("c2", step(1), dropped=5, spool="a" * 40)]
        out = receipts.room_tokens(evs, failed=[{}], silent=[{}, {}])
        self.assertEqual(out["gaps"], {"dropped": 5 + 1 + 5, "failed": 1, "silent": 2, "unattributed": 0})


if __name__ == "__main__":
    unittest.main()
