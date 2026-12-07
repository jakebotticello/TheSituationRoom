"""The product canon server's MCP layer (orch#53, P21-35 S1): JSON-RPC 2.0 over whatever transport carries it.

`handle(message)` takes one parsed JSON-RPC message and returns the response dict, or None for a notification. It knows
nothing of HTTP or stdio; the switchboard route (S1b) and the stdio forwarder (S3) both call it. The tool list, input
schemas and result shapes match what FastMCP gave the legacy librarian's clients (checked against the real server in the parity test),
so a client that connects to the legacy librarian today connects to this the same way.
"""
import inspect

from . import canon_anchor_tools, canon_decls, canon_pairs, canon_serve, canon_session_tools

PROTOCOL_FALLBACK = "2025-06-18"
SERVER_NAME = "tsar"
SERVER_VERSION = "1.0"                                           # the spec's Implementation requires a version beside the name
TOOLS = {name: getattr(canon_serve, name) for name in
         ("allow", "canon", "fetch", "handoff", "now", "spec", "tree", "universal", "version")}
TOOLS.update(boot=canon_session_tools.boot, anchor=canon_anchor_tools.anchor, anchor_set=canon_anchor_tools.anchor_set,
             declare=canon_decls.declare, undeclare=canon_decls.undeclare, pairs=canon_pairs.pairs)
_TYPES = {str: {"type": "string"}, int: {"type": "integer"},
          str | list: {"anyOf": [{"type": "string"}, {"items": {}, "type": "array"}]}}       # anchor_set's docs, as FastMCP emits it


def _schema(name, fn):
    props, required = {}, []
    for pname, param in inspect.signature(fn).parameters.items():
        prop = {"title": pname.replace("_", " ").title(), **_TYPES[param.annotation]}
        if param.default is inspect.Parameter.empty:
            required.append(pname)
        else:
            prop = {"default": param.default, **prop}
        props[pname] = prop
    out = {"properties": props, "title": f"{name}Arguments", "type": "object"}
    if required:
        out["required"] = required
    return out


def tools_list():
    return [{"name": name, "description": inspect.getdoc(fn), "inputSchema": _schema(name, fn),
             "outputSchema": {"properties": {"result": {"title": "Result", "type": "string"}},
                              "required": ["result"], "title": f"{name}Output", "type": "object"}}
            for name, fn in sorted(TOOLS.items())]


def _call(name, args):
    """The tool result, with a failure as an isError result carrying its message, the way FastMCP reports it."""
    fn = TOOLS.get(name)
    if fn is None:
        return {"content": [{"type": "text", "text": f"Unknown tool: {name}"}], "isError": True}
    try:
        text = fn(**args)
    except Exception as exc:
        return {"content": [{"type": "text", "text": f"Error executing tool {name}: {exc}"}], "isError": True}
    return {"content": [{"type": "text", "text": text}], "structuredContent": {"result": text}, "isError": False}


def handle(message):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                "error": {"code": -32600, "message": "not a JSON-RPC 2.0 request"}}
    method, params, ident = message["method"], message.get("params"), message.get("id")
    if not isinstance(params, dict):
        params = {}                                              # a list, string or number is no params; tools/call refuses it below
    if "id" not in message:
        return None                                              # a notification (initialized, cancelled) gets no answer
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL_FALLBACK,          # the one version this server speaks; the client decides whether to stay
                  "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tools_list()}
    elif method == "tools/call":
        if not isinstance(params.get("name"), str) or not isinstance(params.get("arguments") or {}, dict):
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "tools/call takes name and arguments"}}
        result = _call(params["name"], params.get("arguments") or {})
    else:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": ident, "result": result}
