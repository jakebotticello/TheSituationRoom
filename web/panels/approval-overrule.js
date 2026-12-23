// approval-overrule.js v1.1 — One permission action used by the Desk and Stream. Preview and issue stay bound to the same row.
import {api as roomApi} from "/web/room.js";

const terminal = new Set(["consumed", "expired", "allowed", "dismissed", "superseded"]);
export function mountAction(host, row, {api = roomApi, changed = () => {}, presentation = "default"} = {}) {
  const desk = presentation === "desk";
  let preview = null, busy = false;
  const label = document.createElement("div"); label.className = "note approval-status";
  const controls = document.createElement("div"); controls.className = "approval-controls";
  const full = document.createElement("pre"); full.style.whiteSpace = "pre-wrap";
  full.className = "approval-call";
  if (desk) { full.tabIndex = 0; full.hidden = true; full.setAttribute("aria-label", "Complete permission call"); }
  const result = document.createElement("div"); result.className = "note approval-result"; result.setAttribute("role", "status");
  if (desk) host.append(label, full, controls, result);
  else host.append(label, controls, full, result);
  const button = (text, key, run) => {
    const b = document.createElement("button"); b.textContent = text; b.dataset[key] = "";
    b.addEventListener("click", run); controls.appendChild(b); return b;
  };
  const status = () => {
    label.textContent = `${row.chair || "chair"} · ${row.approval} · ${row.state || "denied"}`;
    if (row.mode === "held") label.textContent += " · held original call";
  };
  function paint() {
    controls.replaceChildren(); status();
    if (row.available === false) { result.textContent = row.reason || "Complete call unavailable"; return; }
    if (terminal.has(row.state)) { result.textContent = `Permission ${row.state}${row.reason ? " · " + row.reason : ""}`; return; }
    // Set aside: a log note only. It grants and revokes nothing, and a held or issued call keeps its place on the list.
    if (row.state === "denied") button("Dismiss", "dismiss", async () => {
      if (busy) return;
      busy = true; result.textContent = "Recording dismissal…";
      try {
        const body = {approval: row.approval, call_sha256: preview?.call_sha256 || row.call_sha256};
        const echo = await api.post("/api/approvals/dismiss", body);
        if (!echo || !/^room:\d+$/.test(echo.id) || echo.approval !== body.approval || echo.call_sha256 !== body.call_sha256
            || echo.state !== "dismissed") throw new Error("Dismissal echo mismatch; nothing confirmed");
        row = {...row, state: "dismissed"}; result.textContent = `Dismissed · ${echo.id}`;
        changed(echo);
      } catch (e) { result.textContent = `Dismissal not confirmed: ${e.message}`; }
      finally { busy = false; paint(); }
    });
    if (!preview) {
      button("Review call to overrule", "overrulePreview", async () => {
        if (busy) return;
        busy = true; result.textContent = "Loading complete call…";
        try {
          const p = await api.post("/api/approvals/preview", {approval: row.approval});
          if (!p || p.approval !== row.approval || !p.call || !/^[a-f\d]{64}$/i.test(p.call_sha256)
              || (row.call_sha256 && row.call_sha256 !== p.call_sha256)) throw new Error("Private preview echo mismatch");
          preview = p; row = {...row, state: p.state, available: p.available ?? true, mode: p.mode};
          full.textContent = JSON.stringify(p.call, null, 2);
          if (desk) full.hidden = false;
          result.textContent = "Review the complete call before granting permission.";
        } catch (e) { result.textContent = `Preview unreadable: ${e.message}`; }
        finally { busy = false; paint(); if (desk && preview) full.focus(); }
      });
      return;
    }
    if (row.state === "issued") { result.textContent = "Permission issued · admission pending"; return; }
    const issueButton = button("Overrule once", "overruleIssue", () => issue());
    const input = document.createElement("input"); input.type = "text"; input.placeholder = "chimichanga";
    input.dataset.overruleWord = ""; input.setAttribute("aria-label", "Permission reply");
    if (desk) {
      const field = document.createElement("label"); field.className = "approval-word"; field.textContent = "Permission reply";
      field.appendChild(input); controls.appendChild(field);
    } else controls.appendChild(input);
    const reply = button("Send permission reply", "overruleReply", () => issue(input.value));
    reply.disabled = true;
    input.addEventListener("input", () => { reply.disabled = busy || input.value.trim().toLowerCase() !== "chimichanga"; });
    async function issue(word) {
      if (busy || (word !== undefined && word.trim().toLowerCase() !== "chimichanga")) return;
      busy = true; issueButton.disabled = reply.disabled = true;
      result.textContent = "Recording permission…";
      try {
        const body = {approval: row.approval, call_sha256: preview.call_sha256};
        if (word !== undefined) body.body = word;
        const receipt = await api.post("/api/approvals/overrule", body);
        if (!receipt || !/^room:\d+$/.test(receipt.id) || receipt.approval !== body.approval
            || receipt.call_sha256 !== body.call_sha256 || !["issued", "consumed", "expired"].includes(receipt.state)) {
          throw new Error("Permission receipt echo mismatch; no recorded permission confirmed");
        }
        row = {...row, state: receipt.state, mode: receipt.mode}; status();
        result.textContent = `Permission ${receipt.state} · ${receipt.id}`;
        changed(receipt);
      } catch (e) { result.textContent = `Permission not confirmed: ${e.message}`; }
      finally { busy = false; issueButton.disabled = terminal.has(row.state) || row.state === "issued";
        reply.disabled = issueButton.disabled || input.value.trim().toLowerCase() !== "chimichanga"; }
    }
  }
  paint();
}
