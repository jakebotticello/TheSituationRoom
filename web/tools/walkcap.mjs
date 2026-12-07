// walkcap.mjs — capture the PAGE's evidence for one walk observation, as a receipt fragment.
// usage: node web/tools/walkcap.mjs <1-6> [url] [port]      (headless Chrome on :9333; see shot.mjs)
//
// Writes _scratch\walk\obs<N>_<utc>.json and prints one line. The fragment goes into the walk receipt
// (p7 §14.8), so the page half of a row is captured rather than retyped.
//
// 🔴 WHAT THIS EVIDENCE MAY CLAIM: presentation, and nothing else. §14.8 puts a screen reading in the
// HUMAN-OBSERVED class, which "may prove only PRESENTATION. Never delivery, denial, absence or
// continuity." Every file this writes says so in its own `claims` field, because a fragment that
// travels without that line is how a render becomes a delivery claim.
//
// 🔴 READ ONLY, BY CONSTRUCTION: it opens a tab, reads the DOM, closes the tab. No POST, no click, no
// typing, no reload of anyone else's window. That is why it is allowed against the LIVE cockpit while
// a walk is running, where the other scripts in this folder are not.
import {execFileSync} from "node:child_process";
import {mkdirSync, writeFileSync} from "node:fs";
import {CDP_PORT} from "../tests/cdp_port.mjs";

// --seqs pins each row to the walker's own correlation keys. Without it a row keeps its LAST three
// matches, which is right only while this observation is the newest thing on the page: on 9-23 the
// obs 2 capture, taken during obs 3, dropped obs 2's own message and picked up obs 3's.
const argv = process.argv.slice(2);
const si = argv.indexOf("--seqs");
const PIN = si < 0 ? null : new Set((argv.splice(si, 2)[1] || "").split(",").map((s) => s.trim()).filter(Boolean));
if (PIN && (!PIN.size || [...PIN].some((s) => !/^\d+$/.test(s)))) { console.error("ABORT: --seqs wants stream seqs, e.g. --seqs 2971,2972"); process.exit(2); }
const [nArg, url = "http://127.0.0.1:8787/", port = CDP_PORT] = argv;
const N = Number(nArg);
if (!Number.isInteger(N) || N < 1 || N > 6) { console.error("usage: node walkcap.mjs <1-6> [url] [port] [--seqs 2971,2972]"); process.exit(2); }
// The target must be the cockpit itself on loopback. A different origin is someone else's page.
if (!/^http:\/\/127\.0\.0\.1:\d+\/(\?.*)?$/.test(url)) { console.error(`ABORT: not the cockpit on loopback: ${url}`); process.exit(2); }

// What counts as the page's evidence for each observation. Each row claim is [what, regex, selector]:
// the SELECTOR matters as much as the text. The room's own events are `article.ev.sys`, and matching
// plain text alone pulled in relay messages that merely mention the word — false correlation keys in a
// receipt are worse than none.
const STREAM = "section[data-panel=stream] .scroll article.ev";
const WANT = {
  1: {name: "Chair spawned from the cockpit",
      rows: [["spawn event", /spawned/, STREAM + ".sys"]],
      bits: [["roster row", "section[data-panel=roster] tbody tr", /^c1/]]},
  2: {name: "A cockpit message wakes it while idle",
      rows: [["the owner's message to the chair", /jake/i, STREAM + ":not(.sys)"],
             ["the wake", /woke/, STREAM + ".sys"]],
      bits: [["roster row", "section[data-panel=roster] tbody tr", /^c1/]]},
  3: {name: "An order reaches it mid-turn",
      rows: [["the order", /order/, STREAM + ".prio"],
             ["nudge delivery", /delivered/, STREAM + ".sys"]], bits: []},
  // cxw's walk QC (`from_cxw_to_oc_17.md`): rows 4-6 matched wording the live room never wrote.
  4: {name: "A Write outside its tree escalates to @OC and is answered",
      rows: [["escalation ask", /@OC|escalat/i, STREAM],
             ["the answer", /answer|approved|allow at L\d/i, STREAM]], bits: []},
  // The designed denial is the launch flag `--disallowedTools AskUserQuestion`: the tool never reaches the
  // room, so there is NO page row for it, by design. Its evidence is the chair's argv (OS-OBSERVED), not this.
  5: {name: "AskUserQuestion is denied and the seat asks the room",
      rows: [["the seat's ask instead", /ask/i, STREAM + ":not(.sys)"]], bits: [],
      note: "the denial is the launch flag --disallowedTools AskUserQuestion: no page row exists for it by design; cite the chair's argv"},
  6: {name: "The chair dies and is resumed",
      rows: [["the death", /died|is gone/, STREAM + ".sys"],
             ["the resume", /resumed/, STREAM + ".sys"]],
      bits: [["roster row", "section[data-panel=roster] tbody tr", /^c1/]]},
};

const t = await (await fetch(`http://127.0.0.1:${port}/json/new?${encodeURIComponent(url)}`, {method: "PUT"})).json();
const ws = new WebSocket(t.webSocketDebuggerUrl);
let id = 0; const pending = new Map();
ws.addEventListener("message", (m) => { const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { const {res, rej} = pending.get(msg.id); pending.delete(msg.id); msg.error ? rej(new Error(msg.error.message)) : res(msg.result); } });
await new Promise((r) => ws.addEventListener("open", r));
const send = (method, params = {}) => new Promise((res, rej) => { const i = ++id; pending.set(i, {res, rej}); ws.send(JSON.stringify({id: i, method, params})); });
await send("Runtime.enable");
await new Promise((r) => setTimeout(r, 9000));                     // the page pages its stream on load
const ev = async (expr) => {
  const r = await send("Runtime.evaluate", {expression: expr, returnByValue: true});
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};

const page = await ev(`({boot: document.getElementById("boot")?.textContent || null,
                         conn: document.getElementById("conn")?.textContent || null,
                         title: document.title, href: location.href,
                         streamTab: document.querySelector("section[data-panel=stream] [role=tab][aria-selected=true]")?.dataset.tab || null})`);
const want = WANT[N];
const rows = [];
for (const [what, re, sel] of want.rows) {
  const found = await ev(`(() => {
    const sel = ${JSON.stringify(sel)};
    const pin = ${JSON.stringify(PIN ? [...PIN] : null)};
    const hits = [...document.querySelectorAll(sel)].filter(a => ${re}.test(a.textContent));
    return (pin ? hits.filter(a => pin.includes(a.dataset.seq)) : hits.slice(-3)).map(a => ({
      selector: sel + '[data-seq="' + a.dataset.seq + '"]', seq: a.dataset.seq || null, ts: a.dataset.ts || null,
      classes: a.className, kind: a.querySelector(".tag")?.textContent || null,
      text: a.textContent.replace(/\\s+/g, " ").trim().slice(0, 300)}));})()`);
  rows.push({what, matched: found.length, elements: found});
}
const bits = [];
for (const [what, sel, re] of want.bits) {
  const found = await ev(`(() => [...document.querySelectorAll(${JSON.stringify(sel)})]
      .filter(e => ${re}.test(e.textContent.trim())).slice(0, 3)
      .map(e => ({selector: ${JSON.stringify(sel)}, text: e.innerText.replace(/\\s+/g, " ").trim().slice(0, 200),
                  state: e.querySelector(".st")?.textContent || null, stateClass: e.querySelector(".st")?.className || null})))()`);
  bits.push({what, matched: found.length, elements: found});
}
await fetch(`http://127.0.0.1:${port}/json/close/${t.id}`);
ws.close();

let head = null;
try { head = execFileSync("git", ["rev-parse", "HEAD"], {cwd: new URL("../../", import.meta.url), encoding: "utf8"}).trim(); } catch { /* not a repo here */ }
const at = new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
const fragment = {
  observation: N, text: want.name,
  ...(want.note ? {not_on_the_page: want.note} : {}),
  evidence_class: "HUMAN-OBSERVED",
  claims: "PRESENTATION ONLY: that the page displayed these elements at this moment. Never delivery, denial, absence or continuity (p7 §14.8).",
  captured_at_utc: at, captured_by: "web/tools/walkcap.mjs (read-only: no POST, no click, no typing)",
  identity: {page_boot: page.boot, page_conn: page.conn, url: page.href, repo_head: head},
  correlation: {seqs: rows.flatMap((r) => r.elements.map((e) => e.seq)).filter(Boolean),
                pinned: PIN ? [...PIN] : null,
                pinned_not_on_page: PIN ? [...PIN].filter((s) => !rows.some((r) => r.elements.some((e) => e.seq === s))) : null},
  page, rows, bits,
};
const dir = new URL("../../_scratch/walk/", import.meta.url);
mkdirSync(dir, {recursive: true});
const file = new URL(`obs${N}_${at.replace(/[:-]/g, "")}.json`, dir);
writeFileSync(file, JSON.stringify(fragment, null, 1));
const hit = rows.filter((r) => r.matched).length, miss = rows.length - hit;
console.log(`obs ${N} · ${hit}/${rows.length} row claims found${miss ? `, ${miss} NOT FOUND` : ""} · ` +
            `${page.boot || "no boot pill"} · ${page.conn || "?"} · seqs [${fragment.correlation.seqs.join(", ")}] · ${file.pathname.replace(/^\//, "")}`);
setTimeout(() => process.exit(0), 200);
