import { existsSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createHash } from "node:crypto";
var SHAPE_TOKENS = 12;
function changedLines(hunk) {
	const out = {
		id: hunk.id,
		old: /* @__PURE__ */ new Map(),
		new: /* @__PURE__ */ new Map(),
		runs: []
	};
	let oldLine = hunk.oldStart;
	let newLine = hunk.newStart;
	let run;
	for (const line of hunk.lines) {
		const mark = line[0];
		if (mark === "\\") continue;
		if (mark !== "-" && mark !== "+") {
			run = void 0;
			oldLine += 1;
			newLine += 1;
			continue;
		}
		if (!run) out.runs.push(run = {
			old: [],
			new: []
		});
		const text = line.slice(1);
		if (mark === "-") {
			run.old.push([oldLine, text]);
			out.old.set(oldLine++, text);
		} else {
			run.new.push([newLine, text]);
			out.new.set(newLine++, text);
		}
	}
	return out;
}
function flatten(defs, parent, out) {
	for (const def of defs) {
		const flat = {
			def,
			parent
		};
		out.push(flat);
		flatten(def.children, flat, out);
	}
	return out;
}
/** The indexes of one longest increasing run of `values`: the items that kept their order. */
function steady(values) {
	const tails = [];
	const back = [];
	values.forEach((value, index) => {
		let low = 0;
		let high = tails.length;
		while (low < high) {
			const middle = low + high >> 1;
			if (values[tails[middle]] < value) low = middle + 1;
			else high = middle;
		}
		back[index] = low ? tails[low - 1] : -1;
		tails[low] = index;
	});
	const kept = /* @__PURE__ */ new Set();
	for (let at = tails.length ? tails[tails.length - 1] : -1; at >= 0; at = back[at]) kept.add(at);
	return kept;
}
var sameBody = (a, b) => a.kind === b.kind && a.shape === b.shape && (a.name === b.name || a.kind !== "section" && a.size >= SHAPE_TOKENS);
/** Head definition -> its base definition: first by qualified name, then by an identical body elsewhere in the file. */
function match(base, head) {
	const fromHead = /* @__PURE__ */ new Map();
	const taken = /* @__PURE__ */ new Set();
	const pair = (before, after) => {
		fromHead.set(after, before);
		taken.add(before);
	};
	const byName = new Map(base.map((item) => [`${item.def.kind} ${item.def.qual}`, item.def]));
	for (const item of head) {
		const before = byName.get(`${item.def.kind} ${item.def.qual}`);
		if (before) pair(before, item.def);
	}
	const byShape = /* @__PURE__ */ new Map();
	for (const item of base) if (!taken.has(item.def)) byShape.set(item.def.shape, [...byShape.get(item.def.shape) ?? [], item.def]);
	for (const item of head) {
		if (fromHead.has(item.def)) continue;
		const before = byShape.get(item.def.shape)?.find((other) => !taken.has(other) && sameBody(other, item.def));
		if (before) pair(before, item.def);
	}
	const baseParent = new Map(base.map((item) => [item.def, item.parent?.def]));
	const relocated = /* @__PURE__ */ new Set();
	const siblings = /* @__PURE__ */ new Map();
	for (const item of head) {
		const before = fromHead.get(item.def);
		if (!before) continue;
		const parent = item.parent?.def;
		const was = baseParent.get(before);
		if ((parent ? fromHead.get(parent) : void 0) !== was || Boolean(parent) !== Boolean(was)) relocated.add(item.def);
		else siblings.set(parent, [...siblings.get(parent) ?? [], [before, item.def]]);
	}
	for (const pairs of siblings.values()) {
		pairs.sort((a, b) => a[0].start - b[0].start);
		const kept = steady(pairs.map(([, after]) => after.start));
		pairs.forEach(([, after], index) => {
			if (!kept.has(index)) relocated.add(after);
		});
	}
	return {
		fromHead,
		relocated
	};
}
function compareFile(file) {
	const basePath = file.oldPath ?? file.path;
	const summaryLines = file.summaryLines ?? 40;
	const changed = file.hunks.map(changedLines);
	const flatBase = flatten(file.base, void 0, []);
	const { fromHead, relocated } = match(flatBase, flatten(file.head, void 0, []));
	const matched = new Set(fromHead.values());
	const loose = [];
	const ref = (side, def) => ({
		path: side === "base" ? basePath : file.path,
		side,
		startLine: def.start,
		endLine: def.end,
		pin: file.pins[side]
	});
	const within = (lines, def) => Boolean(def) && [...lines.keys()].some((line) => line >= def.start && line <= def.end);
	const touching = (before, after) => changed.filter((hunk) => within(hunk.old, before) || within(hunk.new, after)).map((hunk) => hunk.id);
	const finish = (unit, children, calls) => {
		if (unit.change === "unchanged" && !unit.hunks.length && !children.length) return void 0;
		if (calls.length) unit.calls = calls;
		if (children.length) unit.children = children;
		return unit;
	};
	const present = (units) => units.filter((unit) => Boolean(unit));
	const removed = (def) => {
		const unit = {
			id: `${basePath}#base:${def.qual}`,
			kind: def.kind,
			name: def.name,
			change: "removed",
			hunks: touching(def, void 0),
			base: ref("base", def)
		};
		loose.push({
			path: file.path,
			side: "base",
			def,
			unit,
			ref: unit.base
		});
		return finish(unit, present(def.children.filter((item) => !matched.has(item)).map(removed)), def.calls);
	};
	const survivor = new Map([...fromHead].map(([after, before]) => [before, after]));
	const orphans = /* @__PURE__ */ new Map();
	for (const item of flatBase) {
		if (matched.has(item.def)) continue;
		const parent = item.parent?.def;
		if (parent && !matched.has(parent)) continue;
		const under = parent && survivor.get(parent);
		orphans.set(under, [...orphans.get(under) ?? [], item.def]);
	}
	const walk = (def) => {
		const before = fromHead.get(def);
		const children = present([...def.children.map(walk), ...(orphans.get(def) ?? []).map(removed)]);
		let change = "added";
		if (before) {
			if (before.shape !== def.shape) change = "changed";
			else if (before.name !== def.name) change = relocated.has(def) ? "moved" : "changed";
			else change = relocated.has(def) ? "moved" : "unchanged";
		}
		const unit = {
			id: `${file.path}#${def.qual}`,
			kind: def.kind,
			name: def.name,
			change,
			hunks: touching(before, def),
			head: ref("head", def),
			...before ? { base: ref("base", before) } : {}
		};
		if (change === "added") {
			loose.push({
				path: file.path,
				side: "head",
				def,
				unit,
				ref: unit.head
			});
			if (def.outline.length && def.end - def.start + 1 >= summaryLines) unit.summary = {
				label: "structural summary",
				text: def.outline.join("\n")
			};
		}
		return finish(unit, children, def.calls);
	};
	const units = present([...file.head.map(walk), ...(orphans.get(void 0) ?? []).map(removed)]);
	units.push(...outside(file, changed, basePath));
	return {
		units,
		loose
	};
}
/** Changed, non-blank lines that no definition holds, one unit per contiguous stretch, labeled as such. */
function outside(file, changed, basePath) {
	const stretches = (lines, defs) => {
		const out = [];
		let open = false;
		for (const [line, text] of lines) {
			const free = text.trim() !== "" && !defs.some((def) => line >= def.start && line <= def.end);
			if (free && open) out[out.length - 1][1] = line;
			else if (free) out.push([line, line]);
			open = free;
		}
		return out;
	};
	const units = [];
	for (const hunk of changed) {
		let index = 0;
		for (const run of hunk.runs) {
			const olds = stretches(run.old, file.base);
			const news = stretches(run.new, file.head);
			for (let at = 0; at < Math.max(olds.length, news.length); at += 1) {
				const old = olds[at];
				const now = news[at];
				const lines = now ?? old;
				const unit = {
					id: `${file.path}#outside:${hunk.id}:${index++}`,
					kind: "other",
					name: `outside definitions, line${lines[0] === lines[1] ? ` ${lines[0]}` : `s ${lines[0]}-${lines[1]}`}`,
					change: old && now ? "changed" : now ? "added" : "removed",
					hunks: [hunk.id]
				};
				if (old) unit.base = {
					path: basePath,
					side: "base",
					startLine: old[0],
					endLine: old[1],
					pin: file.pins.base
				};
				if (now) unit.head = {
					path: file.path,
					side: "head",
					startLine: now[0],
					endLine: now[1],
					pin: file.pins.head
				};
				units.push(unit);
			}
		}
	}
	return units;
}
/** A definition removed in one place whose identical body is added in another has moved: both ends say so and carry
*  both references. The units are edited in place; the answer names what changed. */
function crossMoves(loose) {
	const gone = /* @__PURE__ */ new Map();
	for (const item of loose) if (item.side === "base") gone.set(item.def.shape, [...gone.get(item.def.shape) ?? [], item]);
	const moves = [];
	const used = /* @__PURE__ */ new Set();
	const move = (from, to) => {
		for (const end of [from, to]) {
			used.add(end.unit);
			end.unit.change = "moved";
			end.unit.base = from.ref;
			end.unit.head = to.ref;
			delete end.unit.summary;
			moves.push({
				path: end.path,
				id: end.unit.id,
				base: from.ref,
				head: to.ref
			});
		}
	};
	for (const item of [...loose].sort((a, b) => b.def.size - a.def.size)) {
		if (item.side !== "head" || used.has(item.unit)) continue;
		const from = gone.get(item.def.shape)?.find((other) => !used.has(other.unit) && sameBody(other.def, item.def));
		if (from) move(from, item);
	}
	return moves;
}
// src/semantic/extract.ts
var CALL_LIMIT = 50;
var OUTLINE_LIMIT = 60;
var SECTION_TAGS = /* @__PURE__ */ new Set([
	"head",
	"body",
	"script",
	"style",
	"main",
	"nav",
	"section",
	"header",
	"footer",
	"article",
	"aside",
	"template"
]);
var FUNCTIONS = /* @__PURE__ */ new Set([
	"arrow_function",
	"function_expression",
	"generator_function"
]);
var clip = (text, limit) => {
	const flat = text.replace(/\s+/g, " ").trim();
	return flat.length > limit ? `${flat.slice(0, limit)}…` : flat;
};
var firstLine = (node) => clip(node.text.split("\n", 1)[0], 100);
var named = (node) => node.namedChildren.filter((child) => child !== null);
var child = (node, type) => named(node).find((item) => item.type === type);
var bare = (text) => text.replace(/^["'`]|["'`]$/g, "");
var startLine = (node) => node.startPosition.row + 1;
var endLine = (node) => node.endPosition.column === 0 && node.endPosition.row > node.startPosition.row ? node.endPosition.row : node.endPosition.row + 1;
function titled(kind, node, field, inner) {
	const name = node.childForFieldName(field);
	return name ? {
		kind,
		name: clip(name.text, 120),
		nameId: name.id,
		body: node,
		inner
	} : null;
}
function python(node) {
	if (node.type === "decorated_definition") {
		const target = node.childForFieldName("definition");
		const seen = target && python(target);
		return seen ? {
			...seen,
			body: node
		} : null;
	}
	if (node.type === "function_definition") return titled("function", node, "name");
	if (node.type === "class_definition") return titled("class", node, "name", node.childForFieldName("body"));
	return null;
}
function valued(node, name, value) {
	if (!name || !value) return null;
	const isClass = value.type === "class";
	if (!isClass && !FUNCTIONS.has(value.type)) return null;
	return {
		kind: isClass ? "class" : "function",
		name: clip(name.text, 120),
		nameId: name.id,
		body: node,
		inner: isClass ? value.childForFieldName("body") : void 0
	};
}
function script(node) {
	switch (node.type) {
		case "export_statement": {
			const target = node.childForFieldName("declaration") ?? node.childForFieldName("value");
			if (!target) return null;
			const seen = script(target);
			if (seen) return {
				...seen,
				body: node
			};
			if (target.type !== "class" && !FUNCTIONS.has(target.type)) return null;
			return {
				kind: target.type === "class" ? "class" : "function",
				name: "default",
				body: node,
				inner: target.type === "class" ? target.childForFieldName("body") : void 0
			};
		}
		case "function_declaration":
		case "generator_function_declaration":
		case "method_definition": return titled("function", node, "name");
		case "class_declaration":
		case "abstract_class_declaration": return titled("class", node, "name", node.childForFieldName("body"));
		case "interface_declaration":
		case "enum_declaration":
		case "type_alias_declaration": return titled("class", node, "name");
		case "field_definition": return valued(node, node.childForFieldName("property"), node.childForFieldName("value"));
		case "public_field_definition":
		case "variable_declarator": return valued(node, node.childForFieldName("name"), node.childForFieldName("value"));
		case "pair": return valued(node, node.childForFieldName("key"), node.childForFieldName("value"));
		case "assignment_expression": return valued(node, node.childForFieldName("left"), node.childForFieldName("right"));
		case "lexical_declaration":
		case "variable_declaration": {
			const only = named(node).filter((item) => item.type === "variable_declarator");
			const seen = only.length === 1 ? script(only[0]) : null;
			return seen ? {
				...seen,
				body: node
			} : null;
		}
		default: return null;
	}
}
function json(node, depth) {
	if (node.type !== "pair") return null;
	const key = node.childForFieldName("key");
	const value = node.childForFieldName("value");
	if (!key) return null;
	return {
		kind: "section",
		name: clip(bare(key.text), 120),
		nameId: key.id,
		body: node,
		inner: depth === 0 && value?.type === "object" ? value : void 0
	};
}
function attributes(element) {
	const open = child(element, "start_tag") ?? child(element, "self_closing_tag");
	const values = /* @__PURE__ */ new Map();
	if (!open) return {
		tag: "",
		values
	};
	for (const item of named(open).filter((part) => part.type === "attribute")) {
		const [key, value] = named(item);
		if (key) values.set(key.text.toLowerCase(), value ? bare(value.text) : "");
	}
	return {
		tag: child(open, "tag_name")?.text.toLowerCase() ?? "",
		values
	};
}
function html(node) {
	if (![
		"element",
		"script_element",
		"style_element"
	].includes(node.type)) return null;
	const { tag, values } = attributes(node);
	const id = values.get("id");
	if (!id && !SECTION_TAGS.has(tag)) return null;
	return {
		kind: "section",
		name: clip(id ? `${tag}#${id}` : tag, 120),
		body: node,
		inner: node
	};
}
function css(node) {
	if (node.type === "rule_set") {
		const selectors = child(node, "selectors");
		return selectors ? {
			kind: "section",
			name: clip(selectors.text, 120),
			body: node
		} : null;
	}
	if (![
		"media_statement",
		"supports_statement",
		"keyframes_statement",
		"at_rule"
	].includes(node.type)) return null;
	const inner = node.type === "keyframes_statement" ? void 0 : child(node, "block");
	return {
		kind: "section",
		name: clip(node.text.split("{", 1)[0], 120),
		body: node,
		inner
	};
}
var RECOGNIZE = {
	python,
	javascript: script,
	typescript: script,
	tsx: script,
	json,
	html,
	css
};
function shapeOf(node, skip) {
	const hash = createHash("sha1");
	let size = 0;
	const walk = (item) => {
		if (item.id === skip || item.type.includes("comment")) return;
		if (item.childCount === 0) {
			size += 1;
			hash.update(`${item.type}\0${item.text}\0`);
			return;
		}
		hash.update(`(${item.type}\0`);
		for (const part of item.children) if (part) walk(part);
		hash.update(")");
	};
	walk(node);
	return {
		shape: hash.digest("hex"),
		size
	};
}
function callee(node) {
	const target = node.childForFieldName(node.type === "new_expression" ? "constructor" : "function");
	if (!target) return void 0;
	if (target.type === "identifier") return target.text;
	if (target.type === "attribute") return target.childForFieldName("attribute")?.text;
	if (target.type === "member_expression") return target.childForFieldName("property")?.text;
}
function callsIn(node) {
	const found = /* @__PURE__ */ new Set();
	for (const item of node.descendantsOfType([
		"call",
		"call_expression",
		"new_expression"
	])) {
		const name = item && callee(item);
		if (name && found.size < CALL_LIMIT) found.add(clip(name, 80));
	}
	return [...found];
}
var FLOW = /* @__PURE__ */ new Set([
	"if_statement",
	"elif_clause",
	"else_clause",
	"for_statement",
	"for_in_statement",
	"while_statement",
	"do_statement",
	"switch_statement",
	"switch_case",
	"switch_default",
	"try_statement",
	"except_clause",
	"catch_clause",
	"finally_clause",
	"with_statement",
	"match_statement",
	"case_clause",
	"function_definition",
	"class_definition",
	"function_declaration",
	"class_declaration",
	"method_definition"
]);
var ACTS = /* @__PURE__ */ new Set([
	"return_statement",
	"raise_statement",
	"throw_statement"
]);
var MAY_CALL = /* @__PURE__ */ new Set([
	"expression_statement",
	"lexical_declaration",
	"variable_declaration"
]);
/** The control flow, exits and calls of a definition, one source line each, indented by nesting. */
function outlineOf(node) {
	const lines = [];
	let more = 0;
	const walk = (item, depth) => {
		for (const part of named(item)) {
			const flow = FLOW.has(part.type);
			const act = ACTS.has(part.type) || MAY_CALL.has(part.type) && part.descendantsOfType([
				"call",
				"call_expression",
				"new_expression",
				"await"
			]).length > 0;
			if (flow || act) {
				if (lines.length < OUTLINE_LIMIT) lines.push(`${"  ".repeat(depth)}${firstLine(part)}`);
				else more += 1;
			}
			if (!act) walk(part, flow ? depth + 1 : depth);
		}
	};
	let inside = node;
	while (inside.type === "decorated_definition" || inside.type === "export_statement") {
		const next = inside.childForFieldName("definition") ?? inside.childForFieldName("declaration") ?? inside.childForFieldName("value");
		if (!next) break;
		inside = next;
	}
	walk(inside, 0);
	if (more) lines.push(`… ${more} more`);
	return lines;
}
function definitions(root, language) {
	const recognize = RECOGNIZE[language];
	const used = /* @__PURE__ */ new Map();
	const walk = (node, prefix, depth) => {
		const out = [];
		for (const item of named(node)) {
			const seen = recognize(item, depth);
			if (!seen) {
				out.push(...walk(item, prefix, depth));
				continue;
			}
			const stem = prefix + seen.name;
			const times = (used.get(stem) ?? 0) + 1;
			used.set(stem, times);
			const qual = times === 1 ? stem : `${stem}~${times}`;
			const callable = seen.kind === "function";
			out.push({
				kind: seen.kind,
				name: seen.name,
				qual,
				start: startLine(seen.body),
				end: endLine(seen.body),
				...shapeOf(seen.body, seen.nameId),
				calls: callable ? callsIn(seen.body) : [],
				outline: callable ? outlineOf(seen.body) : [],
				children: seen.inner ? walk(seen.inner, `${qual}.`, depth + 1) : []
			});
		}
		return out;
	};
	return walk(root, "", 0);
}
function imports(root, language) {
	const out = [];
	const add = (spec, node, names = []) => {
		if (spec) out.push({
			spec: clip(spec, 300),
			names,
			line: startLine(node)
		});
	};
	const all = (types) => root.descendantsOfType(types).filter((node) => node !== null);
	const plain = (node) => node.type === "aliased_import" ? node.childForFieldName("name")?.text ?? "" : node.text;
	if (language === "python") for (const node of all(["import_statement", "import_from_statement"])) {
		const from = node.childForFieldName("module_name");
		const names = node.childrenForFieldName("name").filter((item) => item !== null).map(plain);
		if (from) add(from.text, node, names);
		else for (const name of names) add(name, node);
	}
	else if (language === "javascript" || language === "typescript" || language === "tsx") for (const node of all([
		"import_statement",
		"export_statement",
		"call_expression"
	])) {
		if (node.type !== "call_expression") {
			const source = node.childForFieldName("source");
			if (source) add(bare(source.text), node);
			continue;
		}
		const target = node.childForFieldName("function");
		if (target?.type !== "import" && target?.text !== "require") continue;
		const list = node.childForFieldName("arguments");
		const first = list ? named(list)[0] : void 0;
		if (first?.type === "string") add(bare(first.text), node);
	}
	else if (language === "html") for (const node of all([
		"element",
		"script_element",
		"style_element"
	])) {
		const { tag, values } = attributes(node);
		add((tag === "script" ? values.get("src") : tag === "link" ? values.get("href") : "") ?? "", node);
	}
	else if (language === "css") for (const node of all(["import_statement"])) {
		const first = named(node)[0];
		if (first) add(bare(first.text.replace(/^url\(|\)$/g, "")), node);
	}
	return out;
}
// src/semantic/parse.ts
var GRAMMARS = {
	python: "tree-sitter-python/tree-sitter-python.wasm",
	javascript: "tree-sitter-javascript/tree-sitter-javascript.wasm",
	typescript: "tree-sitter-typescript/tree-sitter-typescript.wasm",
	tsx: "tree-sitter-typescript/tree-sitter-tsx.wasm",
	json: "tree-sitter-json/tree-sitter-json.wasm",
	html: "tree-sitter-html/tree-sitter-html.wasm",
	css: "tree-sitter-css/tree-sitter-css.wasm"
};
async function loadParser(modules) {
	const root = modules ?? fileURLToPath(new URL("../../node_modules", import.meta.url));
	const wasm = (path) => {
		const beside = fileURLToPath(new URL(`./${path.slice(path.lastIndexOf("/") + 1)}`, import.meta.url));
		return existsSync(beside) ? beside : join(root, path);
	};
	const { Parser, Language: Grammar } = modules ? await import(pathToFileURL(join(modules, "web-tree-sitter", "web-tree-sitter.js")).href) : await import("./web-tree-sitter-C3nag6bp.mjs");
	await Parser.init({ locateFile: () => wasm("web-tree-sitter/web-tree-sitter.wasm") });
	const parser = new Parser();
	const loaded = /* @__PURE__ */ new Map();
	return async (language, text, deadline) => {
		if (!Object.hasOwn(GRAMMARS, language)) return {
			ok: false,
			reason: "unsupported language"
		};
		const id = language;
		let grammar = loaded.get(id);
		if (!grammar) {
			grammar = await Grammar.load(wasm(GRAMMARS[id]));
			loaded.set(id, grammar);
		}
		parser.setLanguage(grammar);
		const tree = parser.parse(text, null, { progressCallback: () => Date.now() > deadline });
		if (!tree) {
			parser.reset();
			return {
				ok: false,
				reason: "time budget"
			};
		}
		try {
			if (tree.rootNode.hasError) return {
				ok: false,
				reason: "syntax error"
			};
			return {
				ok: true,
				defs: definitions(tree.rootNode, id),
				imports: imports(tree.rootNode, id)
			};
		} finally {
			tree.delete();
		}
	};
}
// src/semantic/worker.ts
var reasonFor = (error) => error instanceof RangeError ? "too deeply nested to analyze" : "the parser failed";
var symbols = (defs) => defs.map((def) => ({
	kind: def.kind,
	name: def.name,
	startLine: def.start,
	endLine: def.end,
	calls: def.calls,
	children: symbols(def.children)
}));
async function compare(request, parse, deadline, emit) {
	const loose = [];
	for (const file of request.files) {
		const raw = (reason) => emit({
			type: "file",
			path: file.path,
			mode: "raw",
			reason
		});
		if (Date.now() > deadline) {
			raw("time budget");
			continue;
		}
		try {
			const sides = [];
			let refused;
			for (const text of [file.baseText, file.headText]) {
				const parsed = text === null ? void 0 : await parse(file.language, text, deadline);
				if (parsed && !parsed.ok) refused ??= parsed.reason;
				sides.push(parsed?.ok ? parsed.defs : []);
			}
			if (refused) {
				raw(refused);
				continue;
			}
			const result = compareFile({
				path: file.path,
				oldPath: file.oldPath,
				pins: request.pins,
				hunks: file.hunks,
				base: sides[0],
				head: sides[1],
				summaryLines: request.summaryLines
			});
			loose.push(...result.loose);
			emit({
				type: "file",
				path: file.path,
				mode: "structural",
				units: result.units
			});
		} catch (error) {
			raw(reasonFor(error));
		}
	}
	for (const moved of crossMoves(loose)) emit({
		type: "moved",
		...moved
	});
}
async function index(request, parse, deadline, emit) {
	for (const file of request.files) {
		const raw = (reason) => emit({
			type: "index",
			path: file.path,
			status: "raw",
			reason
		});
		if (Date.now() > deadline) {
			raw("time budget");
			continue;
		}
		try {
			const parsed = await parse(file.language, file.text, deadline);
			if (parsed.ok) emit({
				type: "index",
				path: file.path,
				status: "ok",
				units: symbols(parsed.defs),
				imports: parsed.imports
			});
			else raw(parsed.reason);
		} catch (error) {
			raw(reasonFor(error));
		}
	}
}
async function main() {
	const chunks = [];
	for await (const chunk of process.stdin) chunks.push(chunk);
	const request = JSON.parse(Buffer.concat(chunks).toString("utf8"));
	const emit = (line) => process.stdout.write(`${JSON.stringify(line)}\n`);
	const deadline = Date.now() + request.budgetMs;
	const parse = await loadParser(request.modules);
	if (request.op === "compare") await compare(request, parse, deadline, emit);
	else if (request.op === "index") await index(request, parse, deadline, emit);
	else throw new Error("unknown op");
	emit({ type: "done" });
}
main().catch((error) => {
	process.stderr.write(`${error instanceof Error ? error.message : error}\n`);
	process.exitCode = 1;
});
export {};
