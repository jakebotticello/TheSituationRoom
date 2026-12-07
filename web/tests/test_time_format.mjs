import assert from "node:assert/strict";
import test from "node:test";

// time.js reads the page's <meta name="room-zone"> once at load, so each zone is its own module instance (a distinct query string).
async function load(zone) {
  const saved = globalThis.document;
  globalThis.document = zone === null ? undefined : {querySelector: (sel) => sel === 'meta[name="room-zone"]' ? {content: zone} : null};
  try { return await import(`../time.js?zone=${zone}`); } finally { globalThis.document = saved; }
}

const ny = await load("America/New_York");
const {fmtTime, fmtDate, fmtDateTime} = ny;

test("New York display time follows winter and summer offsets", () => {
  assert.equal(fmtTime("2026-01-15T20:07:00Z"), "15:07");
  assert.equal(fmtTime("2026-07-15T20:07:00Z"), "16:07");
  assert.equal(fmtDateTime("2026-07-15T20:07:00Z"), "07/15/26 16:07");
});

test("date follows the New York wall clock across a UTC day boundary", () => {
  assert.equal(fmtDate("2026-01-01T02:03:00Z"), "12/31/25");
  assert.equal(fmtDateTime("2026-01-01T02:03:00Z"), "12/31/25 21:03");
});

test("epoch-second hold expiry is converted explicitly before display", () => {
  const expiresAtSeconds = Date.parse("2026-01-01T02:03:00Z") / 1000;
  assert.equal(fmtDateTime(expiresAtSeconds * 1000), "12/31/25 21:03");
});

test("daylight saving transitions use the actual instant", () => {
  assert.equal(fmtDateTime("2026-03-08T06:59:00Z"), "03/08/26 01:59");
  assert.equal(fmtDateTime("2026-03-08T07:00:00Z"), "03/08/26 03:00");
  assert.equal(fmtDateTime("2026-11-01T05:59:00Z"), "11/01/26 01:59");
  assert.equal(fmtDateTime("2026-11-01T06:00:00Z"), "11/01/26 01:00");
});

test("the page's room-zone meta picks the zone: a Los Angeles machine reads Los Angeles, not New York", async () => {
  const la = await load("America/Los_Angeles");
  assert.equal(la.fmtTime("2026-07-15T20:07:00Z"), "13:07");
  assert.equal(la.fmtDateTime("2026-01-01T02:03:00Z"), "12/31/25 18:03");
  assert.equal(la.fmtDateTime("2026-03-08T09:59:00Z"), "03/08/26 01:59");      // Pacific changes at 10:00Z, not New York's 07:00Z
});

test("a page with no room-zone meta reads UTC, the daemon's default", async () => {
  const none = await load(null);
  assert.equal(none.fmtTime("2026-07-15T20:07:00Z"), "20:07");
  assert.equal(none.fmtDateTime("2026-01-01T02:03:00Z"), "01/01/26 02:03");
});

test("the label after a time follows the zone: ET for New York, the zone's name for any other, UTC with no meta", async () => {
  assert.equal(ny.zoneLabel, "ET");
  assert.equal((await load("America/Los_Angeles")).zoneLabel, "America/Los_Angeles");
  assert.equal((await load(null)).zoneLabel, "UTC");
});

test("missing and invalid timestamps have a quiet placeholder", () => {
  for (const value of [null, "", "not a date"]) {
    assert.equal(fmtTime(value), "—");
    assert.equal(fmtDate(value), "—");
    assert.equal(fmtDateTime(value), "—");
  }
});
