"""G97: the opt-in CPU profile reader (frame/profile.py). Pure functions: no WebView2, no window.

    frame\\.venv\\Scripts\\python -m unittest frame.tests.test_profile
"""
import json
import unittest
import unittest.mock

from frame import profile


def node(i, name, url="", line=0, **extra):
    return {"id": i, "callFrame": {"functionName": name, "scriptId": "1", "url": url, "lineNumber": line, "columnNumber": 0}, **extra}


class Seconds(unittest.TestCase):
    def test_unset_or_empty_is_off_and_a_whole_number_in_range_is_the_length(self):
        self.assertIsNone(profile.seconds({}))
        self.assertIsNone(profile.seconds({profile.ENV: "  "}))
        self.assertEqual(profile.seconds({profile.ENV: "30"}), 30)
        self.assertEqual((profile.seconds({profile.ENV: "5"}), profile.seconds({profile.ENV: "300"})), (5, 300))

    def test_anything_else_is_refused_by_name(self):
        for bad in ("abc", "4", "301", "-30", "30s", "3.5", "0x20"):
            with self.subTest(bad=bad), self.assertRaises(ValueError) as c:
                profile.seconds({profile.ENV: bad})
            self.assertIn(profile.ENV, str(c.exception))


class Folding(unittest.TestCase):
    def test_self_time_is_folded_by_function_with_the_query_and_fragment_stripped_and_the_hottest_first(self):
        data = {"nodes": [node(1, "(root)"), node(2, "paint", "http://127.0.0.1:8781/web/chair.js?token=SECRET#x", 12, positionTicks=[{"line": 1, "ticks": 3}]),
                          node(3, "tick", "http://127.0.0.1:8781/web/room.js", 333, hitCount=2, children=[])],
                "startTime": 0, "endTime": 9000, "samples": [2, 2, 3, 2], "timeDeltas": [0, 4000, 1000, 4000]}
        out = profile.self_time(data)
        self.assertEqual(out["rows"][0], {"function": "paint", "url": "http://127.0.0.1:8781/web/chair.js", "line": 12, "self_ms": 9.0})
        self.assertEqual(out["rows"][1]["function"], "tick")
        self.assertNotIn("SECRET", json.dumps(out))
        self.assertEqual((out["rows"][1]["self_ms"], out["total_ms"]), (4.0, 13.0))           # each sample owns the delta to the next

    def test_an_unexpected_field_anywhere_is_refused_by_name(self):
        base = {"nodes": [node(1, "a")], "samples": [1], "timeDeltas": [0]}
        for bad, why in (({**base, "screenshot": "..."}, "screenshot"),
                         ({**base, "nodes": [{**node(1, "a"), "text": "page words"}]}, "text"),
                         ({**base, "nodes": [{"id": 1, "callFrame": {"functionName": "a", "html": "<p>"}}]}, "html")):
            with self.subTest(why=why), self.assertRaises(ValueError) as c:
                profile.self_time(bad)
            self.assertIn(why, str(c.exception))
        with self.assertRaises(ValueError):
            profile.self_time(["not", "a", "profile"])

    def test_the_row_count_is_capped(self):
        nodes = [node(i, f"f{i}", line=i) for i in range(1, 100)]
        out = profile.self_time({"nodes": nodes, "samples": list(range(1, 100)), "timeDeltas": [1000] * 100}, top=5)
        self.assertEqual(len(out["rows"]), 5)

    def test_fetches_fold_by_path_without_a_query(self):
        rows = profile.fetch_rows([{"name": "http://127.0.0.1:8781/api/activity?chair=oc&since=5", "ms": 10, "bytes": 100},
                                   {"name": "http://127.0.0.1:8781/api/activity?chair=oc&since=9", "ms": 30, "bytes": 50},
                                   {"name": "http://127.0.0.1:8781/api/rooms", "ms": 5, "bytes": 7}])
        self.assertEqual(rows[0], {"path": "/api/activity", "count": 2, "total_ms": 40.0, "max_ms": 30.0, "bytes": 150})
        self.assertNotIn("chair=oc", json.dumps(rows))

    def test_a_non_url_script_name_is_kept_short_and_a_userinfo_url_loses_it(self):
        self.assertEqual(profile.clean_url(""), "")
        self.assertEqual(profile.clean_url("http://user:pw@127.0.0.1:8787/a.js?x=1"), "http://127.0.0.1:8787/a.js")
        self.assertEqual(len(profile.clean_url("x" * 500)), 120)


class Native(unittest.TestCase):
    def answer(self, **values):
        return {"metrics": [{"name": k, "value": v} for k, v in values.items()]}

    def test_rates_are_the_change_per_second_of_whitelisted_counters_only(self):
        rates = profile.metric_rates(self.answer(LayoutCount=10, TaskDuration=1.0, JSHeapUsedSize=5),
                                     self.answer(LayoutCount=40, TaskDuration=4.0, JSHeapUsedSize=99), 30)
        self.assertEqual(rates, {"LayoutCount": 1.0, "TaskDuration": 0.1})

    def test_a_counter_missing_from_either_answer_is_left_out_and_a_malformed_answer_is_refused(self):
        self.assertEqual(profile.metric_rates(self.answer(LayoutCount=1), self.answer(RecalcStyleCount=2), 10), {})
        with self.assertRaisesRegex(ValueError, "Performance.getMetrics"):
            profile.metric_rates({"x": 1}, self.answer(LayoutCount=1), 10)

    def test_animation_counts_keep_names_cut_short_and_the_most_common_first(self):
        out = profile.animation_counts({"live-pulse": 7, "x" * 200: 1, "spin": 3}, top=2)
        self.assertEqual(list(out), ["live-pulse", "spin"])
        self.assertEqual(out["live-pulse"], 7)
        self.assertTrue(all(len(n) <= 60 for n in profile.animation_counts({"y" * 200: 1})))


class Input(unittest.TestCase):
    def raw(self, rows, **over):
        return {"start": 1000.0, "end": 61000.0, "supported": ["event", "longtask"], "errors": [], "total": len(rows), "rows": rows, **over}

    def test_the_switch_is_one_or_off_and_anything_else_is_refused_by_name(self):
        self.assertFalse(profile.input_mode({}))
        self.assertTrue(profile.input_mode({profile.INPUT_ENV: "1"}))
        with self.assertRaisesRegex(ValueError, profile.INPUT_ENV):
            profile.input_mode({profile.INPUT_ENV: "yes"})

    def test_events_and_long_tasks_fold_to_offsets_delays_and_a_bounded_top(self):
        rows = [{"k": "e", "n": "keydown", "s": 1500.0, "p": 29500.0, "pe": 29510.0, "d": 28100.0},
                {"k": "e", "n": "click", "s": 2000.0, "p": 2020.0, "pe": 2030.0, "d": 40.0},
                {"k": "l", "s": 1400.0, "d": 600.0, "a": [["self", "window"]]}]
        out = profile.input_report(self.raw(rows), top=1)
        self.assertEqual(out["events"]["count"], 2)
        self.assertEqual(out["events"]["by_type"], {"keydown": 1, "click": 1})
        self.assertEqual(out["events"]["max_input_delay_ms"], 28000.0)
        self.assertEqual(out["events"]["top_by_duration"], [{"type": "keydown", "at_ms": 500.0, "input_delay_ms": 28000.0,
                                                              "processing_ms": 10.0, "duration_ms": 28100.0}])
        self.assertEqual(out["long_tasks"]["count"], 1)
        self.assertEqual(out["long_tasks"]["top_by_duration"][0]["attribution"], [["self", "window"]])
        self.assertEqual((out["supported_entry_types"], out["errors"], out["truncated"], out["event_threshold_ms"]),
                         (["event", "longtask"], [], False, 16))

    def test_truncation_errors_and_a_missing_observer_are_reported_not_hidden(self):
        out = profile.input_report(self.raw([], total=2500, errors=["install longtask: TypeError"]))
        self.assertTrue(out["truncated"])
        self.assertEqual(out["errors"], ["install longtask: TypeError"])
        self.assertIsNone(out["events"]["max_input_delay_ms"])            # no rows: said as None, never as zero delay
        self.assertEqual(profile.input_report(None), {"observer": "never ran on this page"})

    def test_an_unexpected_field_or_row_key_is_refused_by_name(self):
        with self.assertRaisesRegex(ValueError, "text"):
            profile.input_report({**self.raw([]), "text": "page words"})
        with self.assertRaisesRegex(ValueError, "target"):
            profile.input_report(self.raw([{"k": "e", "n": "keydown", "s": 1.0, "p": 2.0, "pe": 3.0, "d": 4.0, "target": "#input"}]))

    def test_the_observer_script_asks_only_for_the_fixed_entry_types_and_keeps_no_target_text_or_url(self):
        js = profile.OBSERVER_JS
        for needed in ("durationThreshold: 16", "'longtask'", "buffered: true", "e.processingStart", "x.containerType"):
            self.assertIn(needed, js)
        for banned in ("target", "textContent", "innerText", "value", "location", "url"):
            self.assertNotIn(banned, js)


class TraceCheck(unittest.TestCase):
    ORIGIN = "http://127.0.0.1:8787/"

    def bucket(self, *events):
        return json.dumps({"value": list(events)})

    def test_check_is_a_mode_not_a_length_and_other_words_are_still_refused(self):
        self.assertTrue(profile.check_mode({profile.ENV: " check "}))
        self.assertFalse(profile.check_mode({profile.ENV: "30"}) or profile.check_mode({}))
        self.assertIsNone(profile.seconds({profile.ENV: "check"}))
        with self.assertRaises(ValueError):
            profile.seconds({profile.ENV: "Check"})

    def test_events_fold_to_counts_and_only_the_named_args_are_read(self):
        t = profile.TraceCheck(self.ORIGIN)
        t.add(self.bucket(
            {"name": "thread_name", "cat": "__metadata", "ph": "M", "pid": 1, "tid": 7, "args": {"name": "CrRendererMain"}, "extra": "x"},
            {"name": "thread_name", "cat": "__metadata", "ph": "M", "pid": 1, "tid": 8, "args": {"name": "Compositor"}},
            {"name": "FunctionCall", "cat": "devtools.timeline", "ph": "X", "ts": 1, "dur": 3000, "pid": 1, "tid": 7,
             "args": {"data": {"functionName": "f" * 300, "lineNumber": 12, "url": self.ORIGIN + "web/desk.js?token=abc", "columnNumber": 4}}},
            {"name": "FunctionCall", "cat": "devtools.timeline", "ph": "X", "dur": 1000, "pid": 1, "tid": 7,
             "args": {"data": {"functionName": "g", "lineNumber": 1, "url": "http://evil.example/web/x.js"}}}))
        r = t.report()
        self.assertEqual((r["events_kept"], r["events_dropped"]), (4, 0))
        self.assertEqual({(x["tid"], x["main"]) for x in r["threads"]}, {(7, True), (8, False)})
        calls = {c["url"]: c for c in r["function_calls"]}
        self.assertEqual(set(calls), {"/web/desk.js", "other"})
        self.assertEqual((len(calls["/web/desk.js"]["function"]), calls["/web/desk.js"]["dur_ms"]), (profile.TRACE_STR, 3.0))
        self.assertNotIn("token", json.dumps(r))
        self.assertEqual(r["fields_seen"], ["args", "cat", "data.functionName", "data.lineNumber", "data.url", "dur", "name", "ph", "pid", "tid", "ts"])
        long_path = profile.TraceCheck(self.ORIGIN)._path(self.ORIGIN + "web/" + "a" * 300 + ".js")      # a long segment is "other", not a long path
        self.assertEqual(long_path, "other")

    def test_the_event_cap_counts_drops_and_a_bad_bucket_is_refused_by_name(self):
        t = profile.TraceCheck(self.ORIGIN)
        with unittest.mock.patch.object(profile, "TRACE_CAP", 2):
            t.add(self.bucket({"name": "a"}, {"name": "a"}, {"name": "b"}))
        self.assertEqual((t.kept, t.dropped), (2, 1))
        for bad in ('{"value": 5}', "[]", '{"value": [1]}'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                t.add(bad)


class LoadReducer(unittest.TestCase):
    ORIGIN = "http://127.0.0.1:8781/"
    MAIN = {"name": "thread_name", "cat": "__metadata", "ph": "M", "pid": 1, "tid": 7, "args": {"name": "CrRendererMain"}}

    def fold(self, *events, origin=ORIGIN):
        t = profile.TraceCheck(origin)
        t.add(json.dumps({"value": list(events)}))
        return t

    def span(self, ts, dur, tid=7, name="RunTask"):
        return {"name": name, "cat": "devtools.timeline", "ph": "X", "ts": ts, "dur": dur, "pid": 1, "tid": tid}

    def test_the_modes_are_check_and_load_and_nothing_else(self):
        self.assertEqual((profile.check_mode({profile.ENV: "check"}), profile.check_mode({profile.ENV: "load"})), ("check", "load"))
        self.assertIsNone(profile.check_mode({profile.ENV: "30"}) or profile.check_mode({}))
        self.assertIsNone(profile.seconds({profile.ENV: "load"}))
        with self.assertRaises(ValueError):
            profile.seconds({profile.ENV: "loads"})

    def test_main_thread_busy_is_the_union_per_ten_second_bucket(self):
        # 0-4 s and 3-6 s overlap (6 s busy, once); 9-12 s spans the bucket edge (1 s in bucket 0, 2 s in bucket 1); a non-main span is ignored
        r = self.fold(self.MAIN, self.span(0, 4_000_000), self.span(3_000_000, 3_000_000), self.span(9_000_000, 3_000_000),
                      self.span(0, 9_000_000, tid=8)).report()
        self.assertEqual(r["main_busy"]["ms_per_bucket"], [7000.0, 2000.0])
        self.assertEqual((r["main_busy"]["first_span_at_ms"], r["main_busy"]["last_span_end_ms"]), (0.0, 12000.0))
        self.assertIn("not at navigation", r["main_busy"]["note"])
        self.assertEqual(r["coverage"], "complete")

    def test_long_spans_are_main_thread_spans_over_fifty_ms_largest_first(self):
        r = self.fold(self.MAIN, self.span(0, 60_000, name="a"), self.span(100_000, 400_000, name="b"), self.span(600_000, 50_000, name="c"),
                      self.span(700_000, 900_000, tid=8, name="other thread")).report()
        self.assertEqual([(x["name"], x["dur_ms"], x["at_ms"]) for x in r["long_spans_nested_not_distinct_tasks"]],
                         [("b", 400.0, 100.0), ("a", 60.0, 0.0)])

    def test_coverage_and_calls_say_what_they_cannot_show(self):
        self.assertTrue(self.fold(self.span(0, 10)).report()["coverage"].startswith("UNKNOWN"))
        self.assertTrue(self.fold(self.MAIN).report()["calls_status"].startswith("INCONCLUSIVE"))
        t = self.fold(self.MAIN, {"name": "a"}, {"name": "b"})
        with unittest.mock.patch.object(profile, "TRACE_CAP", 1):
            t.add(json.dumps({"value": [{"name": "c"}, {"name": "d"}]}))
        self.assertTrue(t.report()["coverage"].startswith("partial"))
        clean = self.fold(self.MAIN, self.span(0, 10))
        self.assertEqual(clean.report()["coverage"], "complete")
        self.assertTrue(clean.report(run_ok=False)["coverage"].startswith("partial"))      # the run did not end cleanly
        clean.error(ValueError("x"))
        self.assertTrue(clean.report()["coverage"].startswith("partial"))                  # a bucket failed to fold

    def test_metadata_has_its_own_cap_so_a_full_trace_still_names_the_main_thread(self):
        t = profile.TraceCheck(self.ORIGIN)
        with unittest.mock.patch.object(profile, "TRACE_CAP", 1):
            t.add(json.dumps({"value": [self.span(0, 10), self.span(1, 10), self.MAIN]}))
        r = t.report()
        self.assertEqual((r["events_kept"], r["events_dropped"]), (2, 1))
        self.assertEqual([x["main"] for x in r["threads"]], [True])

    def test_the_page_itself_and_bounded_web_scripts_are_named_everything_else_is_other(self):
        t = profile.TraceCheck(self.ORIGIN)
        for url, want in ((self.ORIGIN + "?x=1#y", "/"), (self.ORIGIN + "web/panels/desk.js", "/web/panels/desk.js"),
                          (self.ORIGIN + "web/a/b/c/d.js", "other"), (self.ORIGIN + "steward.mjs", "other"), ("http://127.0.0.1:8780/", "other")):
            with self.subTest(url=url):
                self.assertEqual(t._path(url), want)

    def test_non_text_names_are_never_stringified_and_the_phase_is_part_of_the_count(self):
        r = self.fold({"name": {"secret": "x" * 500}, "cat": None, "ph": "B"}, {"name": "n", "cat": "c", "ph": "E"}, {"name": "n", "cat": "c", "ph": "B"}).report()
        self.assertEqual({(x["name"], x["cat"], x["ph"]) for x in r["by_name_cat"]}, {("(non-string)", "(none)", "B"), ("n", "c", "E"), ("n", "c", "B")})
        self.assertNotIn("secret", json.dumps(r))


class LayoutSize(unittest.TestCase):
    ORIGIN = "http://127.0.0.1:8781/"

    def layout(self, dur, name="Layout", args=None, tid=7):
        return {"name": name, "cat": "devtools.timeline", "ph": "X", "ts": 1000, "dur": dur, "pid": 1, "tid": tid, "args": args or {}}

    def fold(self, *events):
        t = profile.TraceCheck(self.ORIGIN)
        t.add(json.dumps({"value": list(events)}))
        return t.report()

    def test_the_category_asks_for_stacks_and_a_long_layout_keeps_size_scalars_and_the_first_frame_only(self):
        self.assertIn("devtools.timeline.stack", profile.TRACE_CATEGORIES.split(","))
        stack = [{"functionName": "pin", "url": self.ORIGIN + "web/panel.js?t=secret", "lineNumber": 19, "scriptId": "5", "columnNumber": 3},
                 {"functionName": "deeper", "url": self.ORIGIN + "web/room.js", "lineNumber": 1}]
        r = self.fold(self.layout(500_000, args={"beginData": {"dirtyObjects": 12, "totalObjects": 3400, "partialLayout": False, "stackTrace": stack,
                                                               "frame": "ABC"}}),
                      self.layout(80_000, name="UpdateLayoutTree", args={"elementCount": 2100}),
                      self.layout(10_000, args={"beginData": {"dirtyObjects": 1}}))        # under 50 ms: arg names only, no row
        rows = r["layout_spans"]["rows"]
        self.assertEqual([(x["name"], x["dur_ms"]) for x in rows], [("Layout", 500.0), ("UpdateLayoutTree", 80.0)])
        self.assertEqual((rows[0]["dirty_objects"], rows[0]["total_objects"], rows[0]["partial_layout"]), (12, 3400, False))
        self.assertEqual(rows[0]["caller"], {"function": "pin", "url": "/web/panel.js", "line": 19})
        self.assertEqual((rows[1]["element_count"], rows[1]["caller"], r["layout_spans"]["with_stack"]), (2100, None, 1))
        self.assertEqual(r["layout_arg_keys"], ["args.beginData", "args.elementCount", "beginData.dirtyObjects", "beginData.frame",
                                                "beginData.partialLayout", "beginData.stackTrace", "beginData.totalObjects"])
        for banned in ("secret", "deeper", "scriptId", "ABC"):
            self.assertNotIn(banned, json.dumps(r))

    def test_the_arg_key_name_list_never_passes_its_cap_even_from_one_event(self):
        r = self.fold(self.layout(10_000, args={f"k{i:03d}": 1 for i in range(100)}), self.layout(10_000, args={"later": 1}))
        self.assertEqual(len(r["layout_arg_keys"]), profile.ARG_KEYS_CAP)
        self.assertEqual(r["layout_arg_keys"][0], "args.k000")

    def test_missing_fields_are_none_not_zero_and_the_list_stays_a_top_twenty(self):
        r = self.fold(self.layout(90_000), *[self.layout(60_000 + i) for i in range(120)])
        rows = r["layout_spans"]["rows"]
        self.assertEqual(len(rows), profile.TRACE_CALLS)
        self.assertEqual(rows[0]["dur_ms"], 90.0)
        self.assertEqual((rows[0]["dirty_objects"], rows[0]["total_objects"], rows[0]["partial_layout"], rows[0]["element_count"]), (None,) * 4)
        self.assertEqual(r["layout_spans"]["with_stack"], 0)

    def inval(self, name="StyleRecalcInvalidationTracking", **data):
        return {"name": name, "cat": "disabled-by-default-devtools.timeline.invalidationTracking", "ph": "I", "ts": 1000, "pid": 1, "tid": 7,
                "args": {"data": data}}

    def test_invalidations_fold_by_reason_node_and_first_own_page_frame_and_keep_nothing_else(self):
        stack = [{"functionName": "lib", "url": "http://127.0.0.1:9999/x.js", "lineNumber": 1},
                 {"functionName": "paintClock", "url": self.ORIGIN + "?t=secret", "lineNumber": 1365, "columnNumber": 4}]
        same = dict(reason="Attribute", nodeName="DIV", changedClass="hot", stackTrace=stack, nodeId=4242, extraData="Typed secret text")
        r = self.fold(self.inval(**same), self.inval(**same), self.inval("LayoutInvalidationTracking", reason="Style changed", nodeName="SPAN"),
                      self.inval(reason="Attribute", nodeName="DIV", changedClass="hot"))
        inv = r["invalidations"]
        self.assertEqual((inv["total"], inv["rows_kept"], inv["rows_not_kept"]), (4, 3, 0))
        top = inv["rows"][0]
        self.assertEqual((top["event"], top["reason"], top["node"], top["class"], top["count"]),
                         ("StyleRecalcInvalidationTracking", "Attribute", "DIV", "hot", 2))
        self.assertEqual(top["caller"], {"function": "paintClock", "url": "/", "line": 1365})
        self.assertIsNone(inv["rows"][-1]["caller"])
        self.assertIn("does not name its writer", inv["limit"])
        for banned in ("secret", "4242", "9999", "lib"):
            self.assertNotIn(banned, json.dumps(inv))

    def test_an_invalidation_row_set_is_capped_and_a_trace_with_none_has_no_section(self):
        t = profile.TraceCheck(self.ORIGIN)
        t.add(json.dumps({"value": [self.inval(reason="r%d" % i, nodeName="DIV") for i in range(profile.INVAL_KEYS + 5)] + [self.inval(reason="r0", nodeName="DIV")]}))
        inv = t.report()["invalidations"]
        self.assertEqual((inv["rows_kept"], inv["rows_not_kept"], inv["total"], len(inv["rows"])),
                         (profile.INVAL_KEYS, 5, profile.INVAL_KEYS + 6, profile.INVAL_TOP))
        self.assertEqual(inv["rows"][0]["count"], 2)                  # a known row still counts once the cap is full
        self.assertNotIn("invalidations", self.fold(self.layout(1000)))


class Bisect(unittest.TestCase):
    """=bisect: a mode value of its own, a checked answer of pane labels and numbers, one page-local script run by the host."""
    STATS = {"n": 10, "median_ms": 5.0, "p90_ms": 6.0, "max_ms": 7.0}

    def answer(self, **change):
        data = {"stimulus": "s", "repeats": 10, "warmup_discarded": 3,
                "viewport": {"inner_width": 3840, "inner_height": 1048, "device_pixel_ratio": 1, "workspace_width": 3800},
                "control": {"width_delta_px": 1.0, "mutation_dirties_geometry": True, "unmutated_read": self.STATS, "mutated_read_costs_more": True},
                "results": [{"label": "ALL SHOWN (first)", **self.STATS}, {"label": "teamGrid", "found": False},
                            {"label": "WIDTH 50%", "workspace_width": 1900, **self.STATS}]}
        data.update(change)
        return json.dumps(data)

    def test_the_mode_is_its_own_value_and_the_script_restores_what_it_changes(self):
        self.assertEqual(profile.check_mode({profile.ENV: "bisect"}), "bisect")
        self.assertIsNone(profile.seconds({profile.ENV: "bisect"}))
        for needle in ('"50%", "25%"', "workspace_width: ws.clientWidth", "finally", 'ws.style.removeProperty("width")', "devicePixelRatio"):
            self.assertIn(needle, profile.BISECT_JS)
        for banned in ("fetch(", "XMLHttpRequest", "localStorage", "cookie", ".innerText", ".value", "location"):
            self.assertNotIn(banned, profile.BISECT_JS)

    def test_each_width_row_carries_its_own_geometry_control(self):
        js = profile.BISECT_JS
        width_loop = js[js.index('for (const w of ["50%", "25%"])'):js.index("ALL RESTORED")]
        for needle in ("width_delta_px", "mutation_dirties_geometry", "workspace_width"):
            self.assertIn(needle, width_loop)
        row = {"label": "WIDTH 25%", "workspace_width": 950, "width_delta_px": 1.0, "mutation_dirties_geometry": True, **self.STATS}
        kept = profile.bisect_report(self.answer(results=[row]))["results"][0]
        self.assertEqual((kept["width_delta_px"], kept["mutation_dirties_geometry"]), (1.0, True))
        flat = profile.bisect_report(self.answer(results=[{**row, "width_delta_px": 0.0, "mutation_dirties_geometry": False}]))["results"][0]
        self.assertIs(flat["mutation_dirties_geometry"], False)        # a trial that never moved the geometry is reported as such, not hidden

    def test_the_answer_keeps_labels_booleans_and_numbers_and_refuses_anything_else_by_name(self):
        out = profile.bisect_report(self.answer())
        self.assertEqual(out["viewport"]["inner_width"], 3840)
        self.assertEqual(out["results"][2], {"label": "WIDTH 50%", "workspace_width": 1900, **self.STATS})
        self.assertIs(out["control"]["mutation_dirties_geometry"], True)
        self.assertEqual(profile.bisect_report(json.dumps({"error": "x" * 300}))["error"], "x" * 120)
        for bad in (self.answer(extra=1), self.answer(viewport={"inner_width": 1}), self.answer(results=[{"label": "a", "text": "secret"}]),
                    self.answer(results=[{"median_ms": 1}]), "[1]"):
            with self.subTest(bad=bad[:40]), self.assertRaises(ValueError):
                profile.bisect_report(bad)
        long_label = profile.bisect_report(self.answer(results=[{"label": "L" * 90, "n": "7"}]))["results"][0]
        self.assertEqual((len(long_label["label"]), long_label["n"]), (40, None))        # a label is cut, a non-number is None

    def test_run_check_hands_the_steward_page_to_run_bisect_and_writes_the_checked_file(self):
        import pathlib
        import tempfile
        from frame import host
        frame, window = host.Frame.__new__(host.Frame), unittest.mock.Mock()
        frame.check, frame.steward_port, frame.quit = "bisect", 8781, unittest.mock.Mock()
        with tempfile.TemporaryDirectory() as state:
            frame.state = pathlib.Path(state)
            reply = json.dumps({"result": {"value": self.answer()}})
            with unittest.mock.patch.object(host, "daemon_up", return_value=True) as up, unittest.mock.patch.object(host, "cdp", return_value=reply), \
                    unittest.mock.patch.object(host.time, "sleep"):
                frame.run_check(window)
            (path,) = pathlib.Path(state).glob("bisect_*.json")
            report = json.loads(path.read_text(encoding="utf-8"))
        up.assert_called_once_with("http://127.0.0.1:8781/")
        window.load_url.assert_called_once_with("http://127.0.0.1:8781/")
        self.assertTrue(report["complete"])
        self.assertEqual(report["mode"], "bisect")
        frame.quit.assert_called_once()

    def test_a_failure_is_recorded_by_type_and_the_frame_still_quits(self):
        import pathlib
        import tempfile
        from frame import host
        frame, window = host.Frame.__new__(host.Frame), unittest.mock.Mock()
        frame.check, frame.steward_port, frame.quit = "bisect", 8781, unittest.mock.Mock()
        with tempfile.TemporaryDirectory() as state:
            frame.state = pathlib.Path(state)
            with unittest.mock.patch.object(host, "daemon_up", return_value=False):
                frame.run_check(window)
            (path,) = pathlib.Path(state).glob("bisect_*.json")
            report = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((report["complete"], report["error"]), (False, "ConnectionError"))
        window.load_url.assert_not_called()
        frame.quit.assert_called_once()


class CheckRunNavigates(unittest.TestCase):
    """=check closes the frame after the trace, on success or failure, and never loads the real page."""

    def run_check(self, trace=None):
        import pathlib
        import tempfile
        from frame import host
        with tempfile.TemporaryDirectory() as state:
            frame, window = host.Frame.__new__(host.Frame), unittest.mock.Mock()
            frame.url, frame.state, frame.quit = "http://127.0.0.1:8787/", pathlib.Path(state), unittest.mock.Mock()
            if trace:
                with unittest.mock.patch.object(frame, "trace_check", trace):
                    frame.run_check(window)
            else:
                with unittest.mock.patch.object(host.time, "sleep"):
                    frame.run_check(window)      # a fake window: the trace fails by name and the file still says so
            files = [json.loads(p.read_text(encoding="utf-8")) for p in pathlib.Path(state).glob("trace_check_*.json")]
        frame.quit.assert_called_once()
        window.load_url.assert_not_called()
        return files

    def test_a_clean_trace_closes_the_frame_without_loading_a_page(self):
        self.run_check(trace=unittest.mock.Mock())

    def test_load_mode_traces_the_steward_rooms_page_and_check_mode_no_page(self):
        from frame import host
        for mode, want in (("load", "http://127.0.0.1:8781/"), ("check", None)):
            with self.subTest(mode=mode):
                frame, window, trace = host.Frame.__new__(host.Frame), unittest.mock.Mock(), unittest.mock.Mock()
                frame.check, frame.steward_port, frame.quit = mode, 8781, unittest.mock.Mock()
                frame.trace_check = trace
                frame.run_check(window)
                trace.assert_called_once_with(window, want)
                frame.quit.assert_called_once()

    def test_inval_mode_is_its_own_value_traces_the_steward_page_and_leaves_load_alone(self):
        from frame import host
        self.assertEqual(profile.check_mode({profile.ENV: "inval"}), "inval")
        self.assertIsNone(profile.seconds({profile.ENV: "inval"}))
        self.assertEqual((profile.LOAD_S, profile.INVAL_S), (90, 15))
        self.assertIn("disabled-by-default-devtools.timeline.invalidationTracking", profile.INVAL_CATEGORIES.split(","))
        self.assertNotIn("invalidationTracking", profile.TRACE_CATEGORIES)
        frame, window, trace = host.Frame.__new__(host.Frame), unittest.mock.Mock(), unittest.mock.Mock()
        frame.check, frame.steward_port, frame.quit = "inval", 8781, unittest.mock.Mock()
        frame.trace_check = trace
        frame.run_check(window)
        trace.assert_called_once_with(window, "http://127.0.0.1:8781/")

    def test_a_failed_trace_is_recorded_by_name_and_still_closes_without_loading(self):
        (report,) = self.run_check()
        self.assertFalse(report["start_answered"])
        self.assertIn("error", report)

    def test_a_trace_that_raises_still_closes_the_frame(self):
        from frame import host
        frame, window = host.Frame.__new__(host.Frame), unittest.mock.Mock()
        frame.quit = unittest.mock.Mock()
        with unittest.mock.patch.object(frame, "trace_check", side_effect=OSError), self.assertRaises(OSError):
            frame.run_check(window)
        frame.quit.assert_called_once()
        window.load_url.assert_not_called()


class Quiet(unittest.TestCase):
    """TSAR_FRAME_QUIET: off by default, three named values, anything else refused by name; the terminal removal is page-local JS run on each load."""

    def test_unset_is_off_and_the_three_values_map_to_what_they_turn_off(self):
        self.assertEqual(profile.quiet_mode({}), frozenset())
        self.assertEqual(profile.quiet_mode({profile.QUIET_ENV: "  "}), frozenset())
        self.assertEqual(profile.quiet_mode({profile.QUIET_ENV: "1"}), {"host"})
        self.assertEqual(profile.quiet_mode({profile.QUIET_ENV: " terminal "}), {"terminal"})
        self.assertEqual(profile.quiet_mode({profile.QUIET_ENV: "all"}), {"host", "terminal"})

    def test_any_other_value_is_refused_by_name(self):
        for bad in ("0", "yes", "Terminal", "host", "1 2"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "TSAR_FRAME_QUIET.*is not one of"):
                profile.quiet_mode({profile.QUIET_ENV: bad})

    def test_the_terminal_script_removes_only_the_terminal_frame_and_keeps_removing_it(self):
        js = profile.NO_TERMINAL_JS
        self.assertIn("iframe.terminal-frame", js)
        self.assertEqual(js.count("querySelectorAll"), 1)           # one selector: nothing else on the page is touched
        self.assertIn("MutationObserver", js)
        self.assertIn("__tsarNoTerminal", js)                        # installed once per page, however many loads run it
        for banned in ("fetch(", "location", "cookie", "localStorage"):
            self.assertNotIn(banned, js)

    def test_install_runs_the_terminal_script_only_in_a_terminal_quiet_frame(self):
        from frame import host
        for quiet, runs in ((frozenset(), False), (frozenset({"host"}), False), (frozenset({"terminal"}), True), (frozenset({"host", "terminal"}), True)):
            with self.subTest(quiet=sorted(quiet)):
                frame, window = host.Frame.__new__(host.Frame), unittest.mock.Mock()
                frame.quiet = quiet
                frame.titled = unittest.mock.Mock(return_value=False)
                host.install(frame, window)
                self.assertEqual(unittest.mock.call(profile.NO_TERMINAL_JS) in window.run_js.call_args_list, runs)
                self.assertIn(unittest.mock.call(host.RELOAD_KEYS), window.run_js.call_args_list)       # the page's keys are never cost


if __name__ == "__main__":
    unittest.main()
