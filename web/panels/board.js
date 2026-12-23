// panels/board.js — THE BUILD BOARD page, read-only: the four counts, their meter, and the one selected status's list.
// Input is board.py's own shape ({error, boards: [{arc, instance, items: [{key, id, section, lede, summary, owner, home,
// trigger, reason, temp_path, temp_blocker}]}]}), one board or many. summary() also feeds the Dashboard card and modal.
import {room, esc, showError, errorLabel, clearError, FIX_Q} from "/web/room.js";

export const SECTIONS = [["built", "Built"], ["tobuild", "To Build"], ["deferred", "Deferred"], ["skipped", "Skipped"]];
const TABS = [["tobuild", "To Build"], ["built", "Built"], ["deferred", "Deferred"], ["skipped", "Skipped"]];
const LONG = 110;                                   // a longer summary folds into the item's details
const count = (n) => n.toLocaleString("en-US");

// Find every board.py-shaped board inside whatever /api/state.board is.
function boards(b) {
  if (!b || typeof b !== "object") return [];
  if (Array.isArray(b.items)) return [b];
  if (Array.isArray(b.boards)) return b.boards.filter((x) => x && Array.isArray(x.items));   // the daemon: {dir, error, sections, boards[]}
  if (Array.isArray(b)) return b.filter((x) => x && Array.isArray(x.items));
  return Object.values(b).filter((x) => x && Array.isArray(x.items));
}
export function summary(b, arc = "") {
  let list = boards(b);
  if (arc) list = list.filter((bd) => bd.arc === arc);
  const rows = list.flatMap((bd) => bd.items.map((it) => Object.assign({_owner: bd.instance || bd.seat || ""}, it)));
  return {
    list, rows,
    built: rows.filter((r) => r.section === "built").length,
    open: rows.filter((r) => r.section === "tobuild").length,
    deferred: rows.filter((r) => r.section === "deferred").length,
    skipped: rows.filter((r) => r.section === "skipped").length,
    error: b && typeof b === "object" ? b.error : null,
  };
}

export function mount(body) {
  body.classList.add("board-panel");
  body.innerHTML = `<div class="bp-head" hidden><div class="bp-scope"><span data-scope></span><span data-total></span></div>
    <div class="bp-meter" data-meter aria-hidden="true"></div>
    <div class="bp-tabs" role="tablist" aria-label="Build status">${TABS.map(([key, title]) => `<button type="button" role="tab" id="bp-tab-${key}" aria-controls="bp-list" data-status="${key}">`
      + `<span class="bp-dot bp-${key}" aria-hidden="true"></span><span>${title}</span><span class="bp-n" data-n></span></button>`).join("")}</div></div>
    <div class="scroll bp-scroll"><p class="bp-note" data-caveat hidden></p><p class="bp-note" data-note tabindex="-1" role="status"></p>
    <section id="bp-list" role="tabpanel" tabindex="0" hidden><h3></h3><div data-list></div></section></div>`;
  const q = (s) => body.querySelector(s);
  const head = q(".bp-head"), tablist = q(".bp-tabs"), scroll = q(".bp-scroll"), caveat = q("[data-caveat]"), note = q("[data-note]"),
    panel = q("#bp-list"), list = q("[data-list]"), meter = q("[data-meter]");
  const tabs = Object.fromEntries(TABS.map(([key]) => [key, q(`[data-status="${key}"]`)]));
  let data;                                        // undefined until the daemon has served a board
  let waiting = "Waiting for the room…", unreadable = "", active = "tobuild", shown = "";   // unreadable: the board source's error
  const opened = new Set();                        // item keys whose details the owner has open

  // The item's own key, unique in the room log: `id` is only its suffix, and a claim moves an item to another board.
  const keyOf = (bd, it) => String(it.key ?? JSON.stringify([bd.arc, bd.instance || bd.seat || "", it.id]));

  function item(bd, it) {
    const key = keyOf(bd, it), lede = String(it.lede ?? ""), text = String(it.summary || ""), long = text.length > LONG;
    // P23-269: an outside path this item still owes, and the OC's reason when it is held (room/board.py temp_rules)
    const temp = !!it.temp_path && (active === "tobuild" || active === "deferred");
    const pairs = [];
    if (active === "deferred") pairs.push(["Home", it.home || "Unknown"], ["Trigger", it.trigger || "Unknown"]);
    if (active === "skipped") pairs.push(["Skip Reason", it.reason || "Unknown"]);
    if (temp) pairs.push(["Temporary Path", it.temp_path, true]);
    if (temp && it.temp_blocker) pairs.push(["Hold Reason", it.temp_blocker]);
    return `<li data-item="${esc(key)}"><div class="bp-row"><h4>${esc(lede)}</h4><div class="bp-meta">`
      + (temp ? `<span class="bp-hold">${it.temp_blocker ? "OC held" : "Temporary path open"}</span>` : "")
      + `<span data-owner>Owner · ${esc(it.owner || bd.instance || bd.seat || "—")}</span>`
      + (room.arc ? "" : `<span>${esc(bd.arc || "")}</span>`) + `</div></div>`
      + (text && !long ? `<p class="bp-desc">${esc(text)}</p>` : "")
      + (long || pairs.length ? `<details data-open="${esc(key)}"${opened.has(key) ? " open" : ""}><summary data-fk="${esc(key)}" aria-label="Item details for ${esc(lede)}">Item Details</summary>`
        + `<div class="bp-body">` + (long ? `<p>${esc(text)}</p>` : "")
        + (pairs.length ? `<dl>${pairs.map(([k, v, code]) => `<dt>${k}</dt><dd>${code ? `<code>${esc(v)}</code>` : esc(v)}</dd>`).join("")}</dl>` : "")
        + `</div></details>` : "") + `</li>`;
  }

  function paint() {
    const had = document.activeElement, inPage = head.contains(had) || panel.contains(had);
    const fk = list.contains(had) ? had.dataset.fk : undefined;
    const arc = room.arc || "", snap = summary(data, arc);
    const message = data === undefined ? waiting
      : !boards(data).length ? (unreadable ? "Build Board unavailable. The room's board data could not be read." : "No build boards are available yet.")
      : arc && !snap.list.length ? `No board for ${arc}. Other projects have boards.` : "";
    note.textContent = message; note.hidden = !message;
    // A failing board pass says nothing against the rows already here: they stay, marked as the last the room returned.
    caveat.textContent = [data?.error && `△ ${data.error}`, data?.error && !message && "Counts cover the items the room returned.",
      unreadable && !message && `△ ${unreadable}\nThe counts and rows shown are the last the room returned.`].filter(Boolean).join("\n");
    caveat.hidden = !caveat.textContent;
    head.hidden = panel.hidden = !!message;
    if (!message) {
      const n = {tobuild: snap.open, built: snap.built, deferred: snap.deferred, skipped: snap.skipped};
      const total = TABS.reduce((sum, [key]) => sum + n[key], 0), title = TABS.find(([key]) => key === active)[1];
      q("[data-scope]").textContent = arc || "Every project";
      q("[data-total]").textContent = `${count(total)} ${total === 1 ? "item" : "items"}`;
      for (const [key] of TABS) {
        tabs[key].setAttribute("aria-selected", String(key === active));
        tabs[key].tabIndex = key === active ? 0 : -1;
        tabs[key].querySelector("[data-n]").textContent = count(n[key]);
      }
      meter.hidden = !total;
      meter.innerHTML = TABS.filter(([key]) => n[key]).map(([key, name]) => `<span class="bp-${key}" style="flex-grow:${n[key]}" title="${count(n[key])} ${name}"></span>`).join("");
      panel.setAttribute("aria-labelledby", `bp-tab-${active}`);
      panel.querySelector("h3").textContent = title;
      const rows = snap.list.flatMap((bd) => bd.items.filter((it) => it.section === active).map((it) => item(bd, it)));
      const html = rows.length ? `<ul>${rows.join("")}</ul>` : `<p class="empty">No items in ${title} for this project.</p>`;
      if (html !== shown) list.innerHTML = shown = html;
    }
    // Focus the page is about to lose goes somewhere on the page; focus anywhere else is never moved.
    if (message) { if (inPage) note.focus({preventScroll: true}); }
    else if (had === note) tabs[active].focus({preventScroll: true});
    else if (fk !== undefined && !had.isConnected) ([...list.querySelectorAll("[data-fk]")].find((el) => el.dataset.fk === fk) || tabs[active]).focus({preventScroll: true});
  }

  const select = (key) => { active = key; scroll.scrollTop = 0; paint(); };
  tablist.addEventListener("click", (ev) => { const tab = ev.target.closest("[role=tab]"); if (tab) select(tab.dataset.status); });
  tablist.addEventListener("keydown", (ev) => {
    const at = TABS.findIndex(([key]) => key === ev.target.dataset.status), n = TABS.length;
    const to = {Home: 0, End: n - 1, ArrowLeft: (at + n - 1) % n, ArrowRight: (at + 1) % n}[ev.key];
    if (at < 0 || to === undefined || ev.altKey || ev.ctrlKey || ev.metaKey) return;
    ev.preventDefault(); select(TABS[to][0]); tabs[active].focus();
  });
  list.addEventListener("toggle", (ev) => {
    const d = ev.target;
    if (d.isConnected && d.dataset.open) d.open ? opened.add(d.dataset.open) : opened.delete(d.dataset.open);
  }, true);

  const take = (b) => { data = b ?? null; unreadable = ""; clearError(body); paint(); };
  room.on("state", (s) => take(s.board));
  room.on("board", take);
  room.on("arc", () => paint());
  room.on("reset", () => {
    data = undefined; waiting = "Daemon restarted: waiting for the board."; paint();
    showError(body, new Error("daemon restarted: waiting for the board"), "stale");
  });
  room.on("error", (e) => {
    if (e.source === "board") { unreadable = e.message; paint(); }
    showError(body, e, errorLabel(e, "board unreadable"));
  });
  paint();
  return {title: "Build Board", pop: "/web/board.html" + FIX_Q};
}
