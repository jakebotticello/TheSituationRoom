// oc#184: the chat's link pass (web/links.js), run in plain node, no browser:  node web/tests/test_md_links.mjs
import assert from "node:assert/strict";
import {linkify} from "../links.js";

const url = (u, text = u) => `<a href="${u}" target="_blank" rel="noopener noreferrer">${text}</a>`;
const file = (p, text = p) => `<a href="#" class="file-link" data-open-file="${p}">${text}</a>`;
let n = 0;
const t = (name, fn) => { fn(); n++; console.log("ok", name); };

t("an http and an https address open in a new tab", () => {
  assert.equal(linkify("see https://example.com/a?b=1&c=2 now"), `see ${url("https://example.com/a?b=1&amp;c=2")} now`);
  assert.equal(linkify("http://127.0.0.1:8787/"), url("http://127.0.0.1:8787/"));
});
t("trailing punctuation is text, not part of the link", () => {
  assert.equal(linkify("(https://a.io/x)."), `(${url("https://a.io/x")}).`);
  assert.equal(linkify("open C:\\projects\\sample\\a.md, then"), `open ${file("C:\\projects\\sample\\a.md")}, then`);
});
t("a drive path, either slash, is a file link that carries no URL", () => {
  assert.equal(linkify("C:/projects/sample/tsar/room/files.py"), file("C:/projects/sample/tsar/room/files.py"));
  assert.ok(!/href="[^#]/.test(linkify("C:\\projects\\sample\\a.md")));
});
t("file:, javascript:, data: and ftp: never link", () => {
  for (const s of ["javascript:alert(1)", "file:///C:/x", "data:text/html,<b>", "ftp://h/x", "vbscript:x"]) {
    assert.ok(!linkify(s).includes("<a "), s);
  }
});
t("a UNC or device path never links", () => {
  for (const s of ["\\\\host\\share\\a.md", "\\\\?\\C:\\projects\\sample\\a.md", "\\\\.\\C:\\x"]) assert.ok(!linkify(s).includes("<a "), s);
});
t("a word that only ends in a drive letter is not a path", () => {
  assert.ok(!linkify("abcC:\\x\\y").includes("<a "));
  assert.ok(!linkify("http-only C:relative").includes("<a "));
});
t("href and text are escaped separately, so markup in a path cannot break out", () => {
  const out = linkify(`C:\\a\\b&c.md and https://x.io/"onmouseover=alert(1)`);
  assert.ok(out.includes(`data-open-file="C:\\a\\b&amp;c.md"`), out);
  assert.ok(!out.includes(`"onmouseover`), out);
  assert.equal(linkify("<img src=x onerror=1> C:\\a.md").startsWith("&lt;img src=x onerror=1&gt; "), true);
});
t("text around a link is escaped", () => {
  assert.equal(linkify("a < b & https://x.io > c"), `a &lt; b &amp; ${url("https://x.io")} &gt; c`);
});
t("a bold marker next to a link stays out of it", () => {
  assert.equal(linkify("**https://x.io**"), `**${url("https://x.io")}**`);
});
t("several links in one line each get their own anchor", () => {
  const out = linkify("C:\\a.md and C:\\b.md and https://x.io");
  assert.equal((out.match(/<a /g) || []).length, 3);
});
t("the Lists mode marks only local paths, and chat's default marks none (oc#277)", () => {
  const text = "C:\\a\\run.ps1 and https://x.io and C:/b/c.pdf";
  const out = linkify(text, "list");
  assert.equal((out.match(/data-open-via="list"/g) || []).length, 2);
  assert.ok(out.includes(url("https://x.io")) && !url("https://x.io").includes("data-open-via"));
  assert.ok(!linkify(text).includes("data-open-via"));
  for (const mode of ["chat", "LIST", true, 1, {}]) assert.ok(!linkify(text, mode).includes("data-open-via"), String(mode));
});
console.log(`${n} passed`);
