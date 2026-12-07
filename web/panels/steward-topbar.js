// panels/steward-topbar.js — the Steward window's Memory, Disk, Weekly usage and Project Status cards (P38-4/5/8, owner room:802321).
// Pure: each card's HTML comes from the one GET /api/steward/topbar answer (the Steward room's cache of its last scheduled probes and of what its
// OC read from the rooms), so node tests the exact markup. A section the answer lacks is "unavailable", never a bar at zero or a guessed state.
import {render as usageRender} from "./usage.js";

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
export const PATH = "/api/steward/topbar";
export const WEEKLY_MIN = 10080;
export const REARM = 0.9;                       // the watch's own re-arm share (steward_watch.REARM): within 10% of the limit reads as near critical
const GB = 1024 ** 3, MB = 1024 ** 2;
const FLAGS = {warn: "NEAR CRITICAL", crit: "CRITICAL"};

export const bytes = (n) => (n >= GB ? `${(n / GB).toFixed(1)} GB` : `${Math.round(n / MB)} MB`);

export function ago(at, now = Date.now()) {
  const secs = Number.isFinite(at) ? Math.max(0, Math.floor(now / 1000 - at)) : null;
  return secs == null ? "" : secs < 120 ? `${secs}s` : secs < 7200 ? `${Math.floor(secs / 60)}m` : secs < 172800 ? `${Math.floor(secs / 3600)}h` : `${Math.floor(secs / 86400)}d`;
}

// ok | warn (within 10% of the limit, or for a `below` key within 10% of its floor) | crit (at or past it).
export function level(r) {
  const over = r.below ? r.value < r.threshold : r.value >= r.threshold;
  if (over) return "crit";
  return (r.below ? r.value <= r.threshold / REARM : r.value >= r.threshold * REARM) ? "warn" : "ok";
}

export function label(key) {
  if (key === "tsar_ws") return "TSaR memory";
  if (key === "free_ram") return "Free RAM";
  let m = /^disk:drive:(.+)$/.exec(key);
  if (m) return `Drive ${m[1]} free`;
  m = /^disk:(.+):(size|growth)$/.exec(key);
  return m ? `${m[1]} ${m[2]}` : key;
}

// A ceiling key fills toward its limit; a `below` key (free space) fills with what is free on a scale of twice its floor, a tick at the floor.
function bar(r) {
  const scale = r.below ? Math.max(r.value, r.threshold * 2) : r.threshold;
  const fill = Math.min(100, (r.value / (scale || 1)) * 100), tick = r.below ? (r.threshold / scale) * 100 : null;
  return `<span class="tb-bar"><i style="width:${fill.toFixed(1)}%"></i>${tick == null ? "" : `<u style="left:${tick.toFixed(1)}%"></u>`}</span>`;
}

function row(r) {
  const lv = level(r), text = r.below ? `${bytes(r.value)} free · floor ${bytes(r.threshold)}` : `${bytes(r.value)} of ${bytes(r.threshold)}`;
  return `<li class="tb-row tb-${lv}" data-key="${esc(r.key)}" title="${esc(label(r.key))}: ${esc(text)}"><span class="tb-label">${esc(label(r.key))}</span>${bar(r)}`
    + `<span class="tb-val">${esc(text)}</span>${FLAGS[lv] ? `<b class="tb-flag">${FLAGS[lv]}</b>` : ""}</li>`;
}

const unavailable = (title, why) => `<span class="telemetry-kicker">${esc(title)}</span><p class="tb-unavailable">Unavailable: ${esc(why)}</p>`;
const SEVERITY = {crit: 0, warn: 1, ok: 2};

// One probe card (memory or disk). `section` is the answer's {at, status, failed_at?, readings}.
export function probeCard(title, section, now = Date.now()) {
  const readings = Array.isArray(section?.readings) ? section.readings.filter((r) => r && Number.isFinite(r.value) && Number.isFinite(r.threshold)) : [];
  if (!readings.length) return unavailable(title, "no scheduled probe has reported yet");
  const rows = readings.map((r, i) => [SEVERITY[level(r)], i, r]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(([, , r]) => row(r));
  const worst = readings.map(level).sort((a, b) => SEVERITY[a] - SEVERITY[b])[0];
  const failed = section.status === "failed" ? ` · the last probe FAILED ${ago(section.failed_at, now)} ago, showing the reading before it` : "";
  return `<span class="telemetry-kicker">${esc(title)}</span><strong class="tb-head tb-${worst}">${FLAGS[worst] || "OK"}</strong>`
    + `<ul class="tb-rows">${rows.join("")}</ul><span class="tb-note">sampled ${ago(section.at, now)} ago${esc(failed)}</span>`;
}

// Weekly windows of one reporter per vendor, drawn by usage.js; nothing is added or averaged across rooms.
export function usageCard(data, now = Date.now()) {
  const reporters = (Array.isArray(data?.usage?.reporters) ? data.usage.reporters : [])
    .map((r) => ({...r, windows: (r.windows || []).filter((w) => w.minutes === WEEKLY_MIN)})).filter((r) => r.windows.length);
  const html = usageRender({reporters}, esc, now, "Weekly usage");
  return html || unavailable("Weekly usage", "no running room has reported a weekly window");
}

// Rooms listed: every one with a ledger sample plus every registered room that is not hidden, up or not, so a dormant or not-yet-read room says so
// (a hidden room is listed only once it has a sample, as the owner's hide holds on Active Rooms). Its state word is the port's
// (running / stopped), never the room's Live/Away/Dormant mode. `rooms` is /api/rooms' rows. Percent is (done + deferred) / total; no items is "no ledger", never 0%.
export function projects(data, rooms) {
  const samples = new Map((Array.isArray(data?.projects) ? data.projects : []).map((p) => [p.room, p]));
  const known = new Map((rooms || []).filter((r) => r.id !== "steward").map((r) => [r.id, r]));
  const ids = [...new Set([...samples.keys(), ...[...known.values()].filter((r) => !r.hidden).map((r) => r.id)])];
  return ids.map((id) => {
    const reg = known.get(id), s = samples.get(id);
    const state = !reg ? null : reg.status?.up === true ? "running" : reg.status?.up === false ? "stopped" : "unknown";     // what the port says, not the room's mode
    const total = s?.total, pct = s && total > 0 ? Math.round(((s.done + s.deferred) / total) * 100) : null;
    return {id, name: reg?.display_name || id, state, sample: s || null, pct};
  }).sort((a, b) => (a.state === "running" ? 0 : 1) - (b.state === "running" ? 0 : 1) || a.name.localeCompare(b.name));
}

export function projectsCard(data, rooms, now = Date.now()) {
  const list = projects(data, rooms);
  if (!list.length) return unavailable("Project Status", "no room has a ledger sample yet");
  const rows = list.map((p) => {
    const note = !p.sample ? "no check-in sample yet" : p.pct == null ? "no ledger items" : `${p.sample.done + p.sample.deferred} of ${p.sample.total} items · checked ${ago(p.sample.sampled_at, now)} ago`;
    return `<li class="tb-row tb-project" data-room="${esc(p.id)}" title="${esc(note)}"><span class="tb-label">${esc(p.name)}`
      + `${p.state ? ` <em class="tb-state">${p.state}</em>` : ""}</span>`
      + (p.pct == null ? `<span class="tb-bar tb-empty"></span>` : `<span class="tb-bar"><i style="width:${p.pct}%"></i></span>`)
      + `<span class="tb-val">${p.pct == null ? "—" : `${p.pct}%`}</span></li>`;
  });
  return `<span class="telemetry-kicker">Project Status</span><ul class="tb-rows">${rows.join("")}</ul>`;
}

// Wire the cards. `api` is the page's; `active()` is true in the Steward window; `repaint` redraws the slots. One read when the window turns out to be
// the Steward's, then on refresh() (the page's minute timer). An older read is dropped.
export function init({api, active, repaint}) {
  const st = {data: null, error: "", stamp: 0, tried: false};
  async function refresh() {
    if (!active()) return;
    st.tried = true;
    const mine = ++st.stamp;
    try {
      const out = await api.get(PATH);
      if (mine !== st.stamp) return;
      st.data = out; st.error = "";
    } catch (e) {
      if (mine !== st.stamp) return;
      st.data = null; st.error = e.message;
    }
    repaint();
  }
  return {view: () => ({data: st.data, error: st.error}), refresh, ensure: () => { if (!st.tried) refresh(); }};
}

// The four slots' HTML from one view; a failed read is every card's reason.
export function cardsHtml(view, rooms, now = Date.now()) {
  if (!view.data) {
    const why = view.error || "reading the Steward's cache";
    return {memory: unavailable("Memory", why), disk: unavailable("Disk", why), usage: unavailable("Weekly usage", why), projects: unavailable("Project Status", why)};
  }
  return {memory: probeCard("Memory", view.data.memory, now), disk: probeCard("Disk", view.data.disk, now), usage: usageCard(view.data, now),
          projects: projectsCard(view.data, rooms, now)};
}
