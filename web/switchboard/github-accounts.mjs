// One fixed enrollment action. Polling and Refresh only read; every success is bound to the submitted nonce and identity.
import {startAppearance} from "./appearance.mjs";

export const PATH = "/api/github-accounts", POLL_MS = 2000, WAIT_MS = 125000;
const LABEL = /^[A-Za-z0-9_-]{1,64}$/, OWNER = /^(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}$/;
const NONCE = /^[0-9a-f]{32}$/;
const PUBLIC = /^ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI[A-Za-z0-9+/]{43} tsar-broker:([A-Za-z0-9_-]{1,64})$/;
const REFUSALS = ["id_taken", "owner_taken", "bad_row", "pin_missing", "key_missing", "pub_bad", "account_failed"];

export function identity(label, owner) {
  label = String(label ?? "").trim(); owner = String(owner ?? "").trim().toLowerCase();
  if (!LABEL.test(label)) throw new Error("Label must be 1–64 letters, digits, underscores or hyphens.");
  if (!OWNER.test(owner)) throw new Error("Enter a GitHub owner of 1–100 letters, digits, dots, underscores or hyphens.");
  return {label, owner};
}

export function checkedResult(out, sent) {
  if (!out || out.nonce !== sent.nonce || out.label !== sent.label || out.owner !== sent.owner)
    throw new Error("Enrollment result did not match this request; success is unknown.");
  const answer = {nonce: sent.nonce, label: sent.label, owner: sent.owner, outcome: out.outcome};
  if (["created", "present"].includes(out.outcome)) {
    const pub = typeof out.pub === "string" && PUBLIC.exec(out.pub);
    if (!pub || pub[0] !== out.pub || pub[1] !== sent.label) throw new Error("Enrollment returned no matching public key; success is unknown.");
    return {...answer, pub: out.pub};
  }
  if (out.outcome === "refused" && REFUSALS.includes(out.refusal)) return {...answer, refusal: out.refusal};
  if (["pending", "unknown"].includes(out.outcome)) return answer;
  throw new Error("Enrollment returned no usable result; success is unknown.");
}

export function client(fetchFn) {
  async function call(path, body) {
    const response = await fetchFn(path, {method: body ? "POST" : "GET", cache: "no-store",
      ...(body ? {headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)} : {}),
      signal: AbortSignal.timeout(20000)});
    let out;
    try { out = await response.json(); } catch (_) { throw new Error("GitHub accounts returned an unreadable answer."); }
    if (!response.ok || out?.error) throw new Error(typeof out?.error === "string" ? out.error : "GitHub accounts unavailable.");
    return out;
  }
  return {
    async accounts() {
      const out = await call("/api/rooms/accounts");
      if (!Array.isArray(out?.accounts) || out.accounts.some((row) => !row || !LABEL.test(row.label) || !OWNER.test(row.owner)
          || Object.keys(row).sort().join(",") !== "label,owner")) throw new Error("No usable enrolled account list.");
      return out.accounts;
    },
    async enroll(label, owner) {
      const sent = identity(label, owner);
      let out;
      try { out = await call(PATH, sent); }
      catch (error) { throw new Error(`${error.message} Enrollment may be queued; retry the same label and owner.`); }
      if (!NONCE.test(out?.nonce) || out.label !== sent.label || out.owner !== sent.owner || typeof out.started !== "boolean"
          || !["pending", "unknown"].includes(out.outcome) || (out.outcome === "pending" && !out.started))
        throw new Error("Enrollment submission was not confirmed; it may be queued. Retry the same label and owner.");
      return {nonce: out.nonce, ...sent, outcome: out.outcome};
    },
    async result(sent) { return checkedResult(await call(`${PATH}/result?nonce=${encodeURIComponent(sent.nonce)}`), sent); },
  };
}

export const resultText = (out) => ["created", "present"].includes(out.outcome) ? "Key enrolled; add it on GitHub."
  : out.outcome === "refused" ? `Enrollment refused (${out.refusal}). Recover the existing account explicitly; no key was rotated.`
    : out.outcome === "pending" ? "Enrollment pending…"
      : "Enrollment unknown. Refresh to check for a late result. Retry by enrolling the same label and owner.";

export function mount(doc, api, {sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)), now = Date.now,
  clipboard = globalThis.navigator?.clipboard} = {}) {
  const $ = (id) => doc.getElementById(id);
  let pending = false, sent = null, publicKey = "";
  const reads = {accounts: 0, result: 0};
  function readTurn(resource) {
    const sequence = ++reads[resource], request = sent;
    return {request, current: () => reads[resource] === sequence && sent === request};
  }
  function note(text, tone = "") {
    $("result-note").textContent = text;
    $("result-note").className = `msg ${tone}`;
  }
  function busy(value) {
    pending = value;
    $("enrollment-fields").disabled = value;
    $("add").disabled = value;
  }
  function paint(out) {
    publicKey = out.pub || "";
    $("public-key").textContent = publicKey;
    $("public-result").hidden = !publicKey;
    note(resultText(out), publicKey ? "ok" : out.outcome === "pending" ? "" : "warn");
  }
  async function refreshAccounts() {
    const turn = readTurn("accounts");
    try {
      const rows = await api.accounts();
      if (!turn.current()) return;
      $("accounts").replaceChildren(...rows.map((row) => {
        const li = doc.createElement("li"); li.textContent = `${row.label} · ${row.owner}`; return li;
      }));
      $("list-note").textContent = rows.length ? "Enrolled Accounts" : "No GitHub push accounts enrolled.";
    } catch (error) {
      if (!turn.current()) return;
      $("accounts").replaceChildren();
      $("list-note").textContent = `Accounts unavailable: ${error.message}`;
    }
  }
  async function readResult() {
    const turn = readTurn("result");
    try {
      const out = await api.result(turn.request);
      if (!turn.current()) return null;
      paint(out);
      if (out.pub) await refreshAccounts();
      return out;
    } catch (error) {
      if (turn.current()) note(`Enrollment not confirmed: ${error.message}`, "warn");
      return null;
    }
  }
  $("add").addEventListener("click", () => { $("enrollment").hidden = false; });
  $("enrollment").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (pending) return;
    ++reads.accounts; ++reads.result;
    busy(true); sent = null; publicKey = ""; $("public-result").hidden = true; $("public-key").textContent = "";
    note("Submitting enrollment…");
    try {
      sent = await api.enroll($("enrollment").elements.label.value, $("enrollment").elements.owner.value);
      paint(sent);
      const deadline = now() + WAIT_MS;
      while (true) {
        const out = await readResult();
        if (publicKey || (out && out.outcome !== "pending")) break;
        if (now() >= deadline) { ++reads.result; paint({outcome: "unknown"}); break; }
        await sleep(POLL_MS);
      }
    } catch (error) { note(`Enrollment not confirmed: ${error.message}`, "warn"); }
    finally { busy(false); }
  });
  $("refresh").addEventListener("click", async () => {
    await refreshAccounts();
    if (sent) await readResult();
  });
  $("copy").addEventListener("click", async () => {
    if (!publicKey) return;
    try { await clipboard.writeText(publicKey); note("Public key copied; add it on GitHub.", "ok"); }
    catch (_) { note("Copy unavailable. Select and copy the public key above.", "warn"); }
  });
  return {ready: refreshAccounts()};
}

if (typeof document !== "undefined") {
  startAppearance(window);
  mount(document, client((...args) => fetch(...args)));
}
