// A read-only snapshot: timestamps describe files, and retained delivered files await cleanup.
const esc = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

export function queueView(data) {
  if (!data || !Array.isArray(data.bots) || data.bots.some((bot) => !bot ||
      typeof bot.bot_id !== "string" || !Array.isArray(bot.updates) ||
      !(bot.saved_offset === null || Number.isSafeInteger(bot.saved_offset)) ||
      !(bot.offset_updated_at === null || typeof bot.offset_updated_at === "string") ||
      bot.updates.some((row) => !row || !Number.isSafeInteger(row.update_id) ||
        typeof row.dest_room !== "string" || !["queued", "delivered"].includes(row.state) ||
        typeof row.spool_updated_at !== "string")))
    throw new Error("Telegram queue metadata is unavailable or malformed");
  const note = "Snapshot only. File updated times are filesystem observations (UTC). Delivered means a retained file is covered by its delivery watermark and awaits cleanup; this is not delivery history.";
  const bots = data.bots.map((bot) => `<section><h3>Bot ${esc(bot.bot_id)}</h3>
    <p>Saved offset: ${esc(bot.saved_offset ?? "Absent")} · Offset file updated: ${esc(bot.offset_updated_at ?? "Absent")}</p>
    ${bot.updates.length ? `<table><thead><tr><th>Update</th><th>Destination room</th><th>State</th><th>Spool file updated (UTC)</th></tr></thead>
      <tbody>${bot.updates.map((row) => `<tr><td>${esc(row.update_id)}</td><td>${esc(row.dest_room)}</td><td>${esc(row.state)}</td><td>${esc(row.spool_updated_at)}</td></tr>`).join("")}</tbody></table>`
      : "<p>No retained updates.</p>"}</section>`).join("");
  return `<h2>Telegram queue</h2><p>${note}</p>${bots || "<p>No Telegram queue metadata is present.</p>"}`;
}
