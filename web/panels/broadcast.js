// panels/broadcast.js — §5.3 THE BROADCAST BOX.
// [OWNER, 2026-09-20 21:17 ET, verbatim, relayed by oc in from_oc_to_cc2_22.md:]
//   "Broadcast window is *always* all, but keep the arc picker, and give me a 'priority' and
//    'supersedes' checkbox instead of the type dropdown."
// So: no target selector, target is always the whole arc; the arc picker stays because it is the
// control that keeps his words out of the wrong room; kind comes from the priority checkbox.
import {room, api, esc, showError, errorLabel, clearError, FIX_Q, setOptions, writableArcs, knowsWritable} from "/web/room.js";

// 🔴 THE ECHO IS THE CONTRACT. DO NOT TRUST A 200. A send is confirmed only by exactly one of the daemon's two receipts:
// the room event it recorded, or the relay file it wrote on this arc. -> "room" | "relay" | null.
function receiptOf(r, sent) {
  const native = /^room:\d+$/.test(r?.room || "") && Number.isInteger(r.seq) && Array.isArray(r.to) && r.to.length === 1 && r.to[0] === "room"
    && r.kind === (sent.kind === "priority" ? "order" : "say");
  const n = /^from_jake_to_all_(\d+)\.md$/.exec(r?.filename || "");
  const relay = !!n && Number(n[1]) === r.seq && String(r.path || "").replaceAll("\\", "/").endsWith(`/${sent.arc}/inbox/${r.filename}`);
  return native === relay ? null : native ? "room" : "relay";
}

export function mount(body) {
  body.classList.add("broadcast-panel");
  body.innerHTML = `<div class="bc">
      <div class="bc-card">
        <div class="bc-dest">
          <label class="bc-field">Project <select data-arc></select></label>
          <div><p class="bc-audience" data-audience></p><p class="note" data-arcnote role="status"></p></div>
        </div>
        <div class="bc-options" role="group" aria-label="Sending options">
          <div><label class="bc-check"><input type="checkbox" data-priority> Priority</label>
            <p class="note">Sends as an order and can interrupt a turn.</p></div>
          <div><label class="bc-check"><input type="checkbox" data-supersedes> Supersede previous broadcast</label>
            <p class="note" data-sup-text role="status"></p></div>
        </div>
        <div class="bc-message">
          <label class="bc-field">Message <textarea data-body rows="7" placeholder="Write a message to the project"></textarea></label>
          <p class="note" data-feedback role="status" hidden></p>
        </div>
        <div class="bc-foot">
          <div class="bc-send"><button type="button" data-send aria-keyshortcuts="Control+Enter Meta+Enter">Send</button>
            <span class="note"><kbd>Ctrl</kbd> + <kbd>Enter</kbd></span></div>
          <div class="result" role="status" aria-live="polite"></div>
          <div class="chips" data-chips></div>
        </div>
      </div></div>`;
  const $ = (s) => body.querySelector(s);
  const arcSel = $("[data-arc]"), prioEl = $("[data-priority]"), supEl = $("[data-supersedes]"), supText = $("[data-sup-text]");
  const text = $("[data-body]"), sendBtn = $("[data-send]"), result = $(".result"), chips = $("[data-chips]");
  const audience = $("[data-audience]"), note = $("[data-arcnote]"), feedback = $("[data-feedback]");
  let arcRows = [], sending = false;
  let needsPick = false;                        // the chosen arc dropped out under a draft: the owner picks, the page doesn't
  let picked = null;                            // {arc, target} as ticked: what the supersede box is allowed to retire
  let changed = false, unsupported = false, readError = "";
  let sent = null;                              // {filename, arc} of the relay file whose readers the chips show

  const say = (tone, message) => { result.dataset.tone = tone; result.textContent = message; };
  const offered = (arc) => writableArcs(arcRows).some((r) => r.arc === arc);

  // 🔴 SHOW WHAT SUPERSEDES WILL RETIRE, BEFORE IT RETIRES IT.
  // The owner's standing instructions live in their own broadcasts, and a blind "supersede the last one" can silently kill a
  // live order. The name is the daemon's own answer, `arcs[].supersede_target`, resolved by the SAME function the write
  // uses; the page resolves nothing itself. A tick holds for that arc and that file only.
  function paint() {
    const rows = writableArcs(arcRows), arc = arcSel.value, available = offered(arc);
    audience.textContent = available ? `Everyone on ${arc}` : rows.length ? "Choose a project" : "No writable project";
    note.className = available ? "note" : "note bad";
    note.textContent = !rows.length ? `No project accepts broadcasts: none of the ${arcRows.length} listed has an inbox to write to.`
      : !available ? "The previous destination is unavailable. Choose a project."
      : knowsWritable(arcRows) ? `${rows.length} writable of ${arcRows.length} projects`
      : `${arcRows.length} projects. The daemon does not report which are writable, so a send to a retired one fails.`;
    const row = arcRows.find((r) => r && r.arc === arc);
    const target = (!readError && row && row.supersede_target) || null;
    if (supEl.checked && (!picked || picked.arc !== arc || picked.target !== target)) { supEl.checked = false; picked = null; changed = true; }
    supText.dataset.tone = changed ? "warn" : "";
    supText.textContent = unsupported ? "This room does not accept a supersede."
      : readError ? `The previous broadcast could not be read: ${readError}`
      : !row ? "Choose a project to see its previous broadcast."
      // A daemon that does not send the field is not "nothing to supersede": say which it is.
      : !("supersede_target" in row) ? "The daemon does not report a supersede target."
      : !target ? "No previous broadcast on this project to supersede."
      : changed ? `The previous broadcast changed. Review ${target} and select Supersede again.`
      : supEl.checked ? `Will retire ${target}` : `Previous broadcast ${target}`;
    supEl.disabled = sending || unsupported || !target || !available;
    arcSel.disabled = sending || !rows.length;
    prioEl.disabled = sending;
    text.readOnly = sending;                    // read-only, not disabled: the draft stays readable and keeps the caret
    sendBtn.disabled = sending || !available;
    sendBtn.textContent = sending ? "Sending…" : "Send";
  }
  function fillArcs() {
    // 🔴 Only WRITABLE arcs are offered. Most arcs on this box kept `read\` and lost `inbox\`, so a
    // Send to one 404s after the token passes. The header's picker still shows every arc, because
    // reading a retired arc is legitimate; sending to one never is.
    const rows = writableArcs(arcRows);
    if (arcSel.value && !offered(arcSel.value) && text.value.trim()) needsPick = true;
    const cur = arcSel.value || room.arc || room.defaultArc(arcRows);
    const keep = needsPick ? "" : offered(cur) ? cur : (rows[0] || {}).arc || "";
    const items = rows.map((r) => ({value: r.arc, label: r.arc}));
    if (!keep) items.unshift({value: "", label: rows.length ? "Select a project" : "No project available"});
    setOptions(arcSel, items, keep);
    paint();
  }
  // A deliberate choice of arc, from this picker or the cockpit's: the tick belonged to the old one.
  function choose() { needsPick = false; changed = false; supEl.checked = false; picked = null; paint(); }
  // State arrives at boot and on reconnect only, so after a send the target is stale: re-read it, still the daemon's answer.
  async function readArcs() { const s = await api.get("/api/state"); arcRows = s.arcs || []; readError = ""; paint(); }
  const refetchArcs = () => readArcs().catch((e) => { readError = e.message; paint(); });

  function paintChips(ev) {
    const read = new Set(ev.read_by || []);
    const seats = room.chairsOn(ev.arc).filter((r) => r.declared && r.instance !== "jake").map((r) => r.instance);
    chips.innerHTML = `<span class="chip plain">${esc(sent.filename)}</span>` +
      seats.map((t) => `<span class="chip ${read.has(t) ? "read" : "unread"}">${esc(t)}${read.has(t) ? " ✓" : ""}</span>`).join("");
  }

  function confirmed(kind, r, arc, target) {
    let message = kind === "room" ? `${r.room} (#${r.seq}) recorded for the whole room on ${arc}.` : `${r.filename} (#${r.seq}) written on ${arc}.`;
    const retired = r.supersedes || null;
    if (retired !== target) message += !retired ? ` Superseding ${target} is unconfirmed.`
      : target ? ` It retired ${retired}, not the selected ${target}.` : ` It retired ${retired}, which was not selected.`;
    else if (target) message += ` It supersedes ${target}.`;
    const failed = r.guests?.failed || [];
    if (failed.length) message += ` Guest delivery failed for ${failed.map((g) => `${g.name} (${g.error})`).join(", ")}.`;
    say(retired === target && !failed.length ? "ok" : "warn", message);
    if (kind === "relay") sent = {filename: r.filename, arc};
    chips.innerHTML = `<span class="chip plain">${esc(kind === "room" ? r.room : r.filename)}</span>`;
    text.value = ""; prioEl.checked = false; supEl.checked = false; picked = null; changed = false; needsPick = false;
  }

  async function send() {
    if (sending || sendBtn.disabled) return;     // one send in flight: Ctrl+Enter reaches here without the button
    const bodyText = text.value;
    if (!bodyText.trim()) {
      feedback.textContent = "Enter a message to send."; feedback.hidden = false; text.setAttribute("aria-invalid", "true"); text.focus();
      return;
    }
    // Captured once: the receipt is checked against what was sent, whatever the page shows by then.
    const arc = arcSel.value, target = supEl.checked && picked ? picked.target : null;
    const payload = {arc, target: "all", kind: prioEl.checked ? "priority" : "report", body: bodyText};
    if (target) payload.supersedes = true;
    const retry = `Check the ${arc} log before sending again. Your draft is still here.`;
    let posted = false;
    sending = true; sent = null; chips.innerHTML = ""; say("", "Sending…"); paint();
    try {
      if (target) {                              // the newest broadcast may have moved since the tick
        try { await readArcs(); }
        catch (e) {
          supEl.checked = false; picked = null;
          say("bad", `Nothing was sent: the previous broadcast could not be re-read (${e.message}). Your draft is still here.`); return;
        }
        if (!picked) { say("warn", "Nothing was sent: the previous broadcast changed. Review it and select Supersede again."); return; }
      }
      posted = true;
      const r = await api.post("/api/broadcast", payload);
      const kind = receiptOf(r, payload);
      if (kind) confirmed(kind, r, arc, target); else say("warn", `No matching receipt for ${arc}. ${retry}`);
    } catch (e) {
      // Only the daemon's "refused:" says nothing was written; "refused: partial:" and a typed 500 may follow a write.
      if (/^refused: partial:/.test(e.message)) say("warn", `${e.message}. ${retry}`);
      else if (!/^refused: /.test(e.message)) say("warn", `Unconfirmed: the daemon neither accepted nor refused it (${e.message}). ${retry}`);
      // "nothing to supersede" is a real answer about this arc, not an unsupported field. Anything else about supersedes
      // means the daemon will not take the field at all, so retire the control rather than let it look like it works.
      else if (target && /supersede/i.test(e.message) && !/nothing to supersede/i.test(e.message)) {
        unsupported = true; supEl.checked = false; picked = null;
        say("bad", `Not sent: the daemon rejected 'supersedes' (${e.message}). Send again without it.`);
      } else say("bad", `Not sent: ${e.message}`);
    } finally {
      sending = false; fillArcs();
      if (posted) refetchArcs();                 // a written file is now the newest, so the name must move to it
      if (body.contains(document.activeElement) || document.activeElement === document.body) text.focus({preventScroll: true});
    }
  }
  sendBtn.addEventListener("click", send);
  text.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !(e.ctrlKey || e.metaKey) || e.isComposing) return;
    e.preventDefault();
    if (!e.repeat) send();
  });
  text.addEventListener("input", () => { feedback.hidden = true; text.removeAttribute("aria-invalid"); });
  supEl.addEventListener("change", () => {
    const row = arcRows.find((r) => r && r.arc === arcSel.value);
    picked = supEl.checked ? {arc: arcSel.value, target: row?.supersede_target || null} : null;
    changed = false; paint();
  });
  arcSel.addEventListener("change", choose);
  arcSel.addEventListener("blur", () => setTimeout(paint));   // setOptions applies a deferred rebuild on blur

  room.on("state", (s) => { clearError(body); arcRows = s.arcs || []; readError = ""; fillArcs(); });
  room.on("arc", (a) => { if (!sending && a && [...arcSel.options].some((o) => o.value === a)) { arcSel.value = a; choose(); } });
  // A new broadcast from the owner on this arc is the only thing that moves the target.
  room.on("append", (ev) => { if (ev.from === "jake" && ev.arc === arcSel.value && [].concat(ev.to || []).includes("all")) refetchArcs(); });
  // Our own file comes back over the stream carrying read_by; that is the read receipt. Arc and filename both: another
  // arc numbers its files the same way, and a relay file's number is not a stream seq.
  room.on("append", (ev) => { if (sent && ev.arc === sent.arc && String(ev.id || "").endsWith("/" + sent.filename)) paintChips(ev); });
  room.on("error", (e) => showError(body, e, errorLabel(e)));
  paint();
  return {title: "Broadcast", pop: "/web/broadcast.html" + FIX_Q};
}
