/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import {readFileSync} from "node:fs";
import {defineConfig, type Plugin, type UserConfig} from "vite";

// The room serves the build as static files under /web/codeboard/assets/. No dev server and no CDN at run time.
// `codeboard.js` and `codeboard.css` are the two stable names web/codeboard/mount.js loads; everything else is
// content-hashed and resolved relative to the entry module (base "./"), workers and .wasm files included.
const page: UserConfig = {
  base: "./",
  plugins: [react()],
  build: {
    outDir: "../web/codeboard/assets",
    emptyOutDir: true,
    target: "es2022",
    cssCodeSplit: false,                 // one stylesheet: a JS entry has no page to inject split CSS into
    assetsInlineLimit: 0,                // .wasm and fonts stay files, never base64 in a chunk
    modulePreload: false,
    rollupOptions: {
      input: {codeboard: "src/entry.tsx", share: "src/transfer/viewer.tsx"},     // share.js: the snapshot page's
      preserveEntrySignatures: "exports-only",
      output: {
        entryFileNames: "[name].js",
        chunkFileNames: "[name]-[hash].js",
        assetFileNames: (info) => (info.names?.some((n) => n.endsWith(".css")) ? "codeboard.css" : "[name]-[hash][extname]"),
      },
    },
  },
  worker: {format: "es"},
  // tests/contracts and tests/semantic are node:test files, which Node runs as they stand (`npm run test:node`).
  test: {environment: "jsdom", include: ["tests/**/*.test.{ts,tsx}"], exclude: ["tests/{contracts,semantic}/**"]},
};

// The structural-comparison worker is a Node child of the room, not a page script: one self-contained worker.mjs with
// the parser runtime and the seven grammars beside it under their package file names.
const WASM = [
  "web-tree-sitter/web-tree-sitter.wasm",
  "tree-sitter-python/tree-sitter-python.wasm",
  "tree-sitter-javascript/tree-sitter-javascript.wasm",
  "tree-sitter-typescript/tree-sitter-typescript.wasm",
  "tree-sitter-typescript/tree-sitter-tsx.wasm",
  "tree-sitter-json/tree-sitter-json.wasm",
  "tree-sitter-html/tree-sitter-html.wasm",
  "tree-sitter-css/tree-sitter-css.wasm",
];
const grammars: Plugin = {
  name: "codeboard-grammars",
  generateBundle() {
    for (const file of WASM) {
      this.emitFile({type: "asset", fileName: file.slice(file.indexOf("/") + 1), source: readFileSync(new URL(`node_modules/${file}`, import.meta.url))});
    }
  },
};
const semantic: UserConfig = {
  plugins: [grammars],
  publicDir: false,
  ssr: {noExternal: true},               // nothing to resolve from node_modules where it runs
  build: {
    ssr: "src/semantic/worker.ts",
    outDir: "../codeboard-runtime/semantic",          // staged into the install with the other runtimes
    emptyOutDir: true,
    target: "node24",
    rollupOptions: {output: {entryFileNames: "worker.mjs", chunkFileNames: "[name]-[hash].mjs"}},
  },
};

export default defineConfig(({mode}) => (mode === "semantic" ? semantic : page));
