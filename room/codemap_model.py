"""The Code map v2 wire model (G64 S1): stable ids and the one validator both the server and the page tests hold a graph to.

    file_id(path) / group_id(path) / symbol_id(path, qual) / endpoint_id(method, pattern, path, handler) / part_id(name)
    validate(doc) -> [problem]            [] is a well-formed schema-2 document

An id encodes a kind and a semantic key, never an array position, so a flow's stored edge ids survive any reorder. The
validator is the shared contract: the backend test runs it on a built graph and the renderer test on the shared fixture
(web/tests/fixtures/codemap_v2.json). It names the first problems and never repeats entity text.
"""
import posixpath

SCHEMA = 2
KINDS = frozenset(("project", "subsystem", "group", "file", "symbol", "endpoint", "external"))
EDGE_KINDS = frozenset(("imports", "declares", "http", "sse", "event", "approval", "process"))
STATUSES = frozenset(("present", "missing", "deleted", "unparsed", "unsupported"))
PROVENANCE = frozenset(("maintained", "observed", "inferred"))
CERTAINTY = frozenset(("exact", "inferred", "maintained"))
LIMIT = 40


def file_id(path):
    return f"file:{path}"


def group_id(path):
    return f"group:{path}"


def symbol_id(path, qual):
    return f"symbol:{path}:{qual}"


def endpoint_id(method, pattern, path, handler):
    return f"endpoint:{method}:{pattern}:{path}:{handler}"


def part_id(name):
    return f"part:{name}"


def edge_id(kind, source, target):
    return f"edge:{kind}:{source}>{target}"


def _location_problem(loc):
    if not isinstance(loc, dict) or not isinstance(loc.get("path"), str):
        return "a location has no path"
    path = loc["path"]
    if path.startswith(("/", "\\")) or ":" in path[:3] or ".." in path.split("/") or "\\" in path or posixpath.normpath(path) != path:
        return "a location path is not a project-relative POSIX path"
    for key in ("line", "endLine"):
        if key in loc and not (isinstance(loc[key], int) and not isinstance(loc[key], bool) and loc[key] >= 1):
            return f"a location {key} is not a positive integer"
    return None


def validate(doc):
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return [f"schema is not {SCHEMA}"]
    problems = []
    for key in ("project", "snapshot", "coverage", "entities", "edges", "flows", "issues"):
        if key not in doc:
            problems.append(f"missing {key}")
    if problems:
        return problems
    ents = {}
    for e in doc["entities"]:
        if e.get("id") in ents:
            problems.append(f"duplicate entity id {e.get('id')!r}"[:120])
        ents[e.get("id")] = e
        if e.get("kind") not in KINDS:
            problems.append(f"entity kind {e.get('kind')!r} is unknown"[:120])
        if e.get("status") not in STATUSES or e.get("provenance") not in PROVENANCE:
            problems.append("an entity has an unknown status or provenance")
        if "location" in e and (bad := _location_problem(e["location"])):
            problems.append(bad)
        if e.get("kind") == "file" and "location" not in e:
            problems.append("a file entity has no location")
    roots = [e for e in ents.values() if e.get("parent") is None]
    if len(roots) != 1 or roots[0].get("kind") != "project":
        problems.append("the hierarchy needs exactly one project root")
    for e in ents.values():
        seen, cur = set(), e
        while cur.get("parent") is not None:
            if cur["id"] in seen or cur["parent"] not in ents:
                problems.append("an entity has a cyclic or dangling parent")
                break
            seen.add(cur["id"])
            cur = ents[cur["parent"]]
    edges = {}
    for e in doc["edges"]:
        edges[e.get("id")] = e
        if e.get("kind") not in EDGE_KINDS or e.get("provenance") not in PROVENANCE:
            problems.append("an edge has an unknown kind or provenance")
        if e.get("source") not in ents or e.get("target") not in ents:
            problems.append("an edge names an entity that does not exist")
        if not isinstance(e.get("evidence"), list):
            problems.append("an edge has no evidence list")
        for ev in e.get("evidence") or ():
            if ev.get("certainty") not in CERTAINTY or ("location" in ev and _location_problem(ev["location"])):
                problems.append("an edge carries malformed evidence")
    if len(edges) != len(doc["edges"]):
        problems.append("duplicate edge ids")
    for f in doc["flows"]:
        for step in f.get("steps", ()):
            if not step.get("unresolved") and step.get("edge") not in edges:
                problems.append(f"flow {f.get('id')!r} names an edge that does not exist"[:120])
    return problems[:LIMIT]
