// P53-12: headings, card titles, menu entries, legends and section labels in web/ are Title Case
// (Cockpit_Design_Guide/Tokens_and_Palette.md §1.2). Page-free: reads source only.
// Limit: it checks the constructions and named tables below (some outside web/), nothing else. A new label
// table, or a heading set by textContent, passes until it is added here.
import assert from "node:assert/strict";
import {readdirSync, readFileSync} from "node:fs";
import test from "node:test";

const WEB = new URL("../", import.meta.url);
const SKIP = /^(tests|tools|xterm|codeboard)\/|(^|\/)fixtures(_codex)?\.js$/;
const MINOR = new Set("a an the and or of to in on for at by".split(" "));
const BRANDS = new Map(["GitHub", "OpenAI", "API", "CLI", "SSH", "TSaR", "UTC", "OC", "MCP", "HTTP"].map((w) => [w.toLowerCase(), w]));
// Captured by a tag but not labels: disclosure lines that are sentences around a count, and a chip inside a row header.
const NOT_LABELS = {
  "codemap/controls.js": ["… more"],
  "panels/desk.js": ["… entries · … · open the full list before approving"],
  "panels/roster.js": ["… guest"],
  "panels/stream.js": ["… more recipients"],
};
const HOLE = "…";

// A " · " starts a new title, so each side has its own first and last word. A filled-in value counts as a word.
export const titleCase = (text) => text.split(" · ").map((segment) => {
  const words = segment.split(" ");
  const real = words.flatMap((word, n) => (/[A-Za-z…]/.test(word) ? [n] : []));
  return words.map((word, n) => word.replace(/[A-Za-z][A-Za-z']*/g, (part) => {
    const lower = part.toLowerCase();
    if (BRANDS.has(lower)) return BRANDS.get(lower);
    if (MINOR.has(lower) && n !== real[0] && n !== real.at(-1)) return lower;
    return part.length > 1 && part === part.toUpperCase() ? part[0] + lower.slice(1) : part[0].toUpperCase() + part.slice(1);
  })).join(" ");
}).join(" · ");

// The literals in one captured fragment: its own text with filled-in values as "…", plus any capitalized
// string chosen inside a value (`${bad ? "Read error" : "Run details"}`).
function literals(raw) {
  const chosen = [];
  let text = "";
  for (let i = 0; i < raw.length; i++) {
    if (!raw.startsWith("${", i)) { text += raw[i]; continue; }
    let depth = 1, j = i + 2;
    for (; j < raw.length && depth; j++) depth += raw[j] === "{" ? 1 : raw[j] === "}" ? -1 : 0;
    chosen.push(...[...raw.slice(i + 2, j - 1).matchAll(/(["'])([A-Z][A-Za-z ,&'-]+)\1/g)].map((m) => m[2]));
    text += ` ${HOLE} `;
    i = j - 1;
  }
  text = text.replace(/(["'`])\s*\+[\s\S]*?\+\s*\1/g, ` ${HOLE} `)       // ' + value + '
    .replace(/<small\b[\s\S]*?<\/small>/g, " ").replace(/<[^>]*>/g, " ").replaceAll("&amp;", "&")
    .split(/\s+/).filter(Boolean).join(" ");
  return [text, ...chosen].filter((s) => /[A-Za-z]{2}/.test(s));
}

const TAGS = "h[1-6]|legend|summary|th|dt|caption|title";
const ANY = [
  new RegExp(`<(?:${TAGS})\\b[^>]*>(?<t>[\\s\\S]*?)</(?:${TAGS})>`, "g"),
  /<(\w+)\b[^>]*class="[^"]*\b(?:telemetry-kicker|summary-kicker|setting-label|role-label)\b[^"]*"[^>]*>(?<t>[\s\S]*?)<\/\1>/g,
  /class="overview-head">(?:<div>)?<strong>(?<t>[\s\S]*?)<\/strong>/g,
  /class="nav-item[^"]*"[^>]*><span[^>]*>[^<]*<\/span><span>(?<t>.*?)<\/span>/g,
  /<button\b[^>]*role="tab"[^>]*>(?<t>.*?)<\/button>/g,
  new RegExp(`\\bel\\(\\s*["'](?:${TAGS})["']\\s*,[^,]*,\\s*(["'\`])(?<t>.*?)\\1`, "g"),
  /\bel\("span", "cmx-eyebrow", (["'`])(?<t>.*?)\1/g,
  /(?:return|\w:) \{title: "(?<t>[^"]*)"/g,
  /\bshowModal\(\s*(["'`])(?<t>.*?)\1/g,
  /\bshowModal\(\s*(?:`[^`]*`|"[^"]*"),\s*"(?<t>[^"]*)"/g,
];

// Labels that reach a heading through a variable: the file, the statement holding them, and each label in it.
const pairs = /\["[\w.-]+", "(?<t>[^"]+)"/g;
const NAMED = [
  ["panels/away.js", /const KINDS = .*;/g, pairs],
  ["panels/board.js", /const (?:SECTIONS|TABS) = .*;/g, pairs],
  ["panels/board.js", /pairs\.push\(.*;/g, /\["(?<t>[A-Z][^"]*)", /g],
  ["panels/roster.js", /const facts = \[[\s\S]*?\];/g, /\["(?<t>[A-Z][^"]*)", /g],
  ["panels/desk.js", /(?:querySelector\("h3"\)|querySelector\("\.desk-ask-title"\))\.textContent = .*;/g, /[?:] "(?<t>[^"]+)"/g],
  ["panels/tests.js", /const LABELS = .*;/g, pairs],
  ["panels/tests.js", /const facts = \[[\s\S]*?\];/g, /\["(?<t>[A-Z][^"]*)", /g],
  ["panels/roles.js", /const values = \[[\s\S]*?\];/g, /\["(?<t>[A-Z][^"]*)", /g],
  ["index.html", /const facts = \[[\s\S]*?\];|facts\.push\(\[.*/g, /\["(?<t>[A-Z][^"]*)", /g],
  ["panels/directives.js", /const BOARDS = \{[\s\S]*?\n\};/g, /head: "(?<t>[^"]+)"/g],
  ["panels/active-rooms.js", /const STEWARD_CARDS = [\s\S]*?\]\];/g, pairs],
  ["panels/stew-masthead.js", /const TABS = .*;/g, pairs],
  ["panels/projectmap.js", /const TABS = .*;/g, pairs],
  ["panels/mode.js", /const MODES = \[[\s\S]*?\n\];/g, /label: "(?<t>[^"]+)"/g],
  ["panels/walk.js", /<div class="acceptance-test">.*/g, /<span>(?<t>[^<]+)<\/span>/g],
  ["panels/walk.js", /<header><span>Phase .*/g, /<header><span>(?<t>.*?)<\/span>/g],
  ["panels/steward-topbar.js", /.*(?:unavailable|usageRender)\(.*/g, /(?:unavailable\(|esc, now, )"(?<t>[^"]+)"/g],
  ["codemap/controls.js", /section\(".*/g, /section\("(?<t>[^"]+)"\)/g],
  ["index.html", /reviewLane\("\w+", .*/g, /reviewLane\("\w+", "(?<t>[^"]+)"/g],
  ["index.html", /getElementById\("guestHistoryTitle"\)\.textContent = .*/g, /`(?<t>.*)`/g],
  ["switchboard/steward.mjs", /const (?:rows|FLAGS) = \[[\s\S]*?\];/g, /\["(?:\w+", ")?(?<t>[A-Z][^"]*)"/g],
  ["switchboard/steward.mjs", /.*(?:unavailable\(|View\]).*/g, /(?:unavailable\(|\["[\w-]+", )"(?<t>[^"]+)"/g],
  ["switchboard/github-accounts.mjs", /.*\$\("list-note"\)\.textContent = rows\.length.*/g, /rows\.length \? "(?<t>[^"]+)"/g],
  ["switchboard/switchboard.mjs", /q\("h3"\)\.textContent = .*;/g, /`(?<t>.*)`;/g],
  // The Code Map: its graph sections, its file tree's root group and the built-in overview entry (source, not the bundle).
  ["../room/codemap_parts.py", /^PARTS = \([\s\S]*?^\)/gm, /^ {4}\("[\w-]+", "(?<t>[^"]+)"/gm],
  ["panels/projectmap.js", /\bdir\("Repository.*/g, /dir\("(?<t>[^"]+)"/g],
  ["../codeboard/src/app/Workspace.tsx", /.*Repository [Oo]verview.*/g, /[>"](?<t>Repository [Oo]verview)[<"]/g],
  ["../codeboard/src/catalog/Catalog.tsx", /.*Repository [Oo]verview.*/g, />(?<t>Repository [Oo]verview)</g],
];

const files = () => readdirSync(WEB, {recursive: true}).map((f) => f.replaceAll("\\", "/")).filter((f) => !SKIP.test(f)).sort();
const read = (file) => readFileSync(new URL(file, WEB), "utf8").replaceAll("\r\n", "\n");

function found() {
  const out = [];
  const take = (file, src, at, raw) => {
    const line = src.slice(0, at).split("\n").length;
    for (const text of literals(raw)) out.push({file, line, text});
  };
  for (const file of files().filter((f) => /\.(html|js|mjs)$/.test(f))) {
    const src = read(file);
    for (const rx of ANY) for (const m of src.matchAll(rx)) take(file, src, m.index, m.groups.t);
  }
  for (const [file, statement, label] of NAMED) {
    const src = read(file), before = out.length;
    for (const s of src.matchAll(statement)) for (const m of s[0].matchAll(label)) take(file, src, s.index + m.index, m.groups.t);
    assert.ok(out.length > before, `${file}: nothing matched ${statement}; the named table moved, so fix this entry`);
  }
  return out;
}

test("the casing rule itself", () => {
  assert.equal(titleCase("Accounts & billing"), "Accounts & Billing");
  assert.equal(titleCase("Cited in this row"), "Cited in This Row");
  assert.equal(titleCase("Sign-ins"), "Sign-Ins");
  assert.equal(titleCase("TO BUILD"), "To Build");
  assert.equal(titleCase("Add github account"), "Add GitHub Account");
  assert.equal(titleCase("board · The Situation Room"), "Board · The Situation Room");
  assert.equal(titleCase("… to …"), "… to …");
});

test("every heading and label literal in web/ is Title Case", () => {
  const wrong = found().filter(({file, text}) => !NOT_LABELS[file]?.includes(text) && titleCase(text) !== text)
    .map(({file, line, text}) => `web/${file}:${line} "${text}" -> "${titleCase(text)}"`);
  assert.deepEqual([...new Set(wrong)], []);
});

// The source casing is what the owner reads, so CSS must not recase it. These are states and IDs, not headings.
const MAY_UPPERCASE = [".walk-observation em", ".command-header .pill", ".tb-state", ".build-telemetry-stat em",
  ".progress-row-state", ".projmap-qo-kind", ".room-card-foot"];

test("no stylesheet forces case on a heading or label", () => {
  const forced = [];
  for (const file of files().filter((f) => f.endsWith(".css"))) {
    for (const [, selector, body] of read(file).replace(/\/\*[\s\S]*?\*\//g, "").matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
      const name = selector.trim();
      if (/text-transform:\s*(uppercase|lowercase|capitalize)/.test(body) && !MAY_UPPERCASE.some((ok) => name.endsWith(ok)))
        forced.push(`web/${file}: ${name}`);
    }
  }
  assert.deepEqual(forced, []);
});
