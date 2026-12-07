"""G97: an opt-in CPU profile of the cockpit window, taken from inside the frame with no port and no raw file.

Off unless TSAR_FRAME_TRACE=<seconds> is set. The frame asks its own WebView2 for the DevTools Profiler over the in-process call
(CoreWebView2.CallDevToolsProtocolMethodAsync), so nothing listens and no other process can attach. Only what is needed to read per-function
self-time survives: the profile's nodes, samples and timeDeltas are folded into rows of function name, script path (query and fragment
stripped), line and milliseconds, and any field this reader does not expect is refused by name. The raw profile is never written.
The page's own fetch timings (path, count, milliseconds, bytes; never a query, header or body) ride along in the same file.
"""
import json
import re
import threading
import urllib.parse

ENV = "TSAR_FRAME_TRACE"
CHECK, LOAD, INVAL, BISECT = "check", "load", "inval", "bisect"      # =bisect: the loaded page, settled, one pane-by-pane forced-layout timing (BISECT_JS); =check: a 5 s Tracing run on the idle waiting page; =load: a 90 s run across the real page's load; =inval: the loaded page, settled, 15 s with invalidation tracking (check_mode, TraceCheck)
MIN_S, MAX_S = 5, 300
TOP = 60
PROFILE_FIELDS = {"nodes", "startTime", "endTime", "samples", "timeDeltas"}
NODE_FIELDS = {"id", "callFrame", "hitCount", "children", "positionTicks", "deoptReason"}
FRAME_FIELDS = {"functionName", "scriptId", "url", "lineNumber", "columnNumber"}
# The page's resource timings, as plain numbers and a name; the frame reduces the name to a path before anything is kept.
FETCHES_JS = ("JSON.stringify(performance.getEntriesByType('resource').map(e => "
              "({name: e.name, ms: e.duration, bytes: e.transferSize})))")


# What drives native time: browser counters (a fixed whitelist, read at the start and end of a half) and the page's running animations.
METRIC_NAMES = ("LayoutCount", "RecalcStyleCount", "LayoutDuration", "RecalcStyleDuration", "ScriptDuration", "TaskDuration", "Nodes")
ANIMATIONS_JS = ("(() => { const c = {}; for (const a of document.getAnimations()) { "
                 "const n = a.animationName || (a.transitionProperty ? 'transition:' + a.transitionProperty : '(unnamed)'); c[n] = (c[n] || 0) + 1; } "
                 "return JSON.stringify(c); })()")
PAUSE_JS = "(() => { const l = document.getAnimations(); l.forEach((a) => a.pause()); return l.length; })()"   # page-local; a reload undoes it


# Input mode (TSAR_FRAME_INPUT=1): one page-local observer for Event Timing (durationThreshold 16, so shorter events are NEVER recorded: zero
# key entries is inconclusive) and Long Tasks, kept in a capped array on the page, and read back once at the end. Event type and timing fields only;
# a long task keeps its attribution name and containerType (a label, not a call site). Times are the page's performance.now() clock.
INPUT_ENV = "TSAR_FRAME_INPUT"
INPUT_CAP, INPUT_TOP, INPUT_THRESHOLD_MS = 2000, 20, 16
OBSERVER_JS = ("(() => { const s = window.__tsarInput = {rows: [], total: 0, errors: [], start: performance.now(), "
               "supported: (window.PerformanceObserver && PerformanceObserver.supportedEntryTypes) || []}; "
               "const add = (e) => { s.total++; if (s.rows.length >= %d) return; "
               "s.rows.push(e.entryType === 'longtask' ? {k: 'l', s: e.startTime, d: e.duration, "
               "a: (e.attribution || []).map((x) => [String(x.name), String(x.containerType)])} "
               ": {k: 'e', n: String(e.name), s: e.startTime, p: e.processingStart, pe: e.processingEnd, d: e.duration}); }; "
               "for (const [type, opts] of [['event', {durationThreshold: %d}], ['longtask', {}]]) { "
               "try { new PerformanceObserver((l) => l.getEntries().forEach(add)).observe(Object.assign({type, buffered: true}, opts)); } "
               "catch (x) { s.errors.push('install ' + type + ': ' + (x && x.name)); } } "
               "return s.errors.length; })()") % (INPUT_CAP, INPUT_THRESHOLD_MS)
READ_JS = ("JSON.stringify(window.__tsarInput ? {start: window.__tsarInput.start, end: performance.now(), supported: window.__tsarInput.supported, "
           "errors: window.__tsarInput.errors, total: window.__tsarInput.total, rows: window.__tsarInput.rows} : null)")
INPUT_FIELDS = {"start", "end", "supported", "errors", "total", "rows"}
EVENT_ROW, LONG_ROW = {"k", "n", "s", "p", "pe", "d"}, {"k", "s", "d", "a"}


def input_mode(environ):
    """-> True when TSAR_FRAME_INPUT=1 asks for the input observer (and a single, unpaused profile half); unset or empty is False. Any
    other value is refused by name."""
    raw = (environ.get(INPUT_ENV) or "").strip()
    if not raw:
        return False
    if raw != "1":
        raise ValueError(f"{INPUT_ENV}={raw!r} is not 1")
    return True


# Quiet mode (TSAR_FRAME_QUIET): a typing-lag A/B, off by default. =1 starts no toast poller, first-render watch or recovery watch (the host's Python
# threads that share the GIL with the WinForms UI thread); =terminal removes the Terminal iframe from every page the frame loads (that page is served
# to the frame only, so Chrome never has it); =all does both. Page-local: a reload without the variable is the normal page again.
QUIET_ENV = "TSAR_FRAME_QUIET"
QUIET_MODES = {"1": frozenset({"host"}), "terminal": frozenset({"terminal"}), "all": frozenset({"host", "terminal"})}
NO_TERMINAL_JS = ("(() => { const drop = () => document.querySelectorAll('iframe.terminal-frame').forEach((f) => f.remove()); drop(); "
                  "if (!window.__tsarNoTerminal) { window.__tsarNoTerminal = new MutationObserver(drop); "
                  "window.__tsarNoTerminal.observe(document.documentElement, {childList: true, subtree: true}); } })()")


def quiet_mode(environ):
    """-> the set of things TSAR_FRAME_QUIET turns off: {"host"}, {"terminal"} or both; unset or empty is the empty set. Any other value
    is refused by name."""
    raw = (environ.get(QUIET_ENV) or "").strip()
    if not raw:
        return frozenset()
    if raw not in QUIET_MODES:
        raise ValueError(f"{QUIET_ENV}={raw!r} is not one of {', '.join(sorted(QUIET_MODES))}")
    return QUIET_MODES[raw]


def input_report(raw, top=INPUT_TOP):
    """-> the bounded input report from the page's readback (a dict, or None when the observer never ran). Offsets are milliseconds from the
    observer's start on the page clock. Refuses an unexpected field by name. NOT conclusions: no event row means the event was under the
    threshold or never observed, a long duration is delay to the next rendering update, a long-task label is no call site."""
    if raw is None:
        return {"observer": "never ran on this page"}
    if not isinstance(raw, dict) or set(raw) != INPUT_FIELDS:
        raise ValueError(f"the input readback carries unexpected fields: {sorted(set(raw) ^ INPUT_FIELDS) if isinstance(raw, dict) else type(raw).__name__}")
    start = float(raw["start"])
    events, longs = [], []
    for row in raw["rows"]:
        if not isinstance(row, dict) or set(row) not in (EVENT_ROW, LONG_ROW):
            raise ValueError(f"an input row carries unexpected fields: {sorted(row) if isinstance(row, dict) else type(row).__name__}")
        if row["k"] == "e":
            events.append({"type": str(row["n"])[:30], "at_ms": round(row["s"] - start, 1), "input_delay_ms": round(row["p"] - row["s"], 1),
                           "processing_ms": round(row["pe"] - row["p"], 1), "duration_ms": round(row["d"], 1)})
        else:
            longs.append({"at_ms": round(row["s"] - start, 1), "duration_ms": round(row["d"], 1),
                          "attribution": [[str(n)[:30], str(c)[:30]] for n, c in row["a"][:3]]})
    by_type = {}
    for e in events:
        by_type[e["type"]] = by_type.get(e["type"], 0) + 1
    return {"clock": "page performance.now(), ms; offsets are from observer start", "observer_start_ms": round(start, 1),
            "observer_end_ms": round(float(raw["end"]), 1), "supported_entry_types": [str(t)[:30] for t in raw["supported"]][:20],
            "errors": [str(e)[:80] for e in raw["errors"]][:5], "rows_seen": int(raw["total"]), "rows_kept": len(raw["rows"]),
            "truncated": int(raw["total"]) > len(raw["rows"]), "event_threshold_ms": INPUT_THRESHOLD_MS,
            "events": {"count": len(events), "by_type": by_type, "max_input_delay_ms": max((e["input_delay_ms"] for e in events), default=None),
                       "top_by_duration": sorted(events, key=lambda e: -e["duration_ms"])[:top]},
            "long_tasks": {"count": len(longs), "total_ms": round(sum(r["duration_ms"] for r in longs), 1),
                           "top_by_duration": sorted(longs, key=lambda r: -r["duration_ms"])[:top]}}


def metric_rates(before, after, secs):
    """-> {name: change per second} for each whitelisted counter that both CDP Performance.getMetrics answers carry. Names outside the
    whitelist are ignored, a malformed answer is refused by name."""
    def read(answer):
        if not isinstance(answer, dict) or not isinstance(answer.get("metrics"), list):
            raise ValueError(f"Performance.getMetrics answered {type(answer).__name__}, not {{metrics: [...]}}")
        return {m.get("name"): float(m.get("value") or 0) for m in answer["metrics"] if isinstance(m, dict) and m.get("name") in METRIC_NAMES}
    start, end = read(before), read(after)
    return {name: round((end[name] - start[name]) / max(secs, 1), 3) for name in METRIC_NAMES if name in start and name in end}


def animation_counts(counts, top=20):
    """-> the page's running animations by name, as {name: count}: the names are the page's own CSS names, cut to 60 characters."""
    rows = sorted(((str(n)[:60], int(c)) for n, c in (counts or {}).items()), key=lambda kv: -kv[1])
    return dict(rows[:top])


def seconds(environ):
    """-> the capture length in seconds, or None when the variable is unset or empty. Anything else that is not a whole number
    of seconds in range is refused by name, and the frame then runs without a capture."""
    raw = (environ.get(ENV) or "").strip()
    if not raw or raw in (CHECK, LOAD, INVAL, BISECT):
        return None
    if not raw.isdigit() or not MIN_S <= int(raw) <= MAX_S:
        raise ValueError(f"{ENV}={raw!r} is not a whole number of seconds from {MIN_S} to {MAX_S}")
    return int(raw)


def clean_url(url):
    """scheme://host/path with no userinfo, query or fragment; a non-URL (a native or empty script) is returned as it is."""
    parts = urllib.parse.urlsplit(str(url or ""))
    if not parts.scheme or not parts.hostname:
        return str(url or "")[:120]
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}{parts.path}"


def self_time(profile, top=TOP):
    """-> {"total_ms", "rows": [{"function", "url", "line", "self_ms"}]} folded from a CDP Profile, the most expensive first.
    A sample's time is the delta to the next sample (the last one keeps its own). Refuses an unexpected field by name."""
    if not isinstance(profile, dict) or set(profile) - PROFILE_FIELDS:
        raise ValueError(f"the profile carries unexpected fields: {sorted(set(profile) - PROFILE_FIELDS) if isinstance(profile, dict) else type(profile).__name__}")
    nodes = {}
    for node in profile.get("nodes") or []:
        if not isinstance(node, dict) or set(node) - NODE_FIELDS:
            raise ValueError(f"a profile node carries unexpected fields: {sorted(set(node) - NODE_FIELDS) if isinstance(node, dict) else type(node).__name__}")
        frame = node.get("callFrame") or {}
        if set(frame) - FRAME_FIELDS:
            raise ValueError(f"a profile call frame carries unexpected fields: {sorted(set(frame) - FRAME_FIELDS)}")
        nodes[node["id"]] = (str(frame.get("functionName") or "(anonymous)")[:120], clean_url(frame.get("url")), frame.get("lineNumber"))
    samples, deltas = profile.get("samples") or [], profile.get("timeDeltas") or []
    totals = {}
    for i, node_id in enumerate(samples):
        us = deltas[i + 1] if i + 1 < len(deltas) else (deltas[i] if i < len(deltas) else 0)
        key = nodes.get(node_id, ("(unknown node)", "", None))
        totals[key] = totals.get(key, 0) + max(us, 0)
    rows = sorted(({"function": f, "url": u, "line": ln, "self_ms": round(us / 1000, 1)} for (f, u, ln), us in totals.items()),
                  key=lambda r: -r["self_ms"])
    return {"total_ms": round(sum(totals.values()) / 1000, 1), "rows": rows[:top]}


def fetch_rows(entries, top=TOP):
    """-> the page's requests folded by path: count, total and slowest milliseconds, bytes. Names are reduced to a path first."""
    by_path = {}
    for entry in entries or []:
        path = urllib.parse.urlsplit(str(entry.get("name") or "")).path or "(none)"
        row = by_path.setdefault(path, {"path": path, "count": 0, "total_ms": 0.0, "max_ms": 0.0, "bytes": 0})
        ms = float(entry.get("ms") or 0)
        row["count"] += 1
        row["total_ms"] = round(row["total_ms"] + ms, 1)
        row["max_ms"] = round(max(row["max_ms"], ms), 1)
        row["bytes"] += int(entry.get("bytes") or 0)
    return sorted(by_path.values(), key=lambda r: -r["total_ms"])[:top]


# ---- the trace check (TSAR_FRAME_TRACE=check) ---------------------------------------------------------------------------
TRACE_CATEGORIES, TRACE_S, LOAD_S = "devtools.timeline,devtools.timeline.stack,loading,v8.execute", 5, 90
# =inval: the page is loaded and left to settle INVAL_SETTLE_S, then traced INVAL_S. The invalidation events say which node a style or layout
# change was scheduled on, why, and (with the disabled-by-default stack category) the script frames active when it was.
INVAL_CATEGORIES = ("devtools.timeline,devtools.timeline.stack,disabled-by-default-devtools.timeline.stack,"
                    "disabled-by-default-devtools.timeline.invalidationTracking")
INVAL_S, INVAL_SETTLE_S = 15, 15
INVAL_NAMES = ("ScheduleStyleInvalidationTracking", "StyleRecalcInvalidationTracking", "StyleInvalidatorInvalidationTracking", "LayoutInvalidationTracking")
INVAL_KEYS, INVAL_TOP = 300, 40         # distinct (event, reason, node, class, attribute, selector, caller) rows kept; rows reported
INVAL_LIMIT = ("an invalidation names the node and the reason it was scheduled on and the script frame active then; with no own-page frame it "
               "does not name its writer (browser-internal, or a script outside the page's own files)")
ARG_KEYS_CAP = 40
LAYOUT_NAMES = ("Layout", "UpdateLayoutTree")      # the events whose size and caller the load run asks for (the top TRACE_CALLS over LONG_MS)
TRACE_CAP, META_CAP, TRACE_STR, TRACE_TOP, TRACE_CALLS = 200_000, 5_000, 120, 50, 20     # metadata (ph M, the thread names) has its own cap
BUCKET_S, LONG_MS = 10, 50
# The page's own scripts: the inline module (the page URL, path "/") and the static /web files, at most 2 dirs deep; anything else is "other".
WEB_JS = re.compile(r"^/web/(?:[\w-]{1,40}/){0,2}[\w-]{1,40}\.m?js$")
EVENT_FIELDS, DATA_FIELDS = ("name", "cat", "ph", "ts", "dur", "pid", "tid", "args"), ("functionName", "lineNumber", "url")   # fields_seen names only these
RENDERER_MAIN = "CrRendererMain"


def check_mode(environ):
    """-> "check" (TSAR_FRAME_TRACE=check: trace the idle waiting page) or "load" (=load: trace the page's own load and 90 s), else None.
    Any other non-empty, non-numeric value is refused by seconds()."""
    raw = (environ.get(ENV) or "").strip()
    return raw if raw in (CHECK, LOAD, INVAL, BISECT) else None


def _num(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _str(value):
    """A name kept as text only if the event gave text; a payload of any other type is never stringified."""
    return value[:TRACE_STR] if isinstance(value, str) else "(none)" if value is None else "(non-string)"


def _busy(spans):
    """-> milliseconds the main thread was inside any span (the union of the sorted (ts, dur, ...) intervals, microseconds) per BUCKET_S
    bucket, counted from the first span; nested and overlapping spans count once."""
    merged = []
    for ts, dur, *_ in spans:
        if merged and ts <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], ts + dur)
        else:
            merged.append([ts, ts + dur])
    buckets, width = {}, BUCKET_S * 1_000_000
    for start, end in merged:
        while start < end:
            k = int((start - merged[0][0]) // width)
            edge = min(end, merged[0][0] + (k + 1) * width)
            buckets[k] = buckets.get(k, 0) + edge - start
            start = edge
    return [round(buckets.get(k, 0) / 1000, 1) for k in range(max(buckets, default=-1) + 1)]


# =bisect: where the per-layout cost sits. Page-local and read-only: no token, cookie, storage, URL, text or value is read and no request is made.
# It dirties 1px of padding on #workspace and times the forced layout that follows, with each pane hidden in turn (restored after) and with
# #workspace at 50% and 25% width (restored after; each width row carries the width the page then had, so a fast row can be told from a
# trial that never changed the layout). The answer is pane labels and numbers; bisect_report refuses anything else by name.
BISECT_JS = r"""(() => {
  const N = 10, WARM = 3;
  const PANES = {ribbon: ".status-ribbon", regionLeft: '.region[data-region="left"]', regionCenter: '.region[data-region="center"]',
    regionRight: '.region[data-region="right"]', activeRooms: ".active-rooms", terminalPane: ".terminal-pane", teamGrid: ".team-grid",
    controlGrid: ".control-grid", chairSplit: ".chair-split", scrollLanes: ".scroll"};
  const ws = document.getElementById("workspace"), probe = document.getElementById("cockpit");
  if (!ws || !probe) return JSON.stringify({error: "#workspace or #cockpit is missing: nothing was changed"});
  const hide = (label) => {
    const els = [...document.querySelectorAll(PANES[label])];
    const saved = els.map((el) => [el, el.style.getPropertyValue("display"), el.style.getPropertyPriority("display")]);
    els.forEach((el) => el.style.setProperty("display", "none", "important"));
    return () => saved.forEach(([el, value, priority]) => { value ? el.style.setProperty("display", value, priority) : el.style.removeProperty("display"); });
  };
  const stats = (xs) => {
    const s = [...xs].sort((a, b) => a - b), r = (v) => Math.round(v * 100) / 100;
    return {n: s.length, median_ms: r(s[Math.floor(s.length / 2)]), p90_ms: r(s[Math.floor(s.length * 0.9)]), max_ms: r(s[s.length - 1])};
  };
  const trial = () => {
    const times = [];
    for (let i = 0; i < N + WARM; i++) {
      ws.style.paddingRight = i % 2 ? "0px" : "1px";
      const t0 = performance.now();
      probe.getBoundingClientRect();
      times.push(performance.now() - t0);
    }
    return times.slice(WARM);
  };
  const prior = ws.style.getPropertyValue("padding-right"), priorWidth = ws.style.getPropertyValue("width"), results = [];
  let control;
  try {
    ws.style.paddingRight = "0px"; const a = probe.getBoundingClientRect().width;
    ws.style.paddingRight = "1px"; const b = probe.getBoundingClientRect().width;
    const quiet = [];
    for (let i = 0; i < N; i++) { const t0 = performance.now(); probe.getBoundingClientRect(); quiet.push(performance.now() - t0); }
    const first = stats(trial()), unmutated = stats(quiet);
    control = {width_delta_px: Math.round((a - b) * 100) / 100, mutation_dirties_geometry: a - b > 0.5, unmutated_read: unmutated,
      mutated_read_costs_more: first.median_ms > unmutated.median_ms};
    results.push({label: "ALL SHOWN (first)", ...first});
    for (const label of Object.keys(PANES)) {
      const matches = document.querySelectorAll(PANES[label]).length;
      if (!matches) { results.push({label, found: false}); continue; }
      const restore = hide(label);
      try { probe.getBoundingClientRect(); results.push({label: label + " HIDDEN", found: true, matches, ...stats(trial())}); }
      finally { restore(); }
    }
    for (const w of ["50%", "25%"]) {
      ws.style.width = w;
      ws.style.paddingRight = "0px"; const wa = probe.getBoundingClientRect().width;
      ws.style.paddingRight = "1px"; const wb = probe.getBoundingClientRect().width;      // the positive control again, at this width
      results.push({label: "WIDTH " + w, workspace_width: ws.clientWidth, width_delta_px: Math.round((wa - wb) * 100) / 100,
        mutation_dirties_geometry: wa - wb > 0.5, ...stats(trial())});
    }
    priorWidth ? ws.style.setProperty("width", priorWidth) : ws.style.removeProperty("width");
    results.push({label: "ALL RESTORED (last)", workspace_width: ws.clientWidth, ...stats(trial())});
  } finally {
    prior ? ws.style.setProperty("padding-right", prior) : ws.style.removeProperty("padding-right");
    priorWidth ? ws.style.setProperty("width", priorWidth) : ws.style.removeProperty("width");
  }
  return JSON.stringify({stimulus: "toggle 1px padding-right on #workspace, then getBoundingClientRect() of #cockpit", repeats: N, warmup_discarded: WARM,
    viewport: {inner_width: innerWidth, inner_height: innerHeight, device_pixel_ratio: devicePixelRatio, workspace_width: ws.clientWidth},
    control, results});
})()"""
BISECT_FIELDS = {"stimulus", "repeats", "warmup_discarded", "viewport", "control", "results"}
BISECT_ROW = {"label", "found", "matches", "workspace_width", "width_delta_px", "mutation_dirties_geometry", "n", "median_ms", "p90_ms", "max_ms"}
BISECT_VIEWPORT = {"inner_width", "inner_height", "device_pixel_ratio", "workspace_width"}
BISECT_CONTROL = {"width_delta_px", "mutation_dirties_geometry", "unmutated_read", "mutated_read_costs_more"}
BISECT_STATS = {"n", "median_ms", "p90_ms", "max_ms"}
BISECT_ROWS_CAP = 40


def bisect_report(raw):
    """-> the bisect answer from the page's JSON text, with every key checked: a pane label (cut to 40 characters), booleans and numbers only. The
    page's own {error: ...} answer passes as it is (cut). Any unexpected key or shape is refused by name."""
    data = json.loads(raw)
    if isinstance(data, dict) and set(data) == {"error"}:
        return {"error": str(data["error"])[:120]}
    if not isinstance(data, dict) or set(data) != BISECT_FIELDS:
        raise ValueError(f"the bisect answer carries unexpected fields: {sorted(set(data) ^ BISECT_FIELDS) if isinstance(data, dict) else type(data).__name__}")
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None      # noqa: E731
    view, control, rows = data["viewport"], data["control"], data["results"]
    if not isinstance(view, dict) or set(view) != BISECT_VIEWPORT or not isinstance(control, dict) or set(control) != BISECT_CONTROL \
            or not isinstance(control["unmutated_read"], dict) or set(control["unmutated_read"]) != BISECT_STATS or not isinstance(rows, list):
        raise ValueError("the bisect answer's viewport, control or results has an unexpected shape")
    out_rows = []
    for row in rows[:BISECT_ROWS_CAP]:
        if not isinstance(row, dict) or not set(row) <= BISECT_ROW or "label" not in row:
            raise ValueError(f"a bisect row carries unexpected fields: {sorted(row) if isinstance(row, dict) else type(row).__name__}")
        out_rows.append({k: (str(v)[:40] if k == "label" else v if isinstance(v, bool) else num(v)) for k, v in row.items()})
    return {"stimulus": str(data["stimulus"])[:120], "repeats": num(data["repeats"]), "warmup_discarded": num(data["warmup_discarded"]),
            "viewport": {k: num(v) for k, v in view.items()},
            "control": {"width_delta_px": num(control["width_delta_px"]), "mutation_dirties_geometry": control["mutation_dirties_geometry"] is True,
                        "mutated_read_costs_more": control["mutated_read_costs_more"] is True,
                        "unmutated_read": {k: num(v) for k, v in control["unmutated_read"].items()}},
            "results": out_rows}


class TraceCheck:
    """Folds Tracing.dataCollected buckets ON ARRIVAL into counts and keeps no event: only name, cat, ph, ts, dur, pid and tid are read from an
    event, plus thread_name's args.name (as a main-thread flag) and FunctionCall's args.data functionName, lineNumber and url (reduced to its
    path when it is same-origin and the page itself or a static /web script, else "other"). Strings are cut to TRACE_STR; past TRACE_CAP events
    (META_CAP for metadata) are counted as dropped. No raw events: it keeps bounded scalar spans (ts, dur, name, cat) across threads for the
    main-thread reducer, and for the longest Layout and UpdateLayoutTree events a few scalars (object counts, element count, the stack's first frame).
    add() runs on the UI thread and report() on the run's thread, so both hold one lock."""

    def __init__(self, origin):
        self.origin, self.lock = urllib.parse.urlsplit(origin or "")[:2], threading.Lock()
        self.kept = self.dropped = self.meta = 0
        self.t0 = None                       # the earliest ts of any non-metadata event: the trace's own clock zero
        self.inval, self.inval_total, self.inval_dropped = {}, 0, 0      # invalidation rows by key -> count, all seen, rows past INVAL_KEYS
        self.layouts, self.arg_keys = [], set()      # the longest layout rows, and the arg key NAMES seen on Layout/UpdateLayoutTree events
        self.names, self.threads, self.calls, self.fields, self.errors, self.spans = {}, {}, {}, set(), {}, {}

    def error(self, exc):
        with self.lock:
            self.errors[type(exc).__name__] = self.errors.get(type(exc).__name__, 0) + 1

    def _path(self, url):
        parts = urllib.parse.urlsplit(str(url or ""))
        return parts.path[:TRACE_STR] if parts[:2] == self.origin and (parts.path == "/" or WEB_JS.match(parts.path)) else "other"

    def add(self, text):
        params = json.loads(text)
        events = params.get("value") if isinstance(params, dict) else None
        if not isinstance(events, list):
            raise ValueError(f"Tracing.dataCollected answered {type(params).__name__}, not {{value: [...]}}")
        with self.lock:
            for ev in events:
                if not isinstance(ev, dict):
                    raise ValueError(f"a trace event is a {type(ev).__name__}, not an object")
                meta = ev.get("ph") == "M"
                if (self.meta >= META_CAP) if meta else (self.kept - self.meta >= TRACE_CAP):
                    self.dropped += 1
                    continue
                self.kept, self.meta = self.kept + 1, self.meta + meta
                self._fold(ev)

    def _fold(self, ev):
        self.fields.update(k for k in EVENT_FIELDS if k in ev)
        name, cat, dur, ts = _str(ev.get("name")), _str(ev.get("cat")), _num(ev.get("dur")) or 0, _num(ev.get("ts"))
        seen = self.names.setdefault((name, cat, _str(ev.get("ph"))[:8]), [0, 0])      # the phase is part of the key: B/E/X/i/M counts are not task counts
        seen[0], seen[1] = seen[0] + 1, seen[1] + dur
        args = ev.get("args") if isinstance(ev.get("args"), dict) else {}
        thread = (_num(ev.get("pid")), _num(ev.get("tid")))
        self.threads[thread] = self.threads.get(thread, False) or (name == "thread_name" and args.get("name") == RENDERER_MAIN)
        if ts is not None and ev.get("ph") != "M":
            self.t0 = ts if self.t0 is None else min(self.t0, ts)
        if ev.get("ph") == "X" and dur > 0 and ts is not None:
            self.spans.setdefault(thread, []).append((ts, dur, name, cat))
        if name in INVAL_NAMES:
            self._invalidation(name, args)
        if name in LAYOUT_NAMES and ev.get("ph") == "X":
            self._layout(args, name, dur, ts, thread)
        data = args.get("data") if name == "FunctionCall" and isinstance(args.get("data"), dict) else None
        if data is not None:
            call = (_str(data.get("functionName") or "(anonymous)"), _num(data.get("lineNumber")), self._path(data.get("url")))
            row = self.calls.setdefault(call, [0, 0])
            row[0], row[1] = row[0] + 1, row[1] + dur
            self.fields.update("data." + k for k in DATA_FIELDS if k in data)

    def _invalidation(self, name, args):
        """Counts an invalidation event by (event, reason, node tag, changed class, changed attribute, selector part, first own-page frame). Only those
        scalars are read, each cut to TRACE_STR; no node id, id value, DOM text, extra data or raw stack is kept, and a frame outside the page's own
        files (path "other") is not named."""
        data = args.get("data") if isinstance(args.get("data"), dict) else {}
        stack = data.get("stackTrace") if isinstance(data.get("stackTrace"), list) else []
        frames = [f for f in stack if isinstance(f, dict) and self._path(f.get("url")) != "other"]
        caller = (_str(frames[0].get("functionName") or "(anonymous)"), self._path(frames[0].get("url")), _num(frames[0].get("lineNumber"))) if frames else None
        key = (name, *(_str(data.get(k)) for k in ("reason", "nodeName", "changedClass", "changedAttribute", "selectorPart")), caller)
        self.inval_total += 1
        if key in self.inval or len(self.inval) < INVAL_KEYS:
            self.inval[key] = self.inval.get(key, 0) + 1
        else:
            self.inval_dropped += 1

    def _inval_report(self):
        rows = sorted(self.inval.items(), key=lambda kv: -kv[1])[:INVAL_TOP]
        return {"limit": INVAL_LIMIT, "total": self.inval_total, "rows_not_kept": self.inval_dropped, "rows_kept": len(self.inval),
                "rows": [{"event": k[0], "reason": k[1], "node": k[2], "class": k[3], "attribute": k[4], "selector": k[5], "count": n,
                          "caller": None if not k[6] else dict(zip(("function", "url", "line"), k[6]))} for k, n in rows]}

    def _layout(self, args, name, dur, ts, thread):
        """Names of the args keys seen (names only, no values), and for a long event its size scalars and the stack's FIRST frame."""
        begin = args.get("beginData") if isinstance(args.get("beginData"), dict) else {}
        for prefix, keys in (("args.", args), ("beginData.", begin)):
            for key in keys:
                if len(self.arg_keys) >= ARG_KEYS_CAP:      # never more than ARG_KEYS_CAP names, even from one event
                    break
                self.arg_keys.add(prefix + _str(key)[:30])
        if dur <= LONG_MS * 1000:
            return
        stack = begin.get("stackTrace") if isinstance(begin.get("stackTrace"), list) else args.get("stackTrace")
        top = stack[0] if isinstance(stack, list) and stack and isinstance(stack[0], dict) else None
        flag = begin.get("partialLayout")
        caller = (_str(top.get("functionName") or "(anonymous)"), self._path(top.get("url")), _num(top.get("lineNumber"))) if top else None
        self.layouts.append((dur, ts, thread, name, _num(begin.get("dirtyObjects")), _num(begin.get("totalObjects")),
                             flag if isinstance(flag, bool) else None, _num(args.get("elementCount")), caller))
        if len(self.layouts) > 4 * TRACE_CALLS:
            self.layouts = sorted(self.layouts, key=lambda row: -row[0])[:TRACE_CALLS]

    def _layout_rows(self, zero):
        """-> the longest layout events with their size scalars and first stack frame; a missing field is None, which is inconclusive, never zero."""
        rows = sorted(self.layouts, key=lambda row: -row[0])[:TRACE_CALLS]
        return {"with_stack": sum(1 for row in rows if row[8]),
                "rows": [{"name": name, "dur_ms": round(dur / 1000, 1), "at_ms": None if ts is None else round((ts - zero) / 1000, 1), "pid": thread[0],
                          "tid": thread[1], "dirty_objects": dirty, "total_objects": total, "partial_layout": partial, "element_count": elements,
                          "caller": None if not caller else dict(zip(("function", "url", "line"), caller))}
                         for dur, ts, thread, name, dirty, total, partial, elements, caller in rows]}

    def report(self, run_ok=True):
        """-> the bounded summary. `run_ok` is the host's word that Tracing started, ended and completed with no error; without it, or with a
        drop or a folding error, coverage is "partial". Offsets are milliseconds from the trace's earliest non-metadata event."""
        ms = lambda us: round(us / 1000, 1)      # noqa: E731
        with self.lock:
            mains = [t for t, is_main in self.threads.items() if is_main]
            spans = sorted(s for t in mains for s in self.spans.get(t, ()))      # the main thread's duration events, by start
            zero = self.t0 if self.t0 is not None else 0
            clean = run_ok and not self.dropped and not self.errors
            out = {"events_kept": self.kept, "events_dropped": self.dropped, "errors": dict(self.errors),
                    "coverage": "UNKNOWN (no main thread flag)" if not mains else "complete" if clean else "partial (drops, errors, or the run did not end cleanly)",
                    "calls_status": "seen" if self.calls else "INCONCLUSIVE (no FunctionCall event)",
                    "main_busy": {"note": f"buckets of {BUCKET_S} s start at the first main-thread span, not at navigation; idle after the last span is not counted",
                                  "first_span_at_ms": ms(spans[0][0] - zero) if spans else None,
                                  "last_span_end_ms": ms(max(s[0] + s[1] for s in spans) - zero) if spans else None,
                                  "ms_per_bucket": _busy(spans)},
                    "layout_spans": self._layout_rows(zero),
                    "layout_arg_keys": sorted(self.arg_keys),
                    "long_spans_nested_not_distinct_tasks": [{"name": n, "cat": c, "dur_ms": ms(d), "at_ms": ms(t - zero)}
                                   for t, d, n, c in sorted((s for s in spans if s[1] > LONG_MS * 1000), key=lambda s: -s[1])[:TRACE_CALLS]],
                    "by_name_cat": [{"name": n, "cat": c, "ph": p, "count": v[0], "dur_ms": ms(v[1])}
                                    for (n, c, p), v in sorted(self.names.items(), key=lambda kv: -kv[1][0])[:TRACE_TOP]],
                    "threads": [{"pid": p, "tid": t, "main": m} for (p, t), m in sorted(self.threads.items(), key=str)[:100]],
                    "function_calls": [{"function": f, "line": ln, "url": u, "count": v[0], "dur_ms": ms(v[1])}
                                       for (f, ln, u), v in sorted(self.calls.items(), key=lambda kv: -kv[1][1])[:TRACE_CALLS]],
                    "fields_seen": sorted(self.fields)}
            if self.inval_total:
                out["invalidations"] = self._inval_report()
            return out
