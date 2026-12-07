// The built output, not the sources: the page bundle mounts under a synthetic host from files alone and builds the same
// twice, and the semantic worker runs from its own output folder.
import {execFile, spawnSync} from "node:child_process";
import {createHash} from "node:crypto";
import {mkdtempSync, readdirSync, readFileSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {pathToFileURL} from "node:url";
import {promisify} from "node:util";
import {afterAll, beforeAll, describe, expect, it, vi} from "vitest";

const root = join(import.meta.dirname, "..", "..");      // not new URL(...): in a page environment Vite rewrites that
const out = join(root, "node_modules", ".codeboard-bundle-test");

async function vite(dir: string, ...extra: string[]): Promise<void> {
  await promisify(execFile)(process.execPath, [join(root, "node_modules", "vite", "bin", "vite.js"), "build", "--outDir", dir, "--emptyOutDir", ...extra],
    {cwd: root, env: {...process.env, NODE_ENV: "production"}});
}

async function build(name: string): Promise<Record<string, string>> {
  const dir = join(out, name);
  await vite(dir);
  const files = readdirSync(dir, {recursive: true, withFileTypes: true}).filter((entry) => entry.isFile());
  return Object.fromEntries(files.map((entry) => {
    const path = join(entry.parentPath, entry.name);
    return [path.slice(dir.length + 1), createHash("sha256").update(readFileSync(path)).digest("hex")];
  }));
}

describe("page bundle", () => {
  let first: Record<string, string>, second: Record<string, string>;
  beforeAll(async () => {
    first = await build("one");
    second = await build("two");
  }, 120_000);
  afterAll(() => rmSync(out, {recursive: true, force: true}));

  it("has the two stable names and is the same bytes when built again", () => {
    expect(Object.keys(first)).toEqual(expect.arrayContaining(["codeboard.js", "codeboard.css"]));
    expect(second).toEqual(first);
  });

  it("mounts, activates and disposes under a synthetic host", async () => {
    const {mount} = await import(/* @vite-ignore */ pathToFileURL(join(out, "one", "codeboard.js")).href);
    const body = document.body.appendChild(document.createElement("div"));
    const calls: string[] = [];
    let watching = 0;
    const handle = mount(body, {
      context: () => ({arc: "HARNESS_demo"}),
      send: async (_path: string, init: RequestInit) => {
        const {call} = JSON.parse(init.body as string);
        calls.push(call);
        return call === "board.list" ? new Response(JSON.stringify({boards: []}))
          : new Response(JSON.stringify({error: "unavailable", detail: "no service here"}), {status: 503});
      },
      watch: () => (watching++, () => void watching--),
    });
    handle.setActive(true);
    // the map slot's own words: its chunk was found beside the entry, loaded and drawn
    await vi.waitFor(() => expect(body.textContent).toContain("The repository overview could not be read: no service here"), {timeout: 20_000});
    expect(body.textContent).not.toContain("The map view is not in this build");
    expect(calls[0]).toBe("board.list");                   // what else is asked depends on which features are built
    handle.dispose();
    expect(body.childNodes).toHaveLength(0);
    expect(watching).toBe(0);
  }, 30_000);
});

describe("semantic worker build", () => {
  // Built outside the package, so nothing can be answered out of node_modules: what runs is what gets installed.
  let dir: string;
  afterAll(() => rmSync(dir, {recursive: true, force: true}));

  it("parses every declared language from its own folder", async () => {
    dir = mkdtempSync(join(tmpdir(), "codeboard-semantic-"));
    await vite(dir, "--mode", "semantic");
    const sources: Record<string, string> = {
      python: "def f():\n    pass\n", javascript: "function f() {}\n", typescript: "function f(a: number) {}\n",
      tsx: "const x = <p>hi</p>;\n", json: "{\"a\": 1}\n", html: "<p>hi</p>\n", css: ".a { color: red; }\n",
    };
    const files = Object.entries(sources).map(([language, text]) => ({path: `x.${language}`, language, text}));
    const child = spawnSync(process.execPath, [join(dir, "worker.mjs")],
      {cwd: dir, input: JSON.stringify({op: "index", budgetMs: 20_000, files}), encoding: "utf8", timeout: 30_000});
    expect(child.stderr).toBe("");
    const lines = child.stdout.trim().split("\n").map((line) => JSON.parse(line));
    expect(lines.map((line) => [line.path ?? line.type, line.status ?? ""])).toEqual([...files.map((file) => [file.path, "ok"]), ["done", ""]]);
  }, 120_000);
});
