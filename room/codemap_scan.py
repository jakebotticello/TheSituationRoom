"""The Code map v2's collector (G64 S1): which files a project has, and what each one declares, read without running any of it.

    inventory(repo, deadline=None) -> {"files": [{"path", "mark", "bytes", "lang"}], "skipped": {reason: n}, "missing": [path],
                                       "head", "dirty", "errors": [str]}
    py_facts(rel, text, files) / js_facts(rel, text, files) / markup_facts(rel, text, files) -> {"imports", "defs", ...}
    py_routes(text) / js_calls(text) -> the literal HTTP routes a handler declares and the literal calls a page makes

Read-only: git lists the paths (tracked plus untracked-not-ignored, deletions kept as tombstones), `ast` and bounded regexes read
the text, nothing is imported or executed. Every candidate path ends in exactly one disposition: collected, missing or skipped
for a named reason (credential, escaping link, vendor, binary, over a size or count or time budget). A credential path is
counted and never named. Source text, docstrings and comments never leave this module: only paths, qualified names and lines.
"""
import ast
import os
import pathlib
import posixpath
import re
import sys
import time

from . import files as roomfiles
from . import projectmap, resolve

CANDIDATES_MAX = 10_000
FILE_BYTES = 1 << 20
BUILD_BYTES = 32 << 20
BUDGET_S = 40.0                    # each of the inventory and parse windows; a full build of this repo measured 18.8 s (parse about 17.8)
DEFS_PER_FILE = 300
SKIP_DIRS = frozenset((".git", "_scratch", "trash", "node_modules", "__pycache__", ".venv", "dist", "build"))
VENDOR_DIRS = frozenset(("vendor", "xterm"))
BINARY_EXT = frozenset((".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".ttf", ".otf", ".woff", ".woff2", ".pdf", ".zip", ".exe",
                        ".dll", ".pyc", ".db", ".sqlite", ".mp3", ".mp4", ".wav", ".bin", ".gz", ".7z"))
LANG = {".py": "python", ".js": "js", ".mjs": "js", ".html": "html", ".css": "css"}
STDLIB = frozenset(sys.stdlib_module_names)

JS_IMPORT = re.compile(r"""\bimport\s+(?:[^'"();]*?\s+from\s+)?["']([^"'\n]+)["']|\bexport\s+(?:\*|\{[^}]*\})\s*(?:as\s+\w+\s*)?from\s*["']([^"'\n]+)["']|\bimport\(\s*["']([^"'\n]+)["']\s*\)""")
JS_CALL = re.compile(r"""\b(api\.(?:getPrivate|get|post|put|delete)|fetch|EventSource)\(\s*([`'"])(/[^`'"\n]*)\2""")
JS_METHOD = re.compile(r"""method\s*:\s*["'](\w+)["']""")
MARKUP_REF = re.compile(r"""<(?:script|link)\b[^>]*?\b(?:src|href)\s*=\s*["']([^"'#?]+)["']|@import\s+(?:url\()?["']([^"')]+)["']""", re.I)


def _line(text, pos):
    return text.count("\n", 0, pos) + 1


# ---- inventory ----

def _disposition(root, rel, mark, root_real, secrets):
    """('skip', reason) | ('missing',) | ('ok', bytes) for one candidate path. root_real and secrets are the project's canonical
    root and the secret-folder tuple, read once per inventory: both are the same for every file, and rebuilding them per file
    cost about 12 s of this repo's 13.5 s inventory."""
    parts = rel.split("/")
    if SKIP_DIRS.intersection(parts):
        return ("skip", "excluded-directory")
    if roomfiles._sensitive(rel):
        return ("skip", "credential")
    if VENDOR_DIRS.intersection(parts[:-1]):
        return ("skip", "vendor")
    if os.path.splitext(rel)[1].lower() in BINARY_EXT:
        return ("skip", "binary")
    target = root / rel
    if "D" in mark or not os.path.lexists(target):
        return ("missing",)
    real = resolve.real(str(target))
    if not resolve.inside(real, root_real):
        return ("skip", "escaping-link")
    if any(resolve.inside(real, secret) for secret in secrets):
        return ("skip", "credential")
    try:
        size = target.stat().st_size
    except OSError:
        return ("missing",)
    return ("skip", "file-size") if size > FILE_BYTES else ("ok", size)


def inventory(repo, deadline=None):
    root = pathlib.Path(repo)
    git = projectmap._Git(root, deadline or time.monotonic() + BUDGET_S)
    listing = projectmap._tree(git)
    out = {"files": [], "skipped": {}, "missing": [], "errors": list(listing["errors"]), "head": None, "dirty": bool(listing["changed"]),
           "candidates": len(listing["files"])}
    if out["errors"] and not listing["files"]:
        return out
    try:
        out["head"] = git("rev-parse", "HEAD").strip() or None
    except projectmap.GitError:
        out["head"] = None
    root_real, secrets = resolve.real(str(root)), resolve.secret_roots()
    limit = time.monotonic() + BUDGET_S
    for i, item in enumerate(listing["files"]):
        rel, mark = item["path"], item["mark"]
        if i >= CANDIDATES_MAX:
            out["skipped"]["candidate-budget"] = out["skipped"].get("candidate-budget", 0) + 1
            continue
        if time.monotonic() > max(limit, git.deadline):
            out["skipped"]["time-budget"] = out["skipped"].get("time-budget", 0) + 1
            continue
        got = _disposition(root, rel, mark, root_real, secrets)
        if got[0] == "skip":
            out["skipped"][got[1]] = out["skipped"].get(got[1], 0) + 1
        elif got[0] == "missing":
            out["missing"].append(rel)
        else:
            out["files"].append({"path": rel, "mark": mark, "bytes": got[1], "lang": LANG.get(os.path.splitext(rel)[1].lower())})
    return out


# ---- python ----

def _module_file(parts, known):
    base = "/".join(parts)
    for cand in (f"{base}.py", f"{base}/__init__.py"):
        if cand in known:
            return cand
    return None


def _py_target(module, level, rel, name, known):
    """The repo file one imported name lands on, or None. Relative levels climb from the importing file's package."""
    pkg = rel.split("/")[:-1][:len(rel.split("/")) - level] if level else []
    base = pkg + (module.split(".") if module else [])
    return (name and _module_file(base + [name], known)) or _module_file(base, known)


def _classify_import(module, level, known_top):
    if level or module.split(".")[0] in known_top:
        return "internal"
    return "stdlib" if module.split(".")[0] in STDLIB else "external"


def _statements(node):
    """Every statement under a node, without descending into expressions (imports are statements, and most of a tree is not)."""
    stack = [node]
    while stack:
        cur = stack.pop()
        for field in ("body", "orelse", "finalbody", "handlers", "cases"):
            for child in getattr(cur, field, ()):
                yield child
                stack.append(child)


def py_facts(rel, text, known):
    """Imports (spec, resolved path | None, line, family) and qualified defs (qual, kind, line, endLine) of one Python file."""
    tree = ast.parse(text)
    known_top = {p.split("/")[0].removesuffix(".py") for p in known}
    imports = []
    for node in _statements(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                fam = _classify_import(alias.name, 0, known_top)
                imports.append((alias.name, _py_target(alias.name, 0, rel, None, known) if fam == "internal" else None, node.lineno, fam))
        elif isinstance(node, ast.ImportFrom):
            mod, fam = node.module or "", _classify_import(node.module or "", node.level, known_top)
            for alias in node.names:
                spec = ("." * node.level) + mod + ("." + alias.name if mod else alias.name)
                imports.append((spec if alias.name != "*" else ("." * node.level) + mod,
                                _py_target(mod, node.level, rel, alias.name, known) if fam == "internal" else None, node.lineno, fam))
    defs = []

    def walk(body, prefix):
        for node in body:
            if len(defs) >= DEFS_PER_FILE:
                return
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = prefix + node.name
                kind = "class" if isinstance(node, ast.ClassDef) else ("method" if prefix else "function")
                defs.append((qual, kind, node.lineno, node.end_lineno or node.lineno))
                if isinstance(node, ast.ClassDef):
                    walk(node.body, qual + ".")
    walk(tree.body, "")
    return {"imports": imports, "defs": defs}


class _Routes(ast.NodeVisitor):
    def __init__(self):
        self.found, self.stack = [], []

    def _path(self, node):
        return (isinstance(node, ast.Name) and node.id == "path") or (isinstance(node, ast.Attribute) and node.attr == "path")

    def _scope(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()
    visit_ClassDef = visit_FunctionDef = visit_AsyncFunctionDef = _scope

    def _add(self, strings, kind, line):
        handler = ".".join(self.stack)
        method = {"do_GET": "GET", "do_POST": "POST"}.get(self.stack[-1] if self.stack else "", "ANY")
        for s in strings:
            if isinstance(s, str) and s.startswith("/"):
                self.found.append((method, s, kind, handler, line))

    def visit_Compare(self, node):
        if self._path(node.left) and len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.In)):
            comp = node.comparators[0]
            items = comp.elts if isinstance(comp, (ast.Tuple, ast.List, ast.Set)) else [comp]
            self._add([i.value for i in items if isinstance(i, ast.Constant)], "exact", node.lineno)
        self.generic_visit(node)

    def visit_Call(self, node):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "startswith" and self._path(f.value) and node.args:
            arg = node.args[0]
            items = arg.elts if isinstance(arg, ast.Tuple) else [arg]
            self._add([i.value for i in items if isinstance(i, ast.Constant)], "prefix", node.lineno)
        self.generic_visit(node)


def py_routes(text):
    """[(method, pattern, 'exact' | 'prefix', handler qualified name, line)] for literal `path == "/x"`, `path in (...)` and
    `path.startswith(...)` branches. Dynamic dispatch is not guessed."""
    v = _Routes()
    v.visit(ast.parse(text))
    return v.found


# ---- browser ----

def _resolve_ref(ref, rel, known):
    if ref.startswith(("http:", "https:", "data:", "//", "node:")):
        return None, "external"
    path = posixpath.normpath(ref.lstrip("/")) if ref.startswith("/") else posixpath.normpath(posixpath.join(posixpath.dirname(rel), ref))
    if not (ref.startswith(("/", "./", "../"))):
        return None, "external"
    for cand in (path, path + ".js", path + "/index.js"):
        if cand in known:
            return cand, "internal"
    return None, "unresolved"


def js_facts(rel, text, known):
    imports = []
    for m in JS_IMPORT.finditer(text):
        spec = next(g for g in m.groups() if g)
        target, fam = _resolve_ref(spec, rel, known)
        imports.append((spec, target, _line(text, m.start()), fam))
    return {"imports": imports, "defs": []}


def markup_facts(rel, text, known):
    imports = []
    for m in MARKUP_REF.finditer(text):
        spec = m.group(1) or m.group(2)
        target, fam = _resolve_ref(spec, rel, known)
        imports.append((spec, target, _line(text, m.start()), fam))
    return {"imports": imports, "defs": []}


def js_calls(text):
    """[(method, path pattern, line, sse)] for literal api.get/getPrivate/post, fetch and EventSource calls. A template slot
    becomes `{}`; the query string is dropped."""
    out = []
    for m in JS_CALL.finditer(text):
        callee, url = m.group(1), m.group(3).split("?")[0]
        url = re.sub(r"\$\{[^}]*\}", "{}", url)
        if callee == "EventSource":
            method = "GET"
        elif callee.startswith("api."):
            method = "POST" if callee.endswith(("post", "put")) else ("DELETE" if callee.endswith("delete") else "GET")
        else:
            opt = JS_METHOD.search(text, m.end(), m.end() + 160)
            method = opt.group(1).upper() if opt else "GET"
        out.append((method, url, _line(text, m.start()), callee == "EventSource"))
    return out
