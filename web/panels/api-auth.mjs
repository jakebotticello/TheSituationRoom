/* api-auth.mjs v1.3: cockpit key entry and room billing choices. Keys live only in the password field and POST body. */
const VENDORS = [["claude", "Anthropic"], ["codex", "OpenAI"]];
const ROUTE = "/api/provider-auth";

// The server's word for a vendor whose API billing cannot work (P54-46): a reason string, or null when it can. Anything else is a bad row.
const unavailableOk = (row) => row.api_unavailable === null || typeof row.api_unavailable === "string";

export function confirmed(row, request) {
  return ["set_key", "clear_key", "set_mode"].includes(request.action) && row?.vendor === request.vendor && typeof row.key_set === "boolean" && Number.isInteger(row.max_chars) && row.max_chars > 0 && ["sub", "api"].includes(row.auth_mode) && unavailableOk(row) &&
    (request.action === "set_key" ? row.key_set : request.action === "clear_key" ? !row.key_set : row.auth_mode === request.auth_mode);
}

export function mount(root, api) {
  root.innerHTML = "<h3>API Keys and Billing</h3><p>Keys are shared by every room for this Windows user. Billing choices apply to this room's new chair launches; running chairs keep their current mode.</p>" +
    "<p>API mode supports headless and stream Claude and OpenAI (Codex) app-server chairs. Terminal launches require subscription mode.</p>" +
    "<p>API keys are fenced by the room's permissions. They are available to the launched process and its children.</p>";
  const note = document.createElement("div");
  note.className = "note"; note.setAttribute("role", "status");
  const controls = new Map();
  let busy = false;
  function paint(row) {
    const c = controls.get(row.vendor);
    if (!c) throw new Error("unknown vendor");
    c.state.textContent = row.key_set ? "Key set" + (row.updated_at ? " · " + row.updated_at : "") : "No key set";
    if (row.api_unavailable) c.state.textContent += ". " + row.api_unavailable + (row.auth_mode === "api" ? " The stored choice is API, so launches are refused until Subscription is selected." : "");
    else if (row.auth_mode === "api" && !row.key_set) c.state.textContent += ". API launches will fail until a key is set or subscription is selected.";
    c.mode.value = row.auth_mode;
    c.input.maxLength = row.max_chars;
    c.known = true;
    c.apiOption.textContent = row.api_unavailable ? "API billing (unavailable)" : "API billing";
    c.apiOption.disabled = !row.key_set || !!row.api_unavailable;
    c.clear.disabled = !row.key_set;
    c.mode.disabled = false;
  }
  function lock(value) {
    busy = value;
    for (const c of controls.values()) {
      for (const el of [c.input, c.set, c.clear]) el.disabled = value;
      c.mode.disabled = value || !c.known;
    }
    refreshButton.disabled = value;
  }
  async function refresh() {
    if (busy) return;
    lock(true);
    try {
      const response = await api.get(ROUTE);
      if (!Array.isArray(response?.vendors) || response.vendors.length !== 2) throw new Error("bad state");
      const byVendor = new Map(response.vendors.map((row) => [row.vendor, row]));
      for (const [vendor] of VENDORS) {
        const row = byVendor.get(vendor);
        if (!row || typeof row.key_set !== "boolean" || !Number.isInteger(row.max_chars) || row.max_chars < 1 || !["sub", "api"].includes(row.auth_mode) || !unavailableOk(row)) throw new Error("bad state");
      }
      lock(false);
      for (const row of response.vendors) paint(row);
      note.textContent = "";
    } catch (_) {
      lock(false);
      for (const c of controls.values()) { c.known = false; c.mode.disabled = true; }
      note.textContent = "Could not read API key and billing state. Refresh before changing billing.";
    }
  }
  async function write(request) {
    if (busy) return;
    lock(true); note.textContent = "Saving…";
    try {
      const response = await api.post(ROUTE, request);
      if (!confirmed(response, request)) throw new Error("unconfirmed change");
      lock(false); paint(response);
      note.textContent = request.action === "set_mode" ? "Billing choice saved for new launches." : request.action === "clear_key" ? "Key cleared." : "Key saved.";
    } catch (error) {
      lock(false);
      for (const c of controls.values()) { c.known = false; c.mode.disabled = true; }
      const reason = typeof error?.message === "string" ? error.message.slice(0, 300) : "";
      note.textContent = (reason ? reason + " · " : "") + "The change was not confirmed. Refresh to read the stored state.";
    }
  }
  for (const [vendor, label] of VENDORS) {
    const group = document.createElement("div");
    const title = document.createElement("h4"); title.textContent = label;
    const state = document.createElement("div"); state.className = "note"; state.textContent = "Refresh to read key state.";
    const row = document.createElement("div"); row.className = "setting-row";
    const input = document.createElement("input"); input.type = "password"; input.autocomplete = "off"; input.maxLength = 0;
    input.setAttribute("aria-label", label + " API key"); input.placeholder = "API key"; input.spellcheck = false;
    const set = document.createElement("button"); set.textContent = "Set";
    const clear = document.createElement("button"); clear.className = "quiet"; clear.textContent = "Clear";
    const mode = document.createElement("select"); mode.setAttribute("aria-label", label + " billing"); mode.disabled = true;
    const subOption = document.createElement("option"); subOption.value = "sub"; subOption.textContent = "Subscription";
    const apiOption = document.createElement("option"); apiOption.value = "api"; apiOption.textContent = "API billing";
    mode.append(subOption, apiOption);
    set.addEventListener("click", () => {
      const key = input.value.trim(); input.value = "";
      if (!key) { note.textContent = "Enter a key before choosing Set."; return; }
      return write({action: "set_key", vendor, key});
    });
    clear.addEventListener("click", () => { input.value = ""; write({action: "clear_key", vendor}); });
    mode.addEventListener("change", () => write({action: "set_mode", vendor, auth_mode: mode.value}));
    row.append(input, set, clear, mode); group.append(title, state, row); root.append(group);
    controls.set(vendor, {state, input, set, clear, mode, apiOption});
  }
  const refreshButton = document.createElement("button"); refreshButton.className = "quiet"; refreshButton.textContent = "Refresh";
  refreshButton.addEventListener("click", refresh); root.append(refreshButton, note);
  return {refresh};
}
