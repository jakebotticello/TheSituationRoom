// P38-6: the Steward window's Rulings card (panels/rulings.js). Node, no browser: the module takes the page's api and room.
import assert from "node:assert/strict";
import test from "node:test";
import {feedPath, rulings, cardHtml, init} from "../panels/rulings.js";

const note = (seq, meta, from = "stew") => ({id: `room:${seq}`, seq, ts: "2026-11-10T15:00:00Z", from, kind: "system", arc: "steward", body: "note: x",
  meta: {event: "note", chair: "stew", generation: 1, ruling: `ruling ${seq}`, why: `why ${seq}`, ...meta}});
const fmt = (ts) => `T(${ts})`;

test("the feed is the newest 30 of Stew's note lines: before=cursor+1, this arc, from stew, system lines whose body starts note:", () => {
  assert.equal(feedPath("steward", 500), "/api/stream?before=501&arc=steward&from=stew&kind=system&q=note%3A&limit=30");
  assert.equal(feedPath("a b", 0), "/api/stream?before=1&arc=a%20b&from=stew&kind=system&q=note%3A&limit=30");
});

test("only Stew's live notes are rulings, newest first: other chairs, non-notes, tombstones, none-notes and superseded notes are out", () => {
  const events = [
    note(10, {}), note(11, {}), note(12, {supersedes: ["room:10"]}), note(13, {chair: "revw"}, "revw"),
    {id: "room:14", seq: 14, kind: "system", from: "stew", body: "approval: x", meta: {event: "approval"}}, {id: "room:15", seq: 15, kind: "say", from: "stew", body: "hi"},
    note(16, {supersedes: ["room:11"], retire: true, ruling: "retired room:11"}), note(17, {none: true, ruling: null}), note(18, {}),
  ];
  assert.deepEqual(rulings(events).map((r) => r.id), ["room:18", "room:12"]);
  assert.deepEqual(rulings(events)[0], {id: "room:18", ts: "2026-11-10T15:00:00Z", ruling: "ruling 18", why: "why 18"});
  assert.deepEqual(rulings(undefined), []);
});

test("the card lists each ruling with its time and why, escapes text, scrolls in the directive list, and says Loading, empty or the error", () => {
  const html = cardHtml({items: [{id: "room:9", ts: "t1", ruling: "tell <b>tsar</b> to move", why: "stalled & idle"}], error: ""}, fmt);
  assert.match(html, /<ul class="directive-list rulings-list">/);
  assert.match(html, /data-ruling="room:9"[^]*T\(t1\)[^]*<b>tell &lt;b&gt;tsar&lt;\/b&gt; to move<\/b>[^]*stalled &amp; idle/);
  assert.match(html, /Rulings <b class="directive-count">1<\/b>/);
  assert.match(cardHtml({items: null, error: ""}, fmt), /Loading…/);
  assert.match(cardHtml({items: [], error: ""}, fmt), /No rulings yet\./);
  assert.match(cardHtml({items: [], error: "boom <x>"}, fmt), /role="alert">boom &lt;x&gt;</);
});

function rig({active = true, arc = "steward", cursor = 700} = {}) {
  const on = {}, urls = [], pending = [], painted = [];
  const room = {arc, cursor, on: (type, fn) => { on[type] = fn; return room; }};
  const api = {get: (path) => { urls.push(path); return new Promise((ok, no) => pending.push({ok, no})); }};
  const card = init({api, room, active: () => active, repaint: () => painted.push(card.view().items?.map((r) => r.id) ?? null)});
  return {room, on, urls, pending, painted, card, setActive: (v) => { active = v; }};
}
const tick = () => new Promise((r) => setImmediate(r));

test("a read goes to the exact URL at the room's cursor, paints Stew's rulings, and runs only in the Steward window with an arc", async () => {
  const t = rig({active: false});
  t.card.ensure(); await tick();
  assert.deepEqual(t.urls, []);                                  // not the Steward window: no read, and ensure() may try again
  t.setActive(true); t.card.ensure();
  assert.deepEqual(t.urls, ["/api/stream?before=701&arc=steward&from=stew&kind=system&q=note%3A&limit=30"]);
  t.pending[0].ok({events: [note(5, {}), note(6, {chair: "revw"}, "revw")]}); await tick();
  assert.deepEqual(t.painted, [["room:5"]]);
  t.card.ensure(); assert.equal(t.urls.length, 1);               // read once; a repaint does not re-read
});

test("a new note by Stew re-reads, another chair's note and a non-note do not, and a late answer for an older read is dropped", async () => {
  const t = rig();
  t.on.append({meta: {event: "note", chair: "revw"}});
  t.on.append({meta: {event: "directive"}});
  assert.equal(t.urls.length, 0);
  t.on.append({meta: {event: "note", chair: "stew"}}); t.on.append({meta: {event: "note", chair: "stew"}});
  assert.equal(t.urls.length, 2);
  t.pending[1].ok({events: [note(8, {})]}); await tick();
  t.pending[0].ok({events: [note(7, {})]}); await tick();        // the older read answers last: dropped
  assert.deepEqual(t.painted, [["room:8"]]);
});

test("an arc change clears the card and re-reads; a failed read shows its message and keeps the page alive", async () => {
  const t = rig();
  t.on.arc(); t.room.arc = "other"; t.on.arc();
  assert.equal(t.urls.length, 2);
  t.pending[0].ok({events: [note(3, {})]}); await tick();        // arc "steward" answer arrives after the room moved on: dropped
  assert.deepEqual(t.painted, []);
  t.pending[1].no(new Error("boom")); await tick();
  assert.equal(t.card.view().error, "boom");
  assert.equal(t.painted.length, 1);
});

test("the page mounts the card in the Steward-only ribbon slot, painted with the ET formatter, and the slot's grid column exists", async () => {
  const {readFileSync} = await import("node:fs");
  const page = readFileSync(new URL("../index.html", import.meta.url), "utf8"), css = readFileSync(new URL("../room.css", import.meta.url), "utf8");
  assert.match(page, /<div id="stewardRulings" class="steward-slot" hidden><\/div>/);
  assert.match(page, /rulingsCard\.init\(\{api, room, active: inStewardWindow, repaint: \(\) => paintStewardRulings\(\)\}\)/);
  assert.match(page, /rulingsSlot\.hidden = !inStewardWindow\(\);[^]*rulingsCard\.cardHtml\(rulings\.view\(\), fmtDateTime\)/);
  assert.match(css, /html\[data-window="steward"\] \.status-ribbon \{ display: grid; grid-template-columns: repeat\(auto-fit, minmax\(11rem, 1fr\)\); \}/);      // P38-9: six cards, Rulings fourth
  assert.match(css, /html\[data-window="steward"\] #stewardRulings \{ order: 4; \}/);
});
