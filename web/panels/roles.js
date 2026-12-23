// Settings shows the frozen role table; only lifecycle limits are editable here.
export function live(config, role) {
  return (config?.role_table || config?.roles || {})[role] || {};
}

// The label a role shows (roles.toml `name`: ORCH, ENGI, ...); its key when the row has none, so nothing renders blank.
export const label = (config, role) => live(config, role).name || role;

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

export function idleBody(value) {
  const minutes = Number(value);
  return /^\d+$/.test(String(value).trim()) && Number.isSafeInteger(minutes) && minutes > 0 ? {minutes} : null;
}

export function idleResult(result, minutes) {
  if (result?.minutes !== minutes)
    return {tone: "bad", text: "The room did not confirm the requested minutes. Do not assume it changed."};
  if (result.audit_error) return {tone: "warn", text: `Saved ${minutes} minutes, but not recorded: ${result.audit_error}`};
  if (!/^room:\d+$/.test(result.event || ""))
    return {tone: "bad", text: "The room returned no idle policy event. Do not assume it changed."};
  return {tone: "ok", text: `Saved ${minutes} minutes as ${result.event}; live now.`};
}

export function idleBox(config, value, esc) {
  const live = config?.idle_stop_minutes;
  if (live == null) return "";
  const edit = value ?? String(live), request = idleBody(edit);
  return `<fieldset class="role-limits" data-idle-policy><legend>Idle Seats</legend>` +
    `<label>Stop after minutes<input data-idle-minutes inputmode="numeric" value="${esc(edit)}"></label>` +
    `<p class="note">Applies to this whole room. Protected seats keep running; other idle seats resume when mail arrives.</p>` +
    `<button data-idle-save${!request || request.minutes === live ? " disabled" : ""}>Save idle timeout</button>` +
    `<div class="note" data-idle-result></div></fieldset>`;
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
  return `<fieldset class="role-limits"><legend>Context Limits</legend><p class="note">In thousands of tokens. Saved limits take effect immediately.</p><div class="role-limit-fields">` +
    LIMITS.map(([f, label]) => `<label>${label}<input data-limit="${f}" inputmode="numeric" value="${esc(k[f])}"></label>`).join("") + `</div>` +
    (bad ? `<small class="role-err">${esc(bad)}</small>` : "") +
    `<div class="settings-card-foot"><div class="note role-limits-result" role="status"></div><button data-limits-save${bad || same ? " disabled" : ""}>Save limits</button></div></fieldset>`;
}


export function card(role, config, esc, override, limits = liveLimits(config, role)) {
  const row = live(config, role), color = row.color || "#87a7ce", who = holders(config, role);
  const seat = (config?.role_seats || {})[role];     // orch#89: what a NEW seat of this role starts on
  const values = [
    ["Name", row.name], ["Skill", row.skill],
    ["Aliases", (row.aliases || []).join(", ")],
    ["Seed Permissions", (row.permissions || []).join(", ") || "none"],
    ["Behaviors", (row.behaviors || []).join(", ")],
    ["Color", color],
    ...Object.entries((config?.role_models || {})[role] || {}).map(([vendor, id]) => [vendor.charAt(0).toUpperCase() + vendor.slice(1) + " Model", id]),
    ...(seat ? [["New Seat", [seat.vendor, seat.model].filter(Boolean).join(" ")]] : []),
  ];
  return `<section class="settings-card role-card" data-role="${esc(role)}" style="--role:${esc(color)}">
    <header><span class="role-dot" aria-hidden="true"></span><h3>${esc(row.role || role)}</h3><span class="role-key">${esc(label(config, role))}</span></header>
    <p class="role-purpose">${esc(row.purpose || "")}</p>
    ${limitsBox(limits, liveLimits(config, role), esc)}
    <details class="settings-disclosure" data-role-detail="definition"><summary>Role Definition</summary>
      <dl class="role-meta">${values.map(([label, value]) => `<dt>${esc(label)}</dt><dd>${esc(value || "")}</dd>`).join("")}</dl>
      ${override && override !== color ? `<p class="note">This workspace's swatch shows ${esc(override)} instead. <button class="quiet" data-clear-override>Use the room's</button></p>` : ""}
    </details>
    <details class="settings-disclosure" data-role-detail="holders"><summary>Chairs With This Role (${who.length})</summary>
      ${who.length ? `<ul class="role-holder-list">${who.map((name) => `<li>${esc(name)}</li>`).join("")}</ul>` : `<p class="note">No chair holds ${esc(label(config, role))}</p>`}
    </details>
  </section>`;
}
