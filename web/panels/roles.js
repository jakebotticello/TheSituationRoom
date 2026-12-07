// Settings shows the frozen role table; only lifecycle limits are editable here.
export function live(config, role) {
  return (config?.role_table || config?.roles || {})[role] || {};
}

export const holders = (config, role) => Object.entries(config?.chairs || {})
  .filter(([, c]) => (c.roles || []).includes(role)).map(([k]) => k).sort();

// oc#182: a role's lifecycle limits are LIVE room state, not room.toml: Save posts them and the room applies them at
// once. The fields are in thousands of tokens; the room stores tokens. The checks mirror roomconfig.check_limits; the
// room's is the one that decides, and it also holds each holder's hard stop under its model's ceiling.
export const LIMITS = [["seam", "Find a seam at"], ["handoff", "Hand off at"], ["hard", "Hard stop at"]];

// What the room publishes for a role, in k: {seam, handoff, hard}, or null before the config has any.
export function liveLimits(config, role) {
  const l = (config?.role_limits || {})[role];
  return l ? Object.fromEntries(LIMITS.map(([k]) => [k, String(l[k] / 1000)])) : null;
}

// "" when the k values are whole numbers with 0 < seam < handoff < hard, else why not.
export function checkLimits(k) {
  const n = LIMITS.map(([f]) => Number(k?.[f]));
  if (!LIMITS.every(([f], i) => /^\d+$/.test(String(k?.[f] ?? "").trim()) && n[i] > 0)) return "whole numbers of k, above 0";
  return n[0] < n[1] && n[1] < n[2] ? "" : "seam < hand off < hard stop";
}

// The POST /api/roles/limits body for k values.
export const limitsBody = (role, k) => ({role, ...Object.fromEntries(LIMITS.map(([f]) => [f, Number(k[f]) * 1000]))});

// What Save says about the POST's answer (cxqc room:133932): the role_limits event it names, or plainly that it has none.
export function limitsResult(r) {
  if (r?.audit_error) return {tone: "warn", text: `Saved and live, but not recorded: ${r.audit_error}`};
  if (typeof r?.event !== "string" || !/^room:\d+$/.test(r.event))
    return {tone: "bad", text: "The room said OK but returned no role_limits event. Do not assume it changed."};
  return {tone: "ok", text: `Saved as ${r.event}; live now.`};
}

// The limits fieldset: `k` is the edit (or the live values), `live` what the room publishes. Save is off while the edit
// is invalid or unchanged.
function limitsBox(k, live, esc) {
  if (!k) return "";
  const bad = checkLimits(k), same = live && LIMITS.every(([f]) => String(k[f]).trim() === live[f]);
  return `<fieldset class="role-limits"><legend>Context limits (thousands of tokens used)</legend>` +
    LIMITS.map(([f, label]) => `<label>${label}<input data-limit="${f}" inputmode="numeric" value="${esc(k[f])}"></label>`).join("") +
    (bad ? `<small class="role-err">${esc(bad)}</small>` : "") +
    `<button data-limits-save${bad || same ? " disabled" : ""}>Save limits</button><div class="note role-limits-result"></div></fieldset>`;
}


export function card(role, config, esc, override, limits = liveLimits(config, role)) {
  const row = live(config, role), color = row.color || "#87a7ce", who = holders(config, role);
  const seat = (config?.role_seats || {})[role];     // orch#89: what a NEW seat of this role starts on
  const values = [
    ["Title", row.role], ["Name", row.name], ["Purpose", row.purpose], ["Skill", row.skill],
    ["Aliases", (row.aliases || []).join(", ")],
    ["Seed permissions", (row.permissions || []).join(", ") || "none"],
    ["Behaviors", (row.behaviors || []).join(", ")],
    ["Color", color],
    ...Object.entries((config?.role_models || {})[role] || {}).map(([vendor, id]) => [vendor + " model", id]),
    ...(seat ? [["New seat", [seat.vendor, seat.model].filter(Boolean).join(" ")]] : []),
  ];
  return `<section class="settings-card role-card" data-role="${esc(role)}" style="--role:${esc(color)}">
    <header><span class="role-key">${esc(role)}</span></header>
    ${values.map(([label, value]) => `<label>${esc(label)}<span>${esc(value || "")}</span></label>`).join("")}
    ${override && override !== color ? `<p class="note">This workspace's swatch shows ${esc(override)} instead. <button class="quiet" data-clear-override>Use the room's</button></p>` : ""}
    ${limitsBox(limits, liveLimits(config, role), esc)}
    <p class="note">${who.length ? `${who.length} chair${who.length > 1 ? "s" : ""} hold ${esc(role)}: ${esc(who.join(", "))}` : `No chair holds ${esc(role)}`}</p>
  </section>`;
}
