// panels/walk.js — THE WALK STRIP: the phase in progress and its observations, one line in the header.
// It is the "current phase" surface at its smallest (oc, from_oc_to_cc2_74.md / _77.md).
//
// Read from GET /api/phases, which projects the DB ledger. The phase in progress is
// DERIVED exactly as its _README says: the lowest id with no `passed` entry. Nothing here stores a
// status. The list is `observations[]`; the prose `walk` field is gone and is never parsed.
//
// Individual observations are derived from the ledger's append-only `observed` entries. A phase passes when the ledger says so
// (`passed`: every row checked or deferred and not held), and a pass never repaints its items: a deferred item stays deferred.
import {api, esc, registerDismissible} from "/web/room.js";
import {fmtDateTime, zoneLabel} from "../time.js";

export function inProgress(ledger) {
  const passed = passedOf(ledger);
  const phases = [...(ledger.phases || [])].sort((a, b) => a.id - b.id);
  return phases.find((p) => !passed.has(p.id)) || null;
}

const passedCache = new WeakMap();
function passedOf(ledger) {
  if (!passedCache.has(ledger)) passedCache.set(ledger, new Set((ledger.passed || []).map((p) => p.phase)));
  return passedCache.get(ledger);
}

// The live ledger still carries legacy observation strings. The richer shape is deliberately
// additive so canon can name each build item without forcing the cockpit through a flag day.
export function buildItemsOf(phase) {
  const raw = phase?.observations || [];
  return raw.map((item) => {
    const legacy = typeof item === "string";
    const source = legacy ? {acceptance: item} : (item || {});
    return {
      phase: phase.id,
      name: source.name || "Unnamed",
      description: source.description || "",
      acceptance: source.acceptance || "",
      legacy,
    };
  });
}

export function phaseProgress(ledger, phase) {
  const items = buildItemsOf(phase);
  const seen = new Map((ledger.observed || []).filter((entry) => entry.phase === phase.id && typeof entry.observation === "string")
    .map((entry) => [entry.observation, entry]));
  const entries = items.map((item) => seen.get(item.acceptance));
  const done = entries.filter((entry) => entry && !entry.deferred).length;
  const deferred = entries.filter((entry) => entry?.deferred).length;
  return {items, entries, done, deferred, passed: passedOf(ledger).has(phase.id)};
}

const phaseDescription = (phase) => phase.description
  || `${buildItemsOf(phase).length} build items, each closed by its acceptance test.`;

const atLabel = (at) => `${fmtDateTime(at)} ${zoneLabel}`;

// An item's observed or deferred entry: when, who, and its evidence text, where each literal room:<digits> is a chip that
// opens that event inline (phase 14, oc room:123097). Every other token, relay files included, stays text.
function evidenceHtml(entry) {
  const cited = String(entry.evidence || "").split(/\b(room:\d+)\b/).map((part, i) => i % 2
    ? `<button class="chip plain phase-cite" type="button" data-event-id="${esc(part)}">${esc(part)}</button>` : esc(part)).join("");
  return `<div class="phase-evidence"><span>${entry.deferred ? "Deferred" : "Evidence"} · ${esc(entry.at ? atLabel(entry.at) : "no time")} · ${esc(entry.by || "no one named")}</span>
    <p>${cited || "No evidence text in the phase ledger."}</p><div class="phase-event" hidden></div></div>`;
}

// A phase's `gated` board rows: placed here but built only when their board trigger fires, so they are listed apart and
// never counted in its progress (oc g144 room:128795, cxs2 room:128786). A phase with none renders nothing.
function gatedHtml(phase) {
  const rows = Array.isArray(phase.gated) ? phase.gated : [];
  if (!rows.length) return "";
  return `<section class="phase-gated"><h3>Gated · ${rows.length}</h3>
    <p>Board rows built only when their trigger fires. They are not build items and don't count toward this phase.</p>
    ${rows.map((row) => `<article class="phase-gated-row"><header><code>${esc(row.key)}</code> ${esc(row.name)}</header>
      <p><span>Trigger</span> ${esc(row.trigger)}</p></article>`).join("")}</section>`;
}

// One event's detail, from /api/stream?id=: who to whom, when, its kind, and the whole body (the block scrolls, never clips).
function eventHtml(ev) {
  return `<header>${esc(ev.id)} · ${esc(ev.kind)} · ${esc(atLabel(ev.ts))}</header><p>${esc(ev.from)} → ${esc((ev.to || []).join(", "))}</p>
    <pre>${esc(ev.body || ev.subject || "(no body)")}</pre>`;
}

// The Project card draws at most SERPENTINE_MAX phase nodes; its passed-of-total label still shows the true total.
const SERPENTINE_RUN = 5, SERPENTINE_MAX = 50;

// The worm's column pitch (--col) from the DISPLAYED runs and the card's width, so the widest worm (50 phases, 10 runs) still fits:
// the largest pitch up to 38 that leaves room for every run, never under 14. One run needs no pitch.
function fitWorm(card, total) {
  const runs = Math.ceil(Math.min(total, SERPENTINE_MAX) / SERPENTINE_RUN);
  if (runs < 2) { card.style.removeProperty("--col"); return; }
  const node = parseFloat(getComputedStyle(card).getPropertyValue("--node")) || 11;
  card.style.setProperty("--col", `${Math.max(14, Math.min(38, Math.floor((card.clientWidth - 20 - node) / (runs - 1))))}px`);
}

// Milestones (P53-1, owner room:1457413): contiguous runs of phases, each owning the phases from its `from_phase` up to the next one's. A ledger with none
// stored has the implicit open M1, the same constant the room writes out at the first milestone op. The board opens on the newest OPEN milestone; with
// none open it shows the newest, labelled closed, and never reopens or relabels it. A closed milestone stays selectable.
const IMPLICIT_M1 = {id: 1, name: "Milestone 1", from_phase: 0, closed: false};
export const milestonesOf = (ledger) => ledger?.milestones?.length ? ledger.milestones : [IMPLICIT_M1];
export const currentMilestone = (list) => [...list].reverse().find((m) => !m.closed) || list[list.length - 1];
export function phasesIn(ledger, milestone) {
  const next = milestonesOf(ledger).find((m) => m.from_phase > milestone.from_phase);
  return [...(ledger.phases || [])].sort((a, b) => a.id - b.id).filter((p) => p.id >= milestone.from_phase && (!next || p.id < next.from_phase));
}

export function mount(el, room, projectEl) {
  el.title = "Acceptance checks come from the DB phase ledger. A phase passes when every row is checked or deferred and it is not held; OC rules rows and holds through the phase tool on the owner's word.";
  let ledger = null, scoped = null, phase = null, modal = null, projectScroll = 0;
  // The strip shows `shown`: the phase picked in its dropdown, else the one in progress (`phase`). A pick lives in this page only; it
  // survives repaints, and clears when the arc changes or the picked phase leaves the ledger (orch#167, owner room:658545).
  // `scoped` is the ledger cut to the chosen milestone's phases: the Project count, list and modal and the Phase picker all read it.
  let shown = null, picked = null, pickedArc = null, painted = "", pickOptions = "", paintedProject = "", msOptions = "", msPicked = null;
  const picker = document.createElement("select");
  picker.className = "phase-pick"; picker.setAttribute("aria-label", "Show phase");
  picker.addEventListener("change", () => { picked = Number(picker.value); shown = (scoped?.phases || []).find((p) => p.id === picked) || phase; show(); });
  const msPicker = document.createElement("select");
  msPicker.className = "milestone-pick"; msPicker.setAttribute("aria-label", "Show milestone");
  msPicker.addEventListener("change", () => { msPicked = Number(msPicker.value); picked = null; paint(); });
  const gauge = (items, state, doneCount, unit, opts = {}) => {
    const total = items.length;
    const states = items.map((item, i) => state(i, item));
    const latestDone = states.lastIndexOf("done");
    const linkState = (a, b) => ["done", "active"].includes(a) && ["done", "active"].includes(b)
      ? a === "done" && b === "done" ? "done" : "active" : "unlit";
    const milestones = (indices) => indices.map((i, position) => {
      const item = items[i];
      const next = indices[position + 1];
      const title = opts.title ? opts.title(item, i) : item.name || item;
      const diamond = (opts.doneDiamonds && states[i] === "done") || (!opts.doneDiamonds && i === latestDone);
      return `<i class="progress-node ${states[i]}${diamond ? " latest-done" : ""}" title="${esc(title)}"></i>${opts.connectors !== false && next !== undefined ? `<i class="progress-link ${linkState(states[i], states[next])}"></i>` : ""}`;
    }).join("");
    // serpentine: vertical runs of SERPENTINE_RUN, each reversing direction, a U-turn joining a run's end to the next run's start
    const runs = opts.serpentine ? Array.from({length: Math.ceil(total / SERPENTINE_RUN)}, (_, r) =>
      Array.from({length: Math.min(SERPENTINE_RUN, total - r * SERPENTINE_RUN)}, (_, i) => r * SERPENTINE_RUN + i)) : null;
    const turn = (r) => runs[r + 1] ? `<i class="progress-turn ${r % 2 ? "top" : "bottom"} ${linkState(states[runs[r][runs[r].length - 1]], states[runs[r + 1][0]])}"></i>` : "";
    const track = runs
      ? `<span class="progress-track serpentine${runs.length === 2 ? " lone-turn" : ""}">${runs.map((run, r) => `<span class="progress-run${r % 2 ? " up" : ""}">${milestones(run)}${turn(r)}</span>`).join("")}</span>`
      : `<span class="progress-track">${milestones(items.map((_, i) => i))}</span>`;
    const deferred = opts.deferred ? ` · ${opts.deferred} deferred` : "";
    const footer = opts.footer === false ? "" : `<b>${doneCount} of ${opts.total ?? total} ${unit}${deferred}</b>`;
    return `<span class="progress-gauge">${track}${footer}</span>`;
  };

  // Set the strip's markup only when it changed, so a repaint from a state event never closes the dropdown a hand is on; the picker
  // itself is one element, re-attached after a rewrite.
  function paintStrip(html) {
    if (html !== painted) { painted = html; el.innerHTML = html; }
    const phases = [...(scoped?.phases || [])].sort((a, b) => a.id - b.id);
    const options = phases.map((p) => `<option value="${esc(p.id)}">${esc(p.id)}${p.id === phase?.id ? " (current)" : ""}</option>`).join("");
    if (options !== pickOptions) { pickOptions = options; picker.innerHTML = options; }
    if (shown) picker.value = String(shown.id);
    picker.hidden = !phases.length;
    if (picker.parentNode !== el) el.appendChild(picker);
  }

  function paintPhase() {
    if (!shown) return;
    const {items, entries, done, deferred} = phaseProgress(ledger, shown);
    // Every item with no `observed` entry is pending, as the phase modal already labels it (owner room:77526).
    const state = (i) => entries[i] && !entries[i].deferred ? "done" : entries[i]?.deferred ? "deferred" : "active";
    const evidence = (i) => entries[i]?.evidence ? `${items[i].acceptance} — ${entries[i].evidence}` : items[i].acceptance;
    paintStrip(`<span class="telemetry-kicker">Phase <b class="phase-num">${esc(shown.id)}</b></span>
      ${gauge(items, state, done, "Build Items", {deferred, connectors: false, doneDiamonds: true, title: (_, i) => evidence(i)})}`);
  }

  // The strip for `shown`, or its named failures; the one place load() and the dropdown both end.
  function show() {
    if (!shown) { paintStrip(`<span class="telemetry-kicker">Phase</span><strong>Every phase has passed</strong>`); return; }
    const items = phaseProgress(ledger, shown).items, obs = items.map((item) => item.acceptance);
    if (!items.length || !obs.every((o) => typeof o === "string" && o.trim())) {
      paintStrip(`<span class="telemetry-kicker">Phase ${esc(shown.id)}</span><span class="bad">has no build-item acceptance tests in the phase ledger</span>`);
      return;
    }
    paintPhase();
  }

  function ensureModal() {
    if (modal) return;
    modal = document.createElement("div");
    modal.className = "progress-modal"; modal.hidden = true;
    modal.innerHTML = `<section class="progress-modal-card" role="dialog" aria-modal="true" aria-labelledby="progressModalTitle">
      <header><span><button class="progress-modal-back" type="button" aria-label="Back to project phases" hidden>‹ Project</button><em data-progress-kicker></em><strong id="progressModalTitle"></strong></span><button class="progress-modal-close" type="button" aria-label="Close progress detail">×</button></header>
      <div class="progress-modal-body"></div></section>`;
    document.body.appendChild(modal);
    registerDismissible(modal, closeModal);
    modal.querySelector(".progress-modal-close").addEventListener("click", closeModal);
    // Back rebuilds the Project list from the live ledger and returns to where the owner had scrolled it.
    modal.querySelector(".progress-modal-back").addEventListener("click", () => {
      openProject();
      modal.querySelector(".progress-modal-body").scrollTop = projectScroll;
    });
    modal.addEventListener("click", (event) => {
      if (event.target === modal) closeModal();
      const cite = event.target.closest("[data-event-id]");
      if (cite) showEvent(cite);
      const pick = event.target.closest("[data-phase-detail]");
      if (pick) {
        projectScroll = modal.querySelector(".progress-modal-body").scrollTop;
        openPhase(Number(pick.dataset.phaseDetail));
        modal.querySelector(".progress-modal-back").hidden = false;
      }
    });
  }

  // A chip opens its event under the evidence, and a second click on the same chip closes it. Only the answer for the
  // chip last clicked renders, so a slow first fetch can't overwrite a later one.
  async function showEvent(chip) {
    const box = chip.closest(".phase-evidence").querySelector(".phase-event"), id = chip.dataset.eventId;
    if (!box.hidden && box.dataset.eventId === id) { box.hidden = true; return; }
    box.dataset.eventId = id; box.hidden = false; box.innerHTML = `<p>Loading ${esc(id)}…</p>`;
    let html;
    try { html = eventHtml((await api.get(`/api/stream?id=${encodeURIComponent(id)}`)).event); }
    catch (e) { html = `<p class="bad">${esc(id)}: ${esc(e.message)}</p>`; }
    if (box.dataset.eventId === id) box.innerHTML = html;
  }

  function closeModal() {
    if (!modal || modal.hidden) return;
    modal.hidden = true;
  }

  function showModal(kicker, title, html) {
    ensureModal();
    modal.querySelector("[data-progress-kicker]").textContent = kicker;
    modal.querySelector("#progressModalTitle").textContent = title;
    modal.querySelector(".progress-modal-back").hidden = true;
    const body = modal.querySelector(".progress-modal-body");
    body.innerHTML = html;
    body.scrollTop = 0;
    modal.hidden = false;
    requestAnimationFrame(() => modal.querySelector(".progress-modal-close")?.focus());
  }

  function openProject() {
    if (!scoped) return;
    const phases = [...(scoped.phases || [])].sort((a, b) => a.id - b.id);
    const active = inProgress(scoped);
    const rows = phases.map((item) => {
      const {progress, status} = projectStatus(item, active);
      const total = progress.items.length, done = progress.done, deferred = progress.deferred ? ` · ${progress.deferred} deferred` : "";
      const label = status === "done" ? "Complete" : status === "active" ? "In progress" : "Not started";
      return `<button class="project-phase-row ${status}" type="button" data-phase-detail="${esc(item.id)}">
        <span class="progress-row-state"><i></i>${esc(label)}</span>
        <h3><strong>Phase ${esc(item.id)} - ${esc(item.name)} -</strong> <span>${esc(phaseDescription(item))}</span></h3>
        <span class="progress-row-count">${done} of ${total} build items${deferred}</span>
      </button>`;
    }).join("");
    showModal("Project", "Project Phases", `<div class="project-phase-list">${rows}</div>`);
  }

  function projectStatus(item, active) {
    const progress = phaseProgress(ledger, item);
    const status = progress.passed ? "done" : active?.id === item.id || progress.entries.some(Boolean) ? "active" : "queued";
    return {progress, status};
  }

  // -> null before the ledger has loaded, false for a phase it does not hold, true once the modal is open.
  function openPhase(id = shown?.id) {
    if (!ledger) return null;
    const target = (ledger.phases || []).find((item) => item.id === id);
    if (!target) return false;
    const progress = phaseProgress(ledger, target);
    const rows = progress.items.map((item, index) => {
      const entry = progress.entries[index], status = entry && !entry.deferred ? "done" : entry?.deferred ? "deferred" : "open";
      const word = status === "done" ? "Completed" : status === "deferred" ? "Deferred" : "Pending";
      const label = entry?.at && status !== "open" ? `${word} · ${atLabel(entry.at)}` : word;
      return `<article class="phase-build-item ${status}">
        <header><span>Phase ${esc(item.phase)} · Build Item ${index + 1}</span><em>${esc(label)}</em></header>
        <h3>${esc(item.name)}${item.legacy ? '<small>Ledger name pending</small>' : ""}</h3>
        <p class="build-item-description">${esc(item.description || "Description pending in the phase ledger.")}</p>
        <div class="acceptance-test"><span>Acceptance Test</span><p>${esc(item.acceptance || "Acceptance test pending in the phase ledger.")}</p></div>
        ${entry ? evidenceHtml(entry) : ""}
      </article>`;
    }).join("");
    showModal(`Phase ${target.id}`, target.name, `<p class="phase-modal-description">${esc(phaseDescription(target))}</p><div class="phase-build-list">${rows}</div>${gatedHtml(target)}`);
    return true;
  }

  const makeInteractive = (node, label, open) => {
    if (!node) return;
    node.setAttribute("role", "button"); node.tabIndex = 0; node.setAttribute("aria-label", label);
    node.addEventListener("click", (event) => { if (!event.target.closest?.("select")) open(); });      // the phase dropdown is not the card's opener
    node.addEventListener("keydown", (event) => { if (event.target === node && ["Enter", " "].includes(event.key)) { event.preventDefault(); open(); } });
  };
  makeInteractive(projectEl, "Open project phases", openProject);
  makeInteractive(el, "Open current phase build items", () => openPhase());

  // P54-50: the 1.9 MB ledger read is not repeated on every state refetch (an SSE nudge or the 60 s timer): a "state" load waits for the floor
  // since the last good read and for none in flight, unless the arc changed (test_phase_picker pins that). A real change still arrives on
  // "phases" below, unthrottled; a "phases" event missed in an SSE gap is repaired at the next state event after the floor.
  const STATE_FLOOR_MS = 30000;
  let lastLoad = 0, loading = 0;
  async function load() {
    loading++;
    try { ledger = await api.get("/api/phases"); lastLoad = Date.now(); }
    catch (e) { painted = ""; el.innerHTML = `<span class="bad">phases unreadable: ${esc(e.message)}</span>`; return; }
    finally { loading--; }
    paint();
  }

  // Everything after the fetch, so the milestone dropdown repaints from the ledger it already holds.
  function paint() {
    if (room.arc !== pickedArc) { picked = null; msPicked = null; pickedArc = room.arc; }
    const milestones = milestonesOf(ledger), current = currentMilestone(milestones);
    const chosen = milestones.find((m) => m.id === msPicked) || current;
    if (chosen === current) msPicked = null;      // a vanished pick falls back, and a pick of the default is no pick
    const phases = phasesIn(ledger, chosen);
    scoped = {...ledger, phases};
    const passed = passedOf(scoped);
    phase = inProgress(scoped);
    const passedCount = phases.filter((p) => passed.has(p.id)).length;
    if (projectEl) {
      const html = `<span class="telemetry-heading"><span class="telemetry-kicker">Project</span><strong>${passedCount} of ${phases.length} ${phases.length === 1 ? "phase" : "phases"}</strong></span><span class="project-line" style="--done:${phases.length ? Math.round(passedCount / phases.length * 100) : 0}%"><u></u></span>${gauge(phases.slice(0, SERPENTINE_MAX), (i, p) => projectStatus(p, phase).status, passedCount, "Phases", {serpentine: true, footer: false})}`;
      // Rewritten only when it changed, so a state event never closes the milestone dropdown a hand is on; the select is one element, re-attached.
      if (html !== paintedProject) { paintedProject = html; projectEl.innerHTML = html; }
      const options = milestones.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}${m.closed ? " (closed)" : m === current ? " (current)" : ""}</option>`).join("");
      if (options !== msOptions) { msOptions = options; msPicker.innerHTML = options; }
      msPicker.value = String(chosen.id);
      msPicker.hidden = milestones.length < 2;
      if (msPicker.parentNode !== projectEl) projectEl.appendChild(msPicker);
      fitWorm(projectEl, phases.length);
    }
    shown = picked == null ? null : phases.find((p) => p.id === picked) || null;
    if (!shown) { picked = null; shown = phase; }
    show();
  }
  load();
  room.on("state", () => { if (!loading && (room.arc !== pickedArc || Date.now() - lastLoad >= STATE_FLOOR_MS)) load(); });   // an arc change still repaints at once (the pick clears in paint())
  room.on("phases", load);         // a DB revision or export status changed: repaint without a reload
  return {openPhase};
}
