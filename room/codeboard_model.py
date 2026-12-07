"""The Code Map board contract (P52-1): one type table, one validator, the pure edit ops and the call table.

    check(name, value) -> [problem]               [] means `value` is a well-formed `name` from DEFS
    read_board(value) -> value                    a BoardDocument, or CodeboardError naming what is wrong
    apply(document, ops) -> (document, changed)   a new document; a refused op raises and changes nothing
    copy_block(block, new_id) -> block            fresh ids, the refs inside the copy following them
    source_refs(document) -> [{owner, path, ref, pin}]   every source reference with the pin it resolves to
    dispatch(handlers, ctx, call, args) -> result | error body

DEFS is a JSON Schema subset. codeboard/src/contracts/generate.py writes it out as schema.json and types.ts, and
codeboard/src/contracts/model.ts reads that schema by the same rules, so a problem has the same words in both.
Beyond JSON Schema, these keys carry the board's own rules:

    x-document    checked as a whole board: ids unique across it, refs and pins resolved
    x-scope       an x-ref resolves among the x-ids of the nearest such node (a block, a lens)
    x-id, x-ref   this string declares, or names, an id of that kind
    x-links       every ](cb:ID) link in this text names an anchor
    x-source      a source reference: ref.pin, else the nearest enclosing `pins` holding its side
    x-lensFields  an operation's fields belong to its table
    x-oneKey      exactly one of these keys
    x-order       the second number is not below the first
    x-acyclic     the items' parent chain never loops
"""
import copy
import json
import re
from typing import NamedTuple

SCHEMA = 1
LIMIT = 40
LINK = re.compile(r"\]\(cb:([^)\s]*)\)")


def _ref(name, **notes):
    return {"$ref": f"#/$defs/{name}", **notes}


def _own(kind):
    return _ref("Id", **{"x-id": kind})


def _to(kind):
    return _ref("Id", **{"x-ref": kind})


def _list(items, **notes):
    return {"type": "array", "items": items, **notes}


def _enum(*values):
    return {"type": "string", "enum": list(values)}


def _const(value):
    return {"type": "integer" if isinstance(value, int) else "string", "const": value}


def _obj(required, optional=None, **notes):
    return {"type": "object", "properties": {**required, **(optional or {})}, "required": list(required),
            "additionalProperties": False, **notes}


STR = {"type": "string"}
NAME = {"type": "string", "minLength": 1}
BOOL = {"type": "boolean"}
LINE = {"type": "integer", "minimum": 1}
COUNT = {"type": "integer", "minimum": 0}
ANY_OBJECT = {"type": "object"}
ID, SHA, EVENT, PATH = _ref("Id"), _ref("Sha"), _ref("EventId"), _ref("Path")
REV, PINS, SOURCE, ACTOR = _ref("Rev"), _ref("Pins"), _ref("SourceRef"), _ref("Actor")
SOURCES = _list(SOURCE)
FILE_STATUS = _enum("added", "deleted", "modified", "renamed", "untracked")   # what a diff did to a file

DEFS = {
    "Id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", "title": "id"},
    "Sha": {"type": "string", "pattern": "^[0-9a-f]{40}$", "title": "commit sha"},
    "Sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$", "title": "sha256"},
    "EventId": {"type": "string", "pattern": "^room:[0-9]+$", "title": "room event id"},
    "Path": {"type": "string", "format": "repo-path"},
    # Source identity
    "Rev": _obj({"repo": NAME}, {"commit": SHA, "snapshot": ID}, **{"x-oneKey": ["commit", "snapshot"]}),
    "Pins": _obj({}, {"base": REV, "head": REV}),
    "Quote": _obj({"first": STR, "last": STR}),
    # A quote a client sends is its assertion; only a receipt's quotes are source evidence.
    "SourceRef": _obj({"path": PATH, "side": _enum("base", "head"), "startLine": LINE, "endLine": LINE},
                      {"pin": REV, "quote": _ref("Quote")},
                      **{"x-source": True, "x-order": ["startLine", "endLine"]}),
    "Change": _enum("added", "removed", "moved", "changed", "unchanged"),
    "Provenance": _enum("authored", "discovered"),
    "Anchor": _obj({"id": _own("anchor"), "ref": SOURCE}),
}


def _block(name, kind, required, optional=None, **notes):
    DEFS[name] = _obj({"id": _own("block"), "kind": _const(kind), **required}, {"pins": PINS, **(optional or {})},
                      **{"x-scope": True, **notes})
    return kind, name


def _tagged(name, key, variants):
    """A union told apart by `key`; `variants` is {tag: def name}."""
    refs = {tag: f"#/$defs/{target}" for tag, target in variants.items()}
    DEFS[name] = {"oneOf": [{"$ref": ref} for ref in refs.values()],
                  "discriminator": {"propertyName": key, "mapping": refs}}


def _variants(name, key, rows):
    """_tagged over inline variants: {tag: (required, optional)}, each stored as <name><Tag>."""
    names = {}
    for tag, (required, optional) in rows.items():
        names[tag] = name + "".join(part.title() for part in tag.split("_"))
        DEFS[names[tag]] = _obj({key: _const(tag), **required}, optional)
    _tagged(name, key, names)


def _subunit(name, kind, required, optional=None):
    DEFS[name] = _obj({"id": _own(kind), **required}, optional)
    return _ref(name)


_participant = _subunit("Participant", "participant", {"label": NAME})
_step = _subunit("SequenceStep", "step",
                 {"from": _to("participant"), "to": _to("participant"),
                  "type": _enum("call", "return", "async", "note"), "label": NAME},
                 {"refs": SOURCES, "pins": PINS})
_node = _subunit("FlowNode", "node", {"label": NAME, "type": _enum("start", "step", "decision", "end")},
                 {"refs": SOURCES, "pins": PINS})
_edge = _subunit("FlowEdge", "edge", {"from": _to("node"), "to": _to("node")}, {"label": STR})
_frame = _subunit("Frame", "frame", {"label": NAME, "change": _ref("Change")},
                  {"ref": SOURCE, "children": _list(_ref("Frame")), "pins": PINS})
_element = _subunit("MapElement", "element",
                    {"label": NAME, "level": _enum("person", "system", "container", "component", "store", "code"),
                     "provenance": _ref("Provenance")},
                    {"parent": _to("element"), "description": STR, "technology": STR,
                     "coverage": _enum("full", "partial"), "change": _ref("Change"), "refs": SOURCES, "pins": PINS})
_relation = _subunit("MapRelation", "relation",
                     {"from": _to("element"), "to": _to("element"), "provenance": _ref("Provenance")},
                     {"label": STR, "change": _ref("Change"), "refs": SOURCES, "pins": PINS})
_field = _subunit("DbField", "field", {"name": NAME},
                  {"type": STR, "key": _enum("primary", "foreign"), "references": _to("field")})
_table = _subunit("DbTable", "table", {"label": NAME, "fields": _list(_field)}, {"schemaRefs": SOURCES, "pins": PINS})
_operation = _subunit("DbOperation", "operation",
                      {"mode": _enum("read", "write"), "table": _to("table"), "fields": _list(_to("field"))},
                      {"label": STR, "ref": SOURCE, "pins": PINS})
_use_case = _subunit("DbUseCase", "useCase", {"label": NAME, "operations": _list(_operation)}, {"description": STR})
_scenario_step = _subunit("ScenarioStep", "scenarioStep", {"label": NAME}, {"note": STR, "anchor": _to("anchor")})
_scenario = _subunit("DiagramScenario", "scenario", {"label": NAME, "steps": _list(_scenario_step)})
_state = _subunit("AnimationState", "state", {"label": NAME}, {"anchor": _to("anchor")})
_state_run = _subunit("AnimationScenario", "scenario", {"label": NAME, "states": _list(_to("state"))})
_marker = _subunit("ClipMarker", "marker", {"label": NAME, "atMs": COUNT}, {"anchor": _to("anchor")})
_clip_scenario = _subunit("ClipScenario", "scenario", {"label": NAME})
# Authored drawing content. It runs only in the isolated drawing frame, never in the room's page.
DEFS["Drawing"] = _obj({"markup": STR}, {"script": STR, "style": STR})
_DRAWN = {"drawing": _ref("Drawing"), "anchors": _list(_ref("Anchor"))}
_TITLE = {"title": STR}

BLOCK_KINDS = dict((
    _block("MarkdownBlock", "markdown", {"text": {**STR, "x-links": True}}, {"anchors": _list(_ref("Anchor"))}),
    _block("CodeBlock", "code", {"language": STR, "text": STR}, _TITLE),
    _block("DividerBlock", "divider", {}),
    _block("CodePeekBlock", "code_peek", {"ref": SOURCE}, {**_TITLE, "note": STR}),
    _block("SectionBlock", "section", {"title": STR, "children": _list(_ref("Block"))}, {"collapsed": BOOL}),
    _block("CalloutBlock", "callout", {"tone": _enum("note", "info", "warning", "decision", "risk"), "text": STR},
           _TITLE),
    _block("ImageBlock", "image", {"assetId": ID, "alt": STR}, {"caption": STR, "width": LINE, "height": LINE}),
    # `quote` is what the event says; `explanation` is the author's reading of it.
    _block("TraceQuoteBlock", "trace_quote", {"event": EVENT, "from": NAME, "quote": NAME},
           {"explanation": STR, "refs": SOURCES}),
    _block("SoftwareMapBlock", "software_map",
           {"elements": _list(_element, **{"x-acyclic": "parent"}), "relations": _list(_relation)}, _TITLE),
    _block("SequenceBlock", "sequence", {"participants": _list(_participant), "steps": _list(_step)}, _TITLE),
    _block("FlowBlock", "flow", {"nodes": _list(_node), "edges": _list(_edge)}, _TITLE),
    _block("CallStackDiffBlock", "call_stack_diff", {"base": _list(_frame), "head": _list(_frame)}, _TITLE),
    _block("DatabaseLensBlock", "database_lens", {"tables": _list(_table), "useCases": _list(_use_case)}, _TITLE,
           **{"x-lensFields": True}),
    _block("DiagramBlock", "diagram", {**_DRAWN, "scenarios": _list(_scenario)}, _TITLE),
    _block("AnimationBlock", "animation", {**_DRAWN, "states": _list(_state), "scenarios": _list(_state_run)}, _TITLE),
    _block("ClipBlock", "clip",
           {**_DRAWN, "durationMs": LINE, "markers": _list(_marker), "scenarios": _list(_clip_scenario)}, _TITLE),
))
_tagged("Block", "kind", BLOCK_KINDS)

DEFS["Lens"] = _obj({"id": _own("lens"), "title": NAME, "paths": _list(PATH), "ranges": SOURCES},
                    {"description": STR, "pins": PINS}, **{"x-scope": True})
_variants("Target", "kind", {
    "plan": ({}, {}),
    "snapshot": ({"snapshot": ID}, {"worktree": NAME}),
    "commits": ({"head": SHA}, {"base": SHA, "baseRef": NAME, "headRef": NAME}),     # no base: head-only review
    "pr": ({"provider": NAME, "number": LINE, "base": SHA, "head": SHA}, {"title": STR, "url": STR}),
})
DEFS["Project"] = _obj({"arc": NAME, "repo": NAME})
# Plan parentage and cross-board dependencies are catalog state (board.relate), never part of a versioned document.
DEFS["BoardDocument"] = _obj(
    {"schema": _const(SCHEMA), "id": ID, "project": _ref("Project"), "title": NAME, "target": _ref("Target"),
     "pins": PINS, "blocks": _list(_ref("Block")), "lenses": _list(_ref("Lens"))},
    # Absent: drawn here. An import sets it and no op reaches it; a viewer holds such a board's drawings until enabled.
    {"origin": _const("imported")},
    **{"x-document": True})

_WHERE = {"parent": ID, "before": ID}
_variants("Op", "op", {
    "insert": ({"block": _ref("Block")}, _WHERE),
    "replace": ({"id": ID, "block": _ref("Block")}, {}),
    "update": ({"id": ID, "set": ANY_OBJECT}, {"unset": _list(NAME)}),
    "move": ({"id": ID}, _WHERE),
    "remove": ({"id": ID}, {}),
    "set_title": ({"title": NAME}, {}),
    "retarget": ({"target": _ref("Target"), "pins": PINS}, {}),
    "put_lens": ({"lens": _ref("Lens")}, {}),
    "remove_lens": ({"id": ID}, {}),
})

# Stored records and receipts
DEFS.update({
    "Actor": _obj({"kind": _enum("human", "chair", "guest", "room"), "id": NAME}),
    "VersionMeta": _obj({"version": LINE, "previousVersion": COUNT, "actor": ACTOR, "at": NAME, "event": EVENT,
                         "changed": _list(ID)}),
    "VersionRecord": _obj({"boardId": ID, "version": LINE, "previousVersion": COUNT, "actor": ACTOR, "at": NAME,
                           "event": EVENT, "document": _ref("BoardDocument")}),
    # Read back by the server from the resolved pin and range.
    "ReceiptQuote": _obj({"owner": ID, "ref": SOURCE, "pin": REV, "first": STR, "last": STR}),
    "Receipt": _obj({"requestId": ID, "boardId": ID, "version": LINE, "previousVersion": COUNT, "event": EVENT,
                     "replayed": BOOL, "changed": _list(ID), "quotes": _list(_ref("ReceiptQuote")),
                     "stored": _ref("VersionRecord")}),
    "ErrorBody": _obj({"error": _enum("invalid", "conflict", "leased", "not_found", "forbidden", "unavailable"),
                       "detail": STR},
                      {"problems": _list(STR), "currentVersion": COUNT, "holder": ACTOR}),
    # Catalog state, outside document history. `version` counts the writes of this board's own parent and dependsOn.
    "Relations": _obj({"version": COUNT, "dependsOn": _list(ID), "children": _list(ID)}, {"parent": ID}),
    "BoardSummary": _obj({"id": ID, "title": NAME, "targetKind": _enum("plan", "snapshot", "commits", "pr"),
                          "version": LINE, "updatedAt": NAME, "updatedBy": ACTOR, "unread": BOOL, "trashed": BOOL,
                          "relations": _ref("Relations")}),
    "Lease": _obj({"boardId": ID, "blockId": ID, "holder": ACTOR, "expiresAt": NAME}),
    "Comparison": _obj({"base": REV, "head": REV}),
    "ViewedMark": _obj({"path": PATH}, {"hunk": NAME}),
    "AssetMeta": _obj({"id": ID, "sha256": _ref("Sha256"), "size": COUNT, "mediaType": NAME, "name": NAME}),
    # Targets and source
    "AnchorCheck": _obj({"owner": ID, "ref": SOURCE, "status": _enum("unchanged", "moved", "changed", "missing")},
                        {"suggested": SOURCE}),
    "TreeEntry": _obj({"path": PATH, "type": _enum("file", "dir", "link")}, {"size": COUNT}),
    "SourceFile": _obj({"rev": REV, "path": PATH, "status": _enum("ok", "binary", "too_large", "deleted", "absent")},
                       {"startLine": LINE, "endLine": COUNT, "totalLines": COUNT, "text": STR, "language": STR,
                        "detail": STR}),
    "SearchMatch": _obj({"path": PATH, "line": LINE, "text": STR}),
    "Hunk": _obj({"id": NAME, "oldStart": COUNT, "oldLines": COUNT, "newStart": COUNT, "newLines": COUNT,
                  "lines": _list(STR)}),
    "FileDiff": _obj({"path": PATH, "status": FILE_STATUS, "binary": BOOL, "tooLarge": BOOL,
                      "hunks": _list(_ref("Hunk"))}, {"oldPath": PATH}),
    "RawComparison": _obj({"base": REV, "head": REV, "files": _list(_ref("FileDiff")), "truncated": BOOL}),
    "UnitSummary": _obj({"label": NAME, "text": STR}),
    "CodeUnit": _obj({"id": NAME, "kind": _enum("function", "class", "section", "other"), "name": NAME,
                      "change": _ref("Change"), "hunks": _list(NAME)},
                     {"base": SOURCE, "head": SOURCE, "summary": _ref("UnitSummary"), "calls": _list(NAME),
                      "children": _list(_ref("CodeUnit"))}),
    # A file's `hunks` are all of them, so what no unit claims is the visible raw remainder.
    "StructuralFile": _obj({"path": PATH, "mode": _enum("structural", "raw"), "units": _list(_ref("CodeUnit")),
                            "hunks": _list(NAME)},
                           {"status": FILE_STATUS, "oldPath": PATH, "language": STR, "reason": STR}),
    "ChangeGroup": _obj({"id": NAME, "label": NAME, "unitIds": _list(NAME)}),
    "StructuralComparison": _obj({"base": REV, "head": REV, "files": _list(_ref("StructuralFile")),
                                  "groups": _list(_ref("ChangeGroup")), "truncated": BOOL}),
    "Coverage": _obj({"status": _enum("full", "partial"), "notes": _list(STR)}),
    # Language services (lines and columns count from 1)
    "LanguageServer": _obj({"language": NAME, "state": _enum("ready", "starting", "unavailable", "failed")},
                           {"detail": STR, "mismatch": STR}),
    "SourceLocation": _obj({"path": PATH, "startLine": LINE, "startColumn": LINE, "endLine": LINE, "endColumn": LINE}),
    "CodeSymbol": _obj({"name": NAME, "kind": NAME, "location": _ref("SourceLocation")},
                       {"children": _list(_ref("CodeSymbol"))}),
    # `mismatch`: the server cannot answer for the revision asked about, so it answers nothing.
    "LanguageAnswer": _obj({"status": _enum("ok", "unavailable", "mismatch"),
                            "locations": _list(_ref("SourceLocation")), "symbols": _list(_ref("CodeSymbol"))},
                           {"detail": STR, "hover": STR}),
    # Collaboration and sharing
    "Surface": _enum("board", "map", "changes", "source"),
    "Activity": _obj({"boardId": ID, "actor": ACTOR, "surface": _ref("Surface"), "at": NAME, "expiresAt": NAME},
                     {"blockId": ID}),
    "EditMark": _obj({"blockId": ID, "actor": ACTOR, "version": LINE, "at": NAME}),
    "AskContext": _obj({}, {"blockId": ID, "ref": SOURCE, "comparison": _ref("Comparison")}),
    "Reply": _obj({"event": EVENT, "from": NAME, "text": STR, "at": NAME}),
    "Discussion": _obj({"id": ID, "boardId": ID, "version": LINE, "context": _ref("AskContext"), "to": NAME,
                        "event": EVENT, "text": STR, "at": NAME, "replies": _list(_ref("Reply"))}),
    "Package": _obj({"name": NAME, "mediaType": NAME, "base64": STR}),
    "Share": _obj({"id": ID, "boardId": ID, "version": LINE, "at": NAME, "revoked": BOOL}, {"url": STR}),
})
_variants("TargetRequest", "kind", {
    "plan": ({}, {}),
    "snapshot": ({}, {"worktree": NAME, "includeUntracked": _list(PATH)}),
    "commits": ({"head": NAME}, {"base": NAME}),
    "pr": ({"number": LINE}, {}),
})

CALLS = {}


def _call(name, write, required, optional, result):
    """One bridge call. `result` is a def name, or the result object's fields."""
    stem = "".join(part.title() for part in name.split("."))
    DEFS[f"{stem}Args"] = _obj(required, optional)
    if not isinstance(result, str):
        DEFS[f"{stem}Result"] = _obj(result)
        result = f"{stem}Result"
    CALLS[name] = {"write": write, "args": f"{stem}Args", "result": result}


_BOARD = {"boardId": ID}
_AT = {"boardId": ID, "version": LINE}
_WRITE = {"requestId": ID}
_CAS = {**_WRITE, **_BOARD, "expectedVersion": LINE}
_DONE = {**_WRITE, "event": EVENT, "replayed": BOOL}
_PAIR = {"base": REV, "head": REV}

_call("board.list", False, {}, {"query": STR, "includeTrashed": BOOL}, {"boards": _list(_ref("BoardSummary"))})
_call("board.get", False, _BOARD, {"version": LINE},
      {"record": _ref("VersionRecord"), "latest": LINE, "relations": _ref("Relations"),
       "leases": _list(_ref("Lease")), "trashed": BOOL})
_call("board.create", True, {**_WRITE, "document": _ref("BoardDocument")}, {}, "Receipt")
_call("board.mutate", True, {**_CAS, "ops": _list(_ref("Op"))}, {}, "Receipt")
_call("board.history", False, _BOARD, {"before": LINE, "limit": LINE}, {"versions": _list(_ref("VersionMeta"))})
_call("board.restore", True, {**_CAS, "version": LINE}, {}, "Receipt")
_call("board.trash", True, _CAS, {}, "Receipt")
_call("board.untrash", True, _CAS, {}, "Receipt")
# Replaces parent and dependsOn, only if the relations are still at the version the writer read; else "conflict".
_call("board.relate", True,
      {**_WRITE, **_BOARD, "expectedRelationsVersion": COUNT, "parent": {"anyOf": [ID, {"type": "null"}]},
       "dependsOn": _list(ID)},
      {}, {**_DONE, "boardId": ID, "relations": _ref("Relations")})
_call("lease.acquire", True, {**_BOARD, "blockId": ID}, {}, {"lease": _ref("Lease")})
_call("lease.release", True, {**_BOARD, "blockId": ID}, {}, {"released": BOOL})
_call("viewed.get", False, {**_AT, "comparison": _ref("Comparison")}, {}, {"marks": _list(_ref("ViewedMark"))})
_call("viewed.set", True,
      {**_WRITE, **_AT, "comparison": _ref("Comparison"), "marks": _list(_ref("ViewedMark")), "viewed": BOOL}, {},
      {**_DONE, "marks": _list(_ref("ViewedMark"))})
_call("asset.put", True, {**_WRITE, "name": NAME, "mediaType": NAME, "base64": NAME}, {},
      {**_DONE, "asset": _ref("AssetMeta")})
_call("asset.get", False, {"assetId": ID}, {}, {"asset": _ref("AssetMeta"), "base64": STR})
# A write: resolving a working snapshot captures it.
_call("target.resolve", True, {**_WRITE, "request": _ref("TargetRequest")}, _AT,
      {"target": _ref("Target"), "pins": PINS, "report": _list(_ref("AnchorCheck")), "notes": _list(STR)})
_call("source.tree", False, {"rev": REV}, {"path": PATH},
      {"rev": REV, "entries": _list(_ref("TreeEntry")), "truncated": BOOL})
_call("source.read", False, {"rev": REV, "path": PATH}, {"startLine": LINE, "endLine": LINE}, "SourceFile")
_call("source.search", False, {"rev": REV, "query": NAME}, {"path": PATH, "regex": BOOL, "limit": LINE},
      {"rev": REV, "matches": _list(_ref("SearchMatch")), "truncated": BOOL})
_call("compare.raw", False, _PAIR, {"paths": _list(PATH)}, "RawComparison")
_call("compare.structural", False, _PAIR, {"paths": _list(PATH)}, "StructuralComparison")
# Read-only: an overview is saved only through board.create.
_call("map.overview", False, {}, {"rev": REV}, {"document": _ref("BoardDocument"), "coverage": _ref("Coverage")})
_call("lsp.status", False, {"rev": REV}, {}, {"servers": _list(_ref("LanguageServer"))})
_call("lsp.query", False, {"rev": REV, "path": PATH, "query": _enum("definition", "references", "hover", "symbols")},
      {"line": LINE, "column": LINE}, "LanguageAnswer")
_call("activity.focus", True, {**_BOARD, "surface": _ref("Surface")}, {"blockId": ID}, {"activity": _ref("Activity")})
_call("activity.list", False, _BOARD, {},
      {"activities": _list(_ref("Activity")), "edits": _list(_ref("EditMark"))})
_call("ask.send", True, {**_WRITE, **_AT, "to": NAME, "text": NAME, "context": _ref("AskContext")}, {},
      {**_DONE, "destination": NAME, "discussion": _ref("Discussion")})
_call("ask.list", False, _BOARD, {}, {"discussions": _list(_ref("Discussion"))})
_call("transfer.export", False, _AT, {}, {"package": _ref("Package"), "missing": _list(STR)})
_call("transfer.import", True, {**_WRITE, "base64": NAME}, {}, {"receipt": _ref("Receipt"), "missing": _list(STR)})
_call("share.publish", True, {**_WRITE, **_AT}, {}, {**_DONE, "share": _ref("Share")})
_call("share.list", False, _BOARD, {}, {"shares": _list(_ref("Share"))})
_call("share.revoke", True, {**_WRITE, "shareId": ID}, {}, {**_DONE, "share": _ref("Share")})

SCHEMA_DOCUMENT = {"x-version": SCHEMA, "x-calls": CALLS, "$defs": DEFS}


class CodeboardError(Exception):
    """A named refusal. `code` is one of ErrorBody's `error` values."""

    def __init__(self, code, detail, problems=None, current_version=None, holder=None):
        super().__init__(detail)
        self.code, self.detail = code, detail
        self.problems, self.current_version, self.holder = problems, current_version, holder

    def body(self):
        extra = {"problems": self.problems, "currentVersion": self.current_version, "holder": self.holder}
        return {"error": self.code, "detail": self.detail, **{k: v for k, v in extra.items() if v is not None}}


def _invalid(problems):
    return CodeboardError("invalid", problems[0], problems=problems[:LIMIT])


class _Found:
    """What one board (or one block being copied) declares and refers to, gathered while its shape is walked."""

    def __init__(self):
        self.ids, self.refs, self.sources, self.lenses = [], [], [], []
        self.scopes = 0


class _At(NamedTuple):
    found: object = None
    scope: int = 0
    owner: str = ""
    pins: tuple = ()


def _show(value):
    text = value if isinstance(value, str) else json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return f"'{text[:60]}'"


def _bad_path(path):
    return "\\" in path or ":" in path or any(part in ("", ".", "..") for part in path.split("/"))


_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}


class _Walk:
    def __init__(self):
        self.problems, self.found = [], None                # found: of the last whole board walked

    def say(self, path, what):
        self.problems.append(f"{path}: {what}")

    def node(self, schema, value, path, at, slot=None):
        if "$ref" in schema:
            before = len(self.problems)
            self.node(DEFS[schema["$ref"].rsplit("/", 1)[1]], value, path, at, slot)
            if at.found is not None and len(self.problems) == before:
                if "x-id" in schema:
                    at.found.ids.append((path, schema["x-id"], value, at.scope, slot))
                if "x-ref" in schema:
                    at.found.refs.append((path, schema["x-ref"], value, at.scope, slot))
        elif "anyOf" in schema:                             # only ever "that, or null"
            if value is not None:
                self.node(schema["anyOf"][0], value, path, at, slot)
        elif "discriminator" in schema:
            self.union(schema["discriminator"], value, path, at, slot)
        elif type(value) is not _TYPES[schema["type"]]:
            self.say(path, f"expected {schema['type']}")
        elif schema["type"] == "object":
            self.object(schema, value, path, at)
        elif schema["type"] == "array":
            self.array(schema, value, path, at)
        else:
            self.scalar(schema, value, path, at, slot)

    def union(self, how, value, path, at, slot):
        key = how["propertyName"]
        if type(value) is not dict:
            self.say(path, "expected object")
        elif key not in value:
            self.say(path, f"missing field '{key}'")
        elif type(value[key]) is not str or value[key] not in how["mapping"]:
            self.say(f"{path}.{key}", f"unknown {key} {_show(value[key])}")
        else:
            self.node({"$ref": how["mapping"][value[key]]}, value, path, at, slot)

    def scalar(self, schema, value, path, at, slot):
        if "const" in schema and value != schema["const"]:
            self.say(path, f"expected {schema['const']}")
        elif "enum" in schema and value not in schema["enum"]:
            self.say(path, f"unknown value {_show(value)}")
        elif "minLength" in schema and len(value) < schema["minLength"]:
            self.say(path, "is empty")
        elif "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            self.say(path, f"not a valid {schema['title']}")
        elif schema.get("format") == "repo-path" and _bad_path(value):
            self.say(path, "not a project-relative path")
        elif "minimum" in schema and value < schema["minimum"]:
            self.say(path, f"is below {schema['minimum']}")
        elif schema.get("x-links") and at.found is not None:
            for target in LINK.findall(value):
                at.found.refs.append((path, "anchor", target, at.scope, slot))

    def array(self, schema, value, path, at):
        before = len(self.problems)
        for index, item in enumerate(value):
            self.node(schema["items"], item, f"{path}[{index}]", at, (value, index))
        key = schema.get("x-acyclic")
        if key and len(self.problems) == before:
            above = {item["id"]: item.get(key) for item in value}
            for item in value:
                seen, here = set(), item["id"]
                while here in above and here not in seen:
                    seen.add(here)
                    here = above[here]
                if here == item["id"]:
                    self.say(path, f"{key} cycle at '{here}'")
                    break

    def object(self, schema, value, path, at):
        if "properties" not in schema:
            return
        before = len(self.problems)
        whole = schema.get("x-document")
        if whole:
            self.found = _Found()
            at = _At(found=self.found)
        if at.found is not None:
            if schema.get("x-scope"):
                at.found.scopes += 1
                at = at._replace(scope=at.found.scopes, owner=value.get("id"))
            if type(value.get("pins")) is dict:
                at = at._replace(pins=at.pins + (value["pins"],))
        for key in value:
            if key not in schema["properties"]:
                self.say(path, f"unknown field {_show(key)}")
        for key in schema["required"]:
            if key not in value:
                self.say(path, f"missing field '{key}'")
        for key, child in schema["properties"].items():
            if key in value:
                self.node(child, value[key], f"{path}.{key}", at, (value, key))
        if len(self.problems) != before:
            return
        if "x-oneKey" in schema and sum(key in value for key in schema["x-oneKey"]) != 1:
            self.say(path, f"needs exactly one of {'|'.join(schema['x-oneKey'])}")
        if "x-order" in schema:
            low, high = schema["x-order"]
            if value[high] < value[low]:
                self.say(path, f"{high} is before {low}")
        if at.found is not None:
            if schema.get("x-source"):
                held = (pins.get(value["side"]) for pins in reversed(at.pins))
                pin = value.get("pin") or next((rev for rev in held if rev), None)
                at.found.sources.append((path, at.owner, value, pin))
            if schema.get("x-lensFields"):
                at.found.lenses.append((path, value))
        if whole and len(self.problems) == before:
            self.board(at.found, value, path)

    def board(self, found, document, path):
        declared, seen = set(), set()
        for where, kind, ident, scope, _ in found.ids:
            if ident in seen:
                self.say(where, f"duplicate id '{ident}'")
            seen.add(ident)
            declared.add((scope, kind, ident))
        for where, kind, ident, scope, _ in found.refs:
            if (scope, kind, ident) not in declared:
                self.say(where, f"unknown {kind} {_show(ident)}")
        for where, _, ref, pin in found.sources:
            if pin is None:
                self.say(where, f"no pin for side '{ref['side']}'")
        for where, block in found.lenses:
            owned = {table["id"]: {field["id"] for field in table["fields"]} for table in block["tables"]}
            for u, use_case in enumerate(block["useCases"]):
                for o, operation in enumerate(use_case["operations"]):
                    for field in operation["fields"]:
                        if operation["table"] in owned and field not in owned[operation["table"]]:
                            self.say(f"{where}.useCases[{u}].operations[{o}]",
                                     f"field '{field}' is not in table '{operation['table']}'")
        target = document["target"]
        sides = {"snapshot": ("head",), "commits": ("base", "head"), "pr": ("base", "head")}
        for side in sides.get(target["kind"], ()):
            key, want = ("snapshot", "snapshot") if target["kind"] == "snapshot" else ("commit", side)
            pin = document["pins"].get(side)
            if want not in target:                         # a head-only commits target
                if pin is not None:
                    self.say(f"{path}.pins.{side}", f"the target has no {want}")
            elif pin is None or pin.get(key) != target[want]:
                self.say(f"{path}.pins.{side}", f"must pin the target's {want}")


def check(name, value, label=None):
    """-> the first problems of `value` as the def `name`, each led by its path; [] when it is well formed."""
    walk = _Walk()
    walk.node(_ref(name), value, label or name, _At())
    return walk.problems[:LIMIT]


def _require(name, value, label):
    problems = check(name, value, label)
    if problems:
        raise _invalid(problems)


def read_board(value):
    _require("BoardDocument", value, "board")
    return value


def source_refs(document):
    """Every source reference of a well-formed board, in document order: the block or lens that holds it, its path in
    the document, the reference itself and the revision it resolves to."""
    walk = _Walk()
    walk.node(_ref("BoardDocument"), document, "board", _At())
    if walk.problems:
        raise _invalid(walk.problems)
    return [{"owner": owner, "path": path, "ref": ref, "pin": pin} for path, owner, ref, pin in walk.found.sources]


def copy_block(block, new_id):
    """A copy of `block` with an id from new_id() for it and everything declared inside it; refs follow."""
    _require("Block", block, "block")
    block = copy.deepcopy(block)
    found = _Found()
    _Walk().node(_ref("Block"), block, "block", _At(found=found))
    renamed = {(scope, kind, ident): new_id() for _, kind, ident, scope, _ in found.ids}
    for _, kind, ident, scope, (holder, key) in found.ids:
        holder[key] = renamed[scope, kind, ident]
    for _, kind, ident, scope, (holder, key) in found.refs:
        new = renamed.get((scope, kind, ident))
        if new is None:
            continue
        if holder[key] == ident:
            holder[key] = new
        else:                                              # a link inside text
            holder[key] = holder[key].replace(f"](cb:{ident})", f"](cb:{new})")
    return block


def _find(blocks, ident):
    """-> (the list holding block `ident`, its index), searching sections; None when no block has that id."""
    for index, block in enumerate(blocks):
        if block["id"] == ident:
            return blocks, index
        if block["kind"] == "section":
            found = _find(block["children"], ident)
            if found:
                return found
    return None


def _refuse(where, what):
    raise _invalid([f"{where}: {what}"])


def _need(document, ident, where):
    return _find(document["blocks"], ident) or _refuse(where, f"unknown block '{ident}'")


def _place(document, op, block, where):
    into = document["blocks"]
    if "parent" in op:
        holder, index = _need(document, op["parent"], f"{where}.parent")
        if holder[index]["kind"] != "section":
            _refuse(f"{where}.parent", f"'{op['parent']}' is not a section")
        into = holder[index]["children"]
    if "before" not in op:
        into.append(block)
        return
    for index, other in enumerate(into):
        if other["id"] == op["before"]:
            into.insert(index, block)
            return
    _refuse(f"{where}.before", f"no block '{op['before']}' there")


def _apply_one(document, op, where):
    """Edit `document` by one well-formed op -> the id it changed."""
    kind = op["op"]
    if kind == "set_title":
        document["title"] = op["title"]
        return document["id"]
    if kind == "retarget":
        document["target"], document["pins"] = op["target"], op["pins"]
        return document["id"]
    if kind in ("put_lens", "remove_lens"):
        ident = op["lens"]["id"] if kind == "put_lens" else op["id"]
        lenses = document["lenses"]
        index = next((i for i, lens in enumerate(lenses) if lens["id"] == ident), None)
        if kind == "remove_lens":
            if index is None:
                _refuse(f"{where}.id", f"unknown lens '{ident}'")
            del lenses[index]
        elif index is None:
            lenses.append(op["lens"])
        else:
            lenses[index] = op["lens"]
        return ident
    if kind == "insert":
        _place(document, op, op["block"], where)
        return op["block"]["id"]
    holder, index = _need(document, op["id"], f"{where}.id")
    block = holder[index]
    if kind == "remove":
        del holder[index]
    elif kind == "replace":
        if op["block"]["id"] != op["id"]:
            _refuse(f"{where}.block.id", f"must stay '{op['id']}'")
        holder[index] = op["block"]
    elif kind == "update":
        unset = op.get("unset", [])
        for key in (*op["set"], *unset):
            if key in ("id", "kind"):
                _refuse(where, f"'{key}' cannot change")
        block.update(op["set"])
        for key in unset:
            if key not in block:
                _refuse(f"{where}.unset", f"no field {_show(key)}")
            del block[key]
    else:                                                   # move: the same block, ids and all
        if "parent" in op and _find([block], op["parent"]):
            _refuse(where, "a block cannot move into itself")
        del holder[index]
        _place(document, op, block, where)
    return op["id"]


def apply(document, ops):
    """-> (the edited document, the ids changed). All the ops or none: the result must still be a well-formed board."""
    document = copy.deepcopy(read_board(document))
    changed = []
    for index, op in enumerate(copy.deepcopy(ops)):
        _require("Op", op, f"ops[{index}]")
        ident = _apply_one(document, op, f"ops[{index}]")
        if ident not in changed:
            changed.append(ident)
    return read_board(document), changed


class Ctx(NamedTuple):
    """What the route knows about a caller. Services take the actor from here, never from args."""
    arc: str
    actor: dict


def dispatch(handlers, ctx, call, args):
    """Run one bridge call. `handlers` is {call: fn(ctx, args) -> result}, the merge of every service's handlers()."""
    try:
        if call not in CALLS:
            raise CodeboardError("invalid", f"unknown call {_show(call)}")
        _require(CALLS[call]["args"], args, "args")
        if call not in handlers:
            raise CodeboardError("unavailable", f"call '{call}' is not served")
        return handlers[call](ctx, args)
    except CodeboardError as err:
        return err.body()
