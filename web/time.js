// All app-generated dates and times on the person's screen use the machine's working zone: the daemon's machine-config time_zone, served in
// every page as <meta name="room-zone"> (room/server.py _inject_token). A page with no such meta (a static server, node) reads UTC, the
// daemon's own default. Read once, synchronously, before the formatters below are built.
const zoneMeta = typeof document === "undefined" ? null : document.querySelector('meta[name="room-zone"]');
const options = {timeZone: zoneMeta?.content || "UTC"};
export const zoneLabel = options.timeZone === "America/New_York" ? "ET" : options.timeZone;      // the label that goes after a time: "ET" for New York, else the zone's name (room/canon_serve.py)
const time = new Intl.DateTimeFormat("en-GB", {...options, hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const date = new Intl.DateTimeFormat("en-US", {...options, day: "2-digit", month: "2-digit", year: "2-digit"});

function valid(value) {
  if (value == null || value === "") return null;
  const parsed = value instanceof Date ? value : new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export const fmtTime = (value) => { const d = valid(value); return d ? time.format(d) : "—"; };
export const fmtDate = (value) => { const d = valid(value); return d ? date.format(d) : "—"; };
export const fmtDateTime = (value) => { const d = valid(value); return d ? `${date.format(d)} ${time.format(d)}` : "—"; };
