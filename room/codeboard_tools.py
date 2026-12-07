"""P52-10: the Code Map for a chair: one room tool, `codeboard`, over the same calls the browser makes, for Claude and
Codex chairs alike.

    codeboard_tools.SCHEMAS                      # {"codeboard": {...}}, a Room.TOOLS entry (P52-14 registers it)
    codeboard_tools.call(handlers, activity, ctx, arguments) -> a result or an ErrorBody

handlers is the merged {call: fn} of every Code Map service, activity the P52-10 Activity, ctx the room's own
model.Ctx(arc, {"kind": "chair", "id": ...}). Guests are not given the tool. What a chair may not do is refused here,
by name, whatever the tool's description offers."""
from . import codeboard_model as model
from .codeboard_activity import blocks_of

OFFERED = ("board.list", "board.get", "board.history", "board.create", "board.mutate", "board.restore",
           "board.relate", "asset.put", "target.resolve", "source.tree", "source.read", "source.search",
           "compare.raw", "compare.structural", "map.overview", "lsp.status", "lsp.query", "activity.focus",
           "activity.list", "ask.list")
# Why a call is withheld, by its name or its family.
WITHHELD = {"lease": "a lease is how a person holds the block they are typing in",
            "viewed.set": "a viewed mark says a person read something",
            "ask.send": "a chair asks with the room's say",
            "share": "publishing a board is a person's act",
            "transfer.import": "importing a package is a person's act",
            "board.trash": "moving a board to or from Trash is a person's act",
            "board.untrash": "moving a board to or from Trash is a person's act"}
RECEIPTS = ("board.create", "board.mutate", "board.restore")        # their result is a model Receipt

GUIDE = """\
A Code Map board is one document: {schema: 1, id, project: {arc, repo}, title, target, pins, blocks, lenses}.
Block and element ids are unique across the whole board: no node, step or element reuses an id from another block.
Start: target.resolve {requestId, request: {kind: "plan"|"snapshot"|"commits"|"pr", ...}} answers target and pins;
board.create {requestId, document} with them. Edit: board.mutate {requestId, boardId, expectedVersion, ops}, ops being
insert, replace, update, move, remove, set_title, retarget, put_lens, remove_lens. Change blocks one at a time.
Every write takes a new requestId; sending the same one again returns the same receipt. "conflict": read the board
again and redo the edit on its current version. "leased": a person is typing in that block; leave it and come back.
A source reference is {path, side: "base"|"head", startLine, endLine}. To have the room check they are the lines you
meant, give it quote: {first, last}; a mismatch refuses the whole write. A write's receipt names the changed ids and
counts the new version's blocks and references and the references this write read (quoted); board.get reads content
back and source.read lines. A retarget leaves unquoted a reference it can't read at its new pin: target.resolve given
the boardId reports which.
activity.focus {boardId, surface, blockId?} shows people where you are; it locks nothing.
For a shape: help {name} with a call name, a block kind, or a definition name that a shape refers to."""

SCHEMAS = {
    "codeboard": {
        "description": "Read and write Code Map boards (explanations of code, pinned to real source). call is one of: "
                       + ", ".join(OFFERED) + ", or help. args are that call's arguments. Start with "
                       "{\"call\": \"help\"}.",
        "properties": {"call": {"type": "string"}, "args": {"type": "object"}},
        "required": ["call"]},
}


def _refuse(code, detail):
    raise model.CodeboardError(code, detail)


def _help(args):
    unknown = sorted(set(args) - {"name"})
    if unknown:
        _refuse("invalid", f"help does not handle {unknown}; it accepts ['name']")
    if "name" not in args:
        return {"guide": GUIDE, "calls": list(OFFERED), "blockKinds": sorted(model.BLOCK_KINDS)}
    name = args["name"]
    if name in OFFERED:
        name = model.CALLS[name]["args"]
    else:
        name = model.BLOCK_KINDS.get(name, name)
    if name not in model.DEFS:
        _refuse("not_found", f"no offered call, block kind or definition '{args['name']}'")
    return {"name": name, "schema": model.DEFS[name]}


def _echo(receipt):
    """-> (a receipt as a chair gets it, the first block the write changed or None). Counts stand in for the stored
    document and the quoted lines, which would cost a chair's context on every write."""
    document = receipt["stored"]["document"]
    blocks = blocks_of(document["blocks"])
    echo = {key: value for key, value in receipt.items() if key not in ("stored", "quotes")}
    echo["counts"] = {"blocks": len(blocks), "refs": len(model.source_refs(document)), "quoted": len(receipt["quotes"])}
    return echo, next((ident for ident in receipt["changed"] if ident in blocks), None)


def _offered(name):
    if name in OFFERED:
        return
    why = WITHHELD.get(name) or WITHHELD.get(name.split(".")[0])
    if why or name in model.CALLS:
        _refuse("forbidden", f"the codeboard tool does not offer '{name}'" + (f": {why}" if why else ""))
    _refuse("invalid", f"unknown call '{name}'; help lists them")


def call(handlers, activity, ctx, arguments):
    try:
        if ctx.actor["kind"] != "chair":
            _refuse("forbidden", "the codeboard tool is for the room's chairs")
        unknown = sorted(set(arguments) - set(SCHEMAS["codeboard"]["properties"]))
        if unknown:
            _refuse("invalid", f"codeboard does not handle {unknown}; it accepts ['args', 'call']")
        name, args = arguments.get("call"), arguments.get("args", {})
        if not isinstance(name, str) or not isinstance(args, dict):
            _refuse("invalid", "call must be a string and args an object")
        if name == "help":
            return _help(args)
        _offered(name)
        result = model.dispatch(handlers, ctx, name, args)
        if name in RECEIPTS and "error" not in result:
            result, written = _echo(result)
            activity.note(ctx, result["boardId"], "board", written)
        return result
    except model.CodeboardError as err:
        return err.body()
