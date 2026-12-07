// panels/broadcast.js — §5.3 THE BROADCAST BOX.
// [OWNER, 2026-09-20 21:17 ET, verbatim, relayed by oc in from_oc_to_cc2_22.md:]
//   "Broadcast window is *always* all, but keep the arc picker, and give me a 'priority' and
//    'supersedes' checkbox instead of the type dropdown."
// So: no target selector, target is always the whole arc; the arc picker stays because it is the
// control that keeps his words out of the wrong room; kind comes from the priority checkbox.
import {room, api, esc, showError, errorLabel, clearError, FIX_Q, setOptions, writableArcs, knowsWritable} from "/web/room.js";

export function mount(body) {
  body.innerHTML = `<div class="bc" style="padding:10px 12px">
      <div class="row" style="margin:0 0 6px">
        <label>arc <select data-arc></select></label>
        <span class="note" style="padding:0">→ the whole arc</span>
        <label title="sends kind: priority — wakes every seat mid-turn"><input type="checkbox" data-priority> priority</label>
        <label data-sup-label><input type="checkbox" data-supersedes> <span data-sup-text>supersedes</span></label>
      </div>
      <textarea data-body placeholder="Your words go to every seat on this arc, verbatim. Ctrl+Enter sends."></textarea>
      <div class="row"><button data-send>Send</button><span class="note result" style="padding:0"></span></div>
      <div class="note" data-arcnote style="padding:2px 0"></div>
      <div class="chips" data-chips></div></div>`;
  const arcSel = body.querySelector("[data-arc]"), prioEl = body.querySelector("[data-priority]");
  const supEl = body.querySelector("[data-supersedes]"), supLabel = body.querySelector("[data-sup-label]"), supText = body.querySelector("[data-sup-text]");
  const text = body.querySelector("[data-body]"), sendBtn = body.querySelector("[data-send]");
  const result = body.querySelector(".result"), chips = body.querySelector("[data-chips]"), note = body.querySelector("[data-arcnote]");
  let sending = false;
  let sent = null;   // {filename, arc, seq}

  function fillArcs(arcs) {
    // 🔴 Only WRITABLE arcs are offered. Most arcs on this box kept `read\` and lost `inbox\`, so a
    // Send to one 404s after the token passes. The header's picker still shows every arc, because
    // reading a retired arc is legitimate; sending to one never is.
    const rows = writableArcs(arcs);
    const cur = arcSel.value || room.arc || room.defaultArc(arcs);
    const keep = rows.some((r) => r.arc === cur) ? cur : (rows[0] || {}).arc || "";
    setOptions(arcSel, rows.map((r) => ({value: r.arc, label: r.arc})), keep);
    const all = (arcs || []).length;
    if (!rows.length) {
      sendBtn.disabled = true;
      note.className = "note bad"; note.textContent = `no writable arc: none of the ${all} arcs the daemon lists has an inbox to write to`;
    } else {
      sendBtn.disabled = sending;
      note.className = "note";
      note.textContent = knowsWritable(arcs) ? `${rows.length} writable of ${all} arcs`
        : `${all} arcs — the daemon does not report which are writable yet, so a Send to a retired arc will fail loud`;
    }
  }
  // 🔴 SHOW WHAT SUPERSEDES WILL RETIRE, BEFORE IT RETIRES IT.
  // The owner's standing instructions live in their own broadcasts. A blind "supersede the last one"
  // can silently kill a live order with nothing in the file to show it happened. So the label
  // names the file. It is the daemon's own answer, `arcs[].supersede_target`, resolved by the
  // SAME function the write uses (newest from_jake_to_all_ only, never a Desk answer), so the
  // preview and the write cannot disagree. The page resolves nothing itself.
  let supTarget = null, supUnsupported = false;
  function paintSup(target, err) {
    supTarget = target;
    if (supUnsupported) return;   // the daemon refused the field; never resurrect the control
    supEl.disabled = !target;
    if (!target) supEl.checked = false;
    supText.textContent = target ? `supersedes ${target}` : "supersedes";
    supLabel.title = target ? `retires ${target} on ${arcSel.value}` : (err || "nothing to supersede on this arc");
    supLabel.style.opacity = target ? "" : ".55";
  }
  let arcRows = [];
  function paintSupFromArcs() {
    const row = arcRows.find((r) => r && r.arc === arcSel.value);
    if (!row) return paintSup(null);
    // A daemon that does not send the field is not "nothing to supersede": say which it is.
    if (!("supersede_target" in row)) return paintSup(null, "the daemon does not report supersede_target yet");
    paintSup(row.supersede_target || null);
  }
  // State arrives at boot and on reconnect only, so after the owner's own broadcast lands the field is
  // stale. Re-read it then: one state fetch on a rare event, and still the daemon's answer.
  async function refetchArcs() {
    try { const s = await api.get("/api/state"); arcRows = s.arcs || []; paintSupFromArcs(); }
    catch (e) { paintSup(null, `cannot read the arc list: ${e.message}`); }
  }
  function paintChips(ev) {
    const read = new Set(ev.read_by || []);
    const targets = room.chairsOn(ev.arc).filter((r) => r.declared && r.instance !== "jake").map((r) => r.instance);
    chips.innerHTML = `<span class="chip plain">${esc(sent.filename)}</span>` +
      targets.map((t) => `<span class="chip ${read.has(t) ? "read" : "unread"}">${esc(t)}${read.has(t) ? " ✓" : ""}</span>`).join("");
  }
  async function send() {
    if (sending || sendBtn.disabled) return;     // one send in flight: Ctrl+Enter reaches here without the button, so a second press (or key repeat) must not post again
    const bodyText = text.value; if (!bodyText.trim()) return;
    sending = true; sendBtn.disabled = true; result.className = "note result"; result.textContent = "sending…"; chips.innerHTML = "";
    const payload = {arc: arcSel.value, target: "all", kind: prioEl.checked ? "priority" : "report", body: bodyText};
    if (supEl.checked && !supEl.disabled) payload.supersedes = true;
    try {
      const r = await api.post("/api/broadcast", payload);
      if (r.room) {
        // The bridge is off: the owner's words are a room event, not a relay file. Say which one, and to whom.
        result.className = "note result ok";
        result.textContent = `recorded ${r.room} (#${r.seq}) to ${[].concat(r.to).join(", ")} in the room log; the relay bridge is off.`;
        chips.innerHTML = `<span class="chip plain">${esc(r.room)}</span>`;
        text.value = ""; prioEl.checked = false; supEl.checked = false;
        return;
      }
      sent = {filename: r.filename, path: r.path, seq: r.seq, arc: arcSel.value};
      // 🔴 THE ECHO IS THE CONTRACT. DO NOT TRUST A 200.
      // A daemon that ignores an unknown key writes the file with no `relay-supersedes:` header
      // and still answers 200. Nothing refuses, so the failure path never fires and the owner sees a
      // green "wrote …" for a message that superseded nothing and told no seat anything.
      // So: asked to supersede and given no filename back = FAILED, painted red, in his words.
      const dropped = payload.supersedes && !r.supersedes;
      const retired = r.supersedes ? ` It supersedes ${r.supersedes}.` : "";
      result.className = "note result " + (dropped ? "bad" : "ok");
      result.textContent = dropped
        ? `wrote ${r.filename} on ${arcSel.value}, but it was NOT marked as superseding ${supTarget || "anything"} — the daemon did not write the header and told no seat. The message went out; the supersede did not.`
        : `wrote ${r.filename}${r.seq != null ? ` (#${r.seq})` : ""} on ${arcSel.value}.${retired} The doorbell knocks.`;
      chips.innerHTML = `<span class="chip plain">${esc(r.filename)}</span>`
        + (r.supersedes ? `<span class="chip unread">supersedes ${esc(r.supersedes)}</span>` : "")
        + (dropped ? `<span class="chip unread">supersede DROPPED</span>` : "");
      text.value = ""; prioEl.checked = false; supEl.checked = false;
      refetchArcs();   // his new file is now the newest, so the label must move to it
    } catch (e) {
      // `supersedes` is a field the frozen contract does not carry. If the daemon refuses it,
      // disable the control and say so rather than dropping the flag and looking like it worked.
      // "nothing to supersede" is a real answer about this arc, not an unsupported field: surface
      // it and leave the control alone. Anything else about supersedes means the daemon will not
      // take the field at all, so retire the control rather than let it look like it works.
      if (supEl.checked && /supersede/i.test(e.message) && !/nothing to supersede/i.test(e.message)) {
        supUnsupported = true;
        supEl.checked = false; supEl.disabled = true;
        supText.textContent = "supersedes (not wired)";
        supLabel.title = "the daemon does not accept a supersedes field yet";
        supLabel.style.opacity = ".5";
        result.className = "note result bad";
        result.textContent = `NOT SENT: the daemon rejected 'supersedes' — ${e.message}. Checkbox disabled; send again without it.`;
      } else {
        result.className = "note result bad"; result.textContent = `NOT SENT: ${e.message}`;
      }
    } finally { sending = false; fillArcs(room.state?.arcs || arcRows); }
  }
  sendBtn.addEventListener("click", send);
  text.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send(); });

  arcSel.addEventListener("change", paintSupFromArcs);
  room.on("state", (s) => { clearError(body); arcRows = s.arcs || []; fillArcs(s.arcs); paintSupFromArcs(); });
  room.on("arc", (a) => { if (a && [...arcSel.options].some((o) => o.value === a)) { arcSel.value = a; paintSupFromArcs(); } });
  // A new broadcast from the owner on this arc is the only thing that moves the target.
  room.on("append", (ev) => { if (ev.from === "jake" && ev.arc === arcSel.value && [].concat(ev.to || []).includes("all")) refetchArcs(); });
  // Our own file comes back over the stream carrying read_by; that is the read receipt.
  room.on("append", (ev) => { if (sent && (ev.seq === sent.seq || (ev.id || "").endsWith("/" + sent.filename))) paintChips(ev); });
  room.on("error", (e) => showError(body, e, errorLabel(e)));
  return {title: "Broadcast", pop: "/web/broadcast.html" + FIX_Q};
}
