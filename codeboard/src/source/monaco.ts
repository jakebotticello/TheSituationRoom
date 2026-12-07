// Monaco as a reader: read-only, one file, the cited lines marked. Imported only when source is first shown; its
// worker, styles and font are files of the build, so nothing is fetched from anywhere else.
import * as monaco from "monaco-editor/editor/editor.api.js";
import EditorWorker from "monaco-editor/editor/editor.worker.js?worker";
import "monaco-editor/features/find/register.js";
import "monaco-editor/languages/definitions/css/register.js";
import "monaco-editor/languages/definitions/html/register.js";
import "monaco-editor/languages/definitions/javascript/register.js";
import "monaco-editor/languages/definitions/markdown/register.js";
import "monaco-editor/languages/definitions/python/register.js";
import "monaco-editor/languages/definitions/typescript/register.js";
import type {Theme} from "../contracts/bridge.ts";

(globalThis as {MonacoEnvironment?: monaco.Environment}).MonacoEnvironment ??= {getWorker: () => new EditorWorker()};

// the room's language names that Monaco calls something else; it has no JSON colouring outside its JSON service
const NAMES: Record<string, string> = {tsx: "typescript", json: "javascript"};
const painted = (theme: Theme): string => (theme === "dark" ? "vs-dark" : "vs");

export interface Shown {
  text: string;
  language?: string;
  lines?: [number, number];
  theme: Theme;
  label: string;
}

export interface Viewer {
  setTheme(theme: Theme): void;
  cursor(): {line: number; column: number};
  /** Marks, selects and centres the cited lines, with the cursor on the first; given none, only lifts the mark. */
  reveal(lines?: [number, number]): void;
  /** The first and last line of the primary selection, or the cursor's line twice. */
  selected(): [number, number];
  dispose(): void;
}

export function createViewer(host: HTMLElement, shown: Shown): Viewer {
  const model = monaco.editor.createModel(shown.text, NAMES[shown.language ?? ""] ?? shown.language ?? "plaintext");
  const editor = monaco.editor.create(host, {
    model, theme: painted(shown.theme), ariaLabel: shown.label, readOnly: true, domReadOnly: true, links: false,
    automaticLayout: true, minimap: {enabled: false}, scrollBeyondLastLine: false,
  });
  const marked = editor.createDecorationsCollection();
  const reveal = (lines?: [number, number]) => {
    if (!lines) return marked.clear();
    const [first, last] = lines.map((line) => Math.min(line, model.getLineCount()));
    marked.set([{range: new monaco.Range(first, 1, last, 1), options: {isWholeLine: true, className: "cb-cited"}}]);
    // ends at the start of the next line where there is one, so a blank last line still counts as selected
    const [endLine, endColumn] = last < model.getLineCount() ? [last + 1, 1] : [last, model.getLineMaxColumn(last)];
    editor.setSelection(new monaco.Selection(endLine, endColumn, first, 1));
    editor.revealLinesInCenter(first, last);
  };
  reveal(shown.lines);
  return {
    reveal,
    setTheme: (theme) => monaco.editor.setTheme(painted(theme)),
    cursor() {
      const at = editor.getPosition();
      return {line: at?.lineNumber ?? 1, column: at?.column ?? 1};
    },
    selected() {
      const held = editor.getSelection();
      if (!held) return [1, 1];
      const last = held.endColumn === 1 && held.endLineNumber > held.startLineNumber ? held.endLineNumber - 1 : held.endLineNumber;
      return [held.startLineNumber, last];
    },
    dispose() {
      editor.dispose();
      model.dispose();
    },
  };
}
