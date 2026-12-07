"""The Code map v2 graph (G64 S1): one project's structure, observed connections and maintained flows, as the schema-2 document.

    graph(repo, arc, profile) -> the document, coalesced per project and falling back to the last good one on failure
    build(repo, arc, profile)  -> one fresh collection (no cache)
    profile_for(repo) -> "tsar" | "generic"          repo_key(repo, arc) -> the opaque project key

The server serves this at /api/codemap. It owns arc, repo and profile and passes them in; nothing here reads a request. Concurrent callers for one project share one
in-flight build; a failed build releases the slot and the last good document comes back marked stale with the error, or
CodemapError when there is none. Nothing is polled or persisted.
"""
import datetime
import fnmatch
import hashlib
import json
import pathlib
import threading
import time

from . import codemap_model as model
from . import codemap_parts, codemap_scan as scan, config, resolve

EXTRACTOR_VERSION = "1"
GRAPH_BYTES = 8 << 20
PER_EDGE_EVIDENCE = 5
ISSUES_MAX = 200


class CodemapError(Exception):
    pass


def repo_key(repo, arc):
    return hashlib.sha256(f"{arc}\0{resolve.real(str(repo))}".encode()).hexdigest()[:16]


def profile_for(repo):
    """The maintained TSaR annotations apply to the tsar room's own checkout only. The room's identity and its configured
    project root decide, never the installed app root (config.REPO), which after an install is not the checkout."""
    return "tsar" if config.PROJECT == "tsar" and resolve.real(str(repo)) == resolve.real(str(config.PROJECT_DIR)) else "generic"


def _loc(path, line=None):
    return {"path": path, **({"line": line} if line else {})}


def _claims(glob, path):
    """A trailing /* claims the whole directory below it; a * anywhere else stays inside one path segment."""
    return fnmatch.fnmatchcase(path, glob) and (glob.endswith("/*") or glob.count("/") == path.count("/"))


class _Build:
    def __init__(self, repo, arc, profile):
        self.repo, self.arc, self.profile = pathlib.Path(repo), arc, profile
        self.ents, self.edges, self.issues = {}, {}, []
        self.cov = {"parsed": 0, "fileOnly": 0, "parsedBytes": 0, "symbols": 0, "endpoints": 0, "unresolvedImports": 0,
                    "unresolvedCalls": 0, "skipped": {}, "extractors": []}
        self.fingerprint = hashlib.sha256(f"{model.SCHEMA}|{EXTRACTOR_VERSION}|{profile}".encode())
        self.stats, self.seen, self.root = {}, {}, None

    def issue(self, code, severity, message, entity=None, location=None):
        if len(self.issues) < ISSUES_MAX:
            self.issues.append({"code": code, "severity": severity, "message": message, **({"entity": entity} if entity else {}),
                                **({"location": location} if location else {})})

    def entity(self, eid, kind, label, parent, **extra):
        self.ents[eid] = {"id": eid, "kind": kind, "label": label, "parent": parent, "status": extra.pop("status", "present"),
                          "provenance": extra.pop("provenance", "observed"), **extra}

    def edge(self, kind, source, target, label, provenance, evidence):
        eid = model.edge_id(kind, source, target)
        cur = self.edges.setdefault(eid, {"id": eid, "source": source, "target": target, "kind": kind, "label": label,
                                          "provenance": provenance, "evidence": []})
        if len(cur["evidence"]) < PER_EDGE_EVIDENCE and evidence not in cur["evidence"]:
            cur["evidence"].append(evidence)
        return eid

    # ---- hierarchy ----
    def groups_for(self, path, root):
        parent = root
        for i, name in enumerate(path.split("/")[:-1]):
            gid = model.group_id("/".join(path.split("/")[:i + 1]))
            if gid not in self.ents:
                self.entity(gid, "group", name, parent, location=_loc("/".join(path.split("/")[:i + 1])))
            parent = gid
        return parent

    def claim(self, path):
        for pid, _, _, globs in codemap_parts.PARTS:
            if any(_claims(g, path) for g in globs):
                return pid
        return None

    # ---- collection ----
    def run(self):
        inv = scan.inventory(self.repo)
        if inv["errors"] and not inv["files"]:
            raise CodemapError("the repository could not be listed: " + "; ".join(inv["errors"])[:300])
        for msg in inv["errors"]:
            self.issue("inventory-partial", "warning", msg[:300])
        self.fingerprint.update(f"head|{inv['head']}".encode())
        known = {f["path"] for f in inv["files"]}
        root = self.root = f"project:{repo_key(self.repo, self.arc)}"
        self.entity(root, "project", self.arc, None, provenance="maintained")
        if self.profile == "tsar":
            for pid, label, summary, _ in codemap_parts.PARTS:
                self.entity(model.part_id(pid), "subsystem", label, root, summary=summary, provenance="maintained")
        parsed_files, routes, calls, deadline = [], [], [], time.monotonic() + scan.BUDGET_S
        for f in inv["files"]:
            path = f["path"]
            pid = self.claim(path) if self.profile == "tsar" else None
            parent = model.part_id(pid) if pid else self.groups_for(path, root)
            extra = {"git": {"status": f["mark"]}} if f["mark"] else {}
            status, facts, budget_skipped = "unsupported", None, False
            if f["lang"]:
                status = "unparsed"
                if self.cov["parsedBytes"] + f["bytes"] > scan.BUILD_BYTES:
                    self.cov["skipped"]["byte-budget"] = self.cov["skipped"].get("byte-budget", 0) + 1
                    budget_skipped = True
                elif time.monotonic() > deadline:
                    self.cov["skipped"]["time-budget"] = self.cov["skipped"].get("time-budget", 0) + 1
                    budget_skipped = True
                else:
                    facts = self.parse(f, known, routes, calls)
                    status = "present" if facts is not None else "unparsed"
            if not budget_skipped:                          # a budget-skipped file is counted once, under skipped
                self.cov["parsed" if facts is not None else "fileOnly"] += 1
            self.entity(model.file_id(path), "file", path.split("/")[-1], parent, location=_loc(path), status=status, **extra)
            if facts:
                parsed_files.append((path, facts))
            self.fingerprint.update(f"{path}|{f['bytes']}|{f['mark']}|{f.get('sha', '')}".encode())
        for path in inv["missing"]:
            pid = self.claim(path) if self.profile == "tsar" else None
            self.entity(model.file_id(path), "file", path.split("/")[-1], model.part_id(pid) if pid else self.groups_for(path, root),
                        location=_loc(path), status="missing")
            self.fingerprint.update(f"{path}|missing".encode())
        self.cov["missing"] = len(inv["missing"])
        for reason, n in inv["skipped"].items():
            self.cov["skipped"][reason] = self.cov["skipped"].get(reason, 0) + n
        self.cov["candidates"] = inv["candidates"]
        self.imports(parsed_files)
        endpoints = self.endpoints(routes)
        self.calls(calls, endpoints)
        if self.profile == "tsar":
            self.maintained()
        self.stats = {"head": inv["head"], "dirty": inv["dirty"]}

    def parse(self, f, known, routes, calls):
        path, lang = f["path"], f["lang"]
        stamp = _stamp(self.repo / path)                    # before the read, so a write in between shows as a change
        try:
            raw = (self.repo / path).read_bytes()
        except OSError:
            self.issue("read-failed", "warning", "the file could not be read", model.file_id(path), _loc(path))
            return None
        f["sha"] = hashlib.sha256(raw).hexdigest()[:12]
        self.seen[path] = stamp
        text = raw.decode("utf-8", "replace")
        try:
            facts = {"python": scan.py_facts, "js": scan.js_facts, "html": scan.markup_facts, "css": scan.markup_facts}[lang](path, text, known)
            if lang == "python" and "/tests/" not in "/" + path and ("def do_GET" in text or "def do_POST" in text):
                routes.extend((path, *r) for r in scan.py_routes(text))
            if lang == "js":
                calls.extend((path, *c) for c in scan.js_calls(text))
        except (SyntaxError, ValueError, RecursionError):
            self.issue("parse-error", "warning", f"{lang} syntax the extractor could not read", model.file_id(path), _loc(path))
            return None
        if lang not in self.cov["extractors"]:
            self.cov["extractors"].append(lang)
        self.cov["parsedBytes"] += len(raw)
        if lang == "python" and "/tests/" not in "/" + path:
            for qual, kind, line, end in facts["defs"]:
                sid = model.symbol_id(path, qual)
                if sid not in self.ents:                    # a repeated def (overload, import fallback) is one symbol
                    self.cov["symbols"] += 1
                self.entity(sid, "symbol", qual, model.file_id(path), location={"path": path, "line": line, "endLine": end})
        return facts

    def imports(self, parsed):
        for path, facts in parsed:
            src = model.file_id(path)
            for spec, target, line, family in facts["imports"]:
                if target and target != path:
                    self.edge("imports", src, model.file_id(target), "imports", "observed", {"extractor": f"{path.rsplit('.', 1)[-1]}-imports/1", "location": _loc(path, line), "certainty": "exact"})
                elif family == "unresolved" or (family == "internal" and not target):
                    self.cov["unresolvedImports"] += 1
                elif family == "external":
                    name = spec.split(".")[0].lstrip("./@") or spec
                    eid = f"external:{name}"
                    if eid not in self.ents and name.isidentifier():
                        self.entity(eid, "external", name, self.root, provenance="observed")
                    if eid in self.ents:
                        self.edge("imports", src, eid, "imports", "observed", {"extractor": f"{path.rsplit('.', 1)[-1]}-imports/1", "location": _loc(path, line), "certainty": "exact"})

    def endpoints(self, routes):
        out = {}
        for path, method, pattern, kind, handler, line in routes:
            eid = model.endpoint_id(method, pattern, path, handler)
            if eid in self.ents:
                eid = f"{eid}#{line}"
            self.entity(eid, "endpoint", f"{method} {pattern}{'*' if kind == 'prefix' else ''}", model.file_id(path),
                        location=_loc(path, line))
            out[eid] = (method, pattern, kind)
            self.cov["endpoints"] += 1
        return out

    def calls(self, calls, endpoints):
        for path, method, url, line, sse in calls:
            slot = "{}" in url
            hits = [(eid, kind) for eid, (m, pat, kind) in endpoints.items()
                    if m in (method, "ANY") and (url == pat if kind == "exact" else url.startswith(pat))]
            if not hits:
                self.cov["unresolvedCalls"] += 1
                continue
            for eid, kind in hits:
                certainty = "exact" if (kind == "exact" and not slot) else "inferred"
                self.edge("sse" if sse else "http", model.file_id(path), eid, "calls", "observed" if certainty == "exact" else "inferred",
                          {"extractor": "js-calls/1", "location": _loc(path, line), "certainty": certainty})

    def maintained(self):
        for pid, *_ in codemap_parts.PARTS:
            if not any(e["parent"] == model.part_id(pid) for e in self.ents.values()):
                self.issue("part-empty", "warning", f"maintained part {pid} claims no file", model.part_id(pid))
        for src, dst, kind, label, where in codemap_parts.EDGES:
            if model.file_id(where) not in self.ents or self.ents[model.file_id(where)]["status"] == "missing":
                self.issue("annotation-missing-path", "warning", f"maintained edge {src} to {dst} cites {where}, which is not in the project", model.part_id(src))
            self.edge(kind, model.part_id(src), model.part_id(dst), label, "maintained", {"extractor": "maintained", "location": _loc(where), "certainty": "maintained"})

    def flows(self):
        out = []
        for fid, label, summary, steps in codemap_parts.FLOWS if self.profile == "tsar" else ():
            built = []
            for src, dst, kind, note in steps:
                eid = model.edge_id(kind, model.part_id(src), model.part_id(dst))
                step = {"source": model.part_id(src), "target": model.part_id(dst), "note": note}
                if eid in self.edges:
                    step["edge"] = eid
                else:
                    step["unresolved"] = True
                    self.issue("flow-unresolved", "warning", f"flow {fid} has a step with no matching edge", model.part_id(src))
                built.append(step)
            out.append({"id": f"flow:{fid}", "label": label, "summary": summary, "provenance": "maintained", "steps": built})
        return out


def build(repo, arc, profile):
    b = _Build(repo, arc, profile)
    b.run()
    flows = b.flows()
    inconsistent = sum(1 for path, stamp in b.seen.items() if _stamp(b.repo / path) != stamp)
    skipped = b.cov["skipped"]
    complete = not (skipped.get("time-budget") or skipped.get("byte-budget") or skipped.get("candidate-budget")
                    or any(i["code"] == "inventory-partial" for i in b.issues))
    cov = {**b.cov, "included": b.cov["parsed"] + b.cov["fileOnly"]}
    doc = {"schema": model.SCHEMA,
           "project": {"arc": arc, "label": arc, "repoKey": repo_key(repo, arc), "profile": profile},
           "snapshot": {"id": b.fingerprint.hexdigest()[:16], "head": b.stats["head"], "dirty": b.stats["dirty"],
                        "builtAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "extractorVersion": EXTRACTOR_VERSION, "consistent": inconsistent == 0, "complete": complete, "state": "fresh"},
           "coverage": cov, "entities": list(b.ents.values()), "edges": list(b.edges.values()), "flows": flows, "issues": b.issues}
    if inconsistent:
        doc["issues"].append({"code": "changed-during-read", "severity": "warning", "message": f"{inconsistent} files changed while the map was built; refresh to retry"})
    return _bounded(doc)


def _stamp(path):
    try:
        st = path.stat()
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _bounded(doc):
    if len(json.dumps(doc, separators=(",", ":"))) <= GRAPH_BYTES:
        return doc
    syms = {e["id"] for e in doc["entities"] if e["kind"] == "symbol"}
    doc["entities"] = [e for e in doc["entities"] if e["id"] not in syms]
    doc["coverage"]["omitted"] = {"symbols": len(syms), "reason": "graph-size-budget"}
    doc["snapshot"]["complete"] = False
    doc["issues"].append({"code": "graph-size-budget", "severity": "warning", "message": f"{len(syms)} symbols omitted: the graph passed {GRAPH_BYTES >> 20} MiB"})
    return doc


_lock = threading.Lock()
_inflight, _last = {}, {}


def graph(repo, arc, profile):
    key = (resolve.real(str(repo)), arc, profile, EXTRACTOR_VERSION)
    with _lock:
        slot = _inflight.get(key)
        owner = slot is None
        if owner:
            slot = _inflight[key] = {"done": threading.Event(), "doc": None, "error": None}
    if not owner:
        slot["done"].wait()
        return _settle(key, slot)
    try:
        slot["doc"] = build(repo, arc, profile)
        with _lock:
            _last[key] = slot["doc"]
    except Exception as e:                                  # a failed build must release the slot and answer its followers
        slot["error"] = e
    finally:
        with _lock:
            _inflight.pop(key, None)
        slot["done"].set()
    return _settle(key, slot)


def _settle(key, slot):
    if slot["error"] is None:
        return slot["doc"]
    with _lock:
        last = _last.get(key)
    if last is None:
        raise CodemapError(str(slot["error"])[:300] or type(slot["error"]).__name__)
    err = {"code": "refresh-failed", "message": str(slot["error"])[:300] or type(slot["error"]).__name__,
           "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return {**last, "snapshot": {**last["snapshot"], "state": "stale", "complete": False}, "error": err}
