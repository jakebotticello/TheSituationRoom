// panels/stew-masthead.js — the Steward window's masthead (P38-2, owner room:802321): the pane right of the centre, a tab bar (Control, Signals,
// Lists, Commands) over one body. This module is the pure markup and the tab rule; index.html owns the element, the painting and the handlers.
// Control is the Decision Desk, Standing Orders and Current Goals (P38-14: the Desk on top), each a third of the body's height. The other three tabs are mounted by
// panels/lists.js (mountHost), so they are the normal console's own Signals, Lists and Commands over the Steward's arc.
// No import: node tests load this module as it is (the page's room.js needs a browser).
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

export const TABS = [["control", "Control"], ["signals", "Signals"], ["lists", "Lists"], ["commands", "Commands"]];
export const DEFAULT_TAB = "control";
export const KEY = "stew.mastTab";

// A stored value that isn't a tab name reads as the default, never as a blank masthead.
export const tabOf = (value) => TABS.some(([name]) => name === value) ? value : DEFAULT_TAB;

export function shellHtml(active) {
  const tabs = TABS.map(([name, label]) => `<button type="button" role="tab" class="mast-tab" data-mast-tab="${name}" aria-selected="${name === active}">${esc(label)}</button>`).join("");
  return `<div class="mast-tabs" role="tablist" aria-label="Steward console">${tabs}</div><div class="mast-body" data-mast-body></div>`;
}

// The Decision Desk card: the open-ask count, the permission calls waiting, and the first open item's own text. `label` and `title` are the
// page's dueLabel and dueTitle for the same items, so this card counts exactly what the Desk nav item counts.
export function deskHtml({label, title, count, text}) {
  return `<section class="summary-card decision-summary" role="button" tabindex="0" data-go="desk"><span class="summary-kicker">Decision Desk</span>`
    + `<strong title="${esc(title)}">${esc(label)}</strong><span>open item${count === 1 ? "" : "s"}</span><p>${esc(text || "Nothing is waiting on you.")}</p><em>Open Desk →</em></section>`;
}

// `orders` and `goals` are directives.card(...) markup; `desk` is deskHtml(...).
export const controlHtml = (orders, goals, desk) => `<div class="mast-control">${desk}${orders}${goals}</div>`;
