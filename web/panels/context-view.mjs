// The one meter calculation used by the roster, dashboard and seat tiles.
export function contextView(row) {
  const c = row.context || {};
  const used = c.used == null ? null : Number(c.used);
  const seam = Number(c.seam), limit = Number(c.limit);
  const lifecycle = Number.isFinite(used) && Number.isFinite(seam) && Number.isFinite(limit) && limit > 0;
  if (lifecycle) {
    const headroom = 100 * (limit - used) / limit;
    return {headroom, bar: Math.max(0, Math.min(100, headroom)),
      tone: used > limit ? "critical" : used >= seam ? "warn" : "ok",
      title: `${used.toLocaleString()} used · ${limit.toLocaleString()} handoff limit · ${seam.toLocaleString()} warning seam · full context window ${c.window == null ? "unknown" : Number(c.window).toLocaleString()} · ${c.source || "unknown source"}`};
  }
  const pct = c.pct == null ? null : Number(c.pct);
  const known = Number.isFinite(pct) && c.window != null;
  const headroom = known ? 100 - pct : null;
  return {headroom, bar: headroom == null ? 0 : Math.max(0, Math.min(100, headroom)),
    tone: known && pct >= 90 ? "critical" : known && pct >= 80 ? "warn" : "ok",
    title: c.error || c.why || (known ? `Full context window: ${Number(c.window).toLocaleString()} tokens · ${pct.toFixed(0)}% used · ${c.source || "unknown source"}` : `${c.used ?? "unknown"} tokens used · full context window unknown`)};
}

const html = (value) => String(value).replace(/[&<>"']/g, (char) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);

export function meterHtml(c, {cls = "headroom", unit = "free", unknown = "unknown"} = {}) {
  const label = c.headroom == null ? unknown : `${c.headroom.toFixed(0)}% ${unit}`;
  return `<span class="${html(cls)} ${html(c.tone)}" title="${html(c.title)}"><span>${html(label)}</span><i><b style="width:${c.bar}%"></b></i></span>`;
}
