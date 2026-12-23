"""P57-2: the Instruction Manual's per-seat lists, generated from canon/manual/entries.jsonl and never hand-copied.

The two doors, boot (`boot_text`, a READ file beside the manifest) and the `tsartools` tool (`for_seat`), both render
through `serve`/`render` here, so one entry edit changes both. The format is canon/manual/format.md. The WHOLE file is
validated first: an invalid, non-JSON or duplicate-id line refuses the list by name, and a list is never made from a file
with a silently skipped instruction. Only `status: live` entries are served.

    python -m room.manual            validate canon/manual/entries.jsonl against the live tool schemas
"""
import datetime
import hashlib
import json
import pathlib
import re
import sys

from . import config, roles, steward

VIEWS = ("tools", "sop", "quickref")           # the /tsartools catalog, the /sop procedure view, the few rules that bite most
BOOT_VIEWS = ("tools", "quickref")             # what a chair is handed at boot; the sop view stays one tool call away
KEYS = {"id", "task", "trigger", "applicability", "vendor", "actor", "recipient", "kind", "call", "guide", "source", "home",
        "refuse", "escalate", "status", "checked"}
OPTIONAL = {"flag", "needs", "view"}
NEEDS = re.compile(r"(role:(%s)|permission:[a-z_ ]+|none)" % "|".join(roles.ROLES))
RECIPIENTS = set(roles.ROLES) | {"jake", "room"}


def _need_ok(n):
    """A `needs` item is `none`, a role, or a permission the room has, spelled as `_met` reads it (spaces for underscores)."""
    return isinstance(n, str) and bool(NEEDS.fullmatch(n)) and (not n.startswith("permission:") or n[11:].replace(" ", "_") in roles.PERMISSIONS)


HOME_KINDS = {"sop", "skill", "canon", "rules", "ledger", "directive", "none"}
STATUSES = ("live", "draft", "unhomed", "conflict", "stale")
HOWS = ("schema", "skill", "rules", "run", "code", "canon")   # canon = copied from canon text: a draft only
ROOM_TOOL = "mcp__room__"
UNAVAILABLE = "manual unavailable: %s\n"


class ManualError(ValueError):
    """The manual file will not serve; the message names the line and the cause."""


def source_dir():
    return config.REPO / "canon" / "manual"


def room_class(project):
    """The entry-applicability class of a room: steward, tsar, or any other room (which only a [product] entry reaches)."""
    return "steward" if project == steward.ROOM_ID else project


def _contracts(external):
    """tool name -> {props, required, enums}. A room tool is read from the live schema (mcp.Room.TOOLS), so a form that drifts
    from it is refused; any other tool (Bash, Chrome) comes from canon/manual/contracts.json, a snapshot only a run can re-check."""
    from . import mcp                       # mcp imports this module, so this import waits for the call
    out = {ROOM_TOOL + n: {"props": list(t["properties"]), "required": list(t["required"]),
                           "enums": {a: p["enum"] for a, p in t["properties"].items() if isinstance(p, dict) and "enum" in p}}
           for n, t in mcp.Room.TOOLS.items()}
    return {**{k: v for k, v in external.items() if not k.startswith(ROOM_TOOL)}, **out}     # no snapshot stands in for a room tool


def expand_actor(actor, recipient):
    return [r for r in (roles.ROLES if actor == ["ANY"] else actor) if r not in (recipient or [])]


def _check_call(c, contracts):
    if not (isinstance(c, dict) and set(c) == {"tool", "args", "contract"} and isinstance(c["tool"], str) and isinstance(c["args"], dict)):
        return ["a call entry needs call = {tool, args (object), contract}"]
    errs, k = [], c["contract"]
    if not (isinstance(k, dict) and set(k) == {"ref", "how", "checked"} and k["how"] in HOWS and isinstance(k["ref"], str) and k["ref"]):
        errs.append("call.contract needs {ref, how in %s, checked}" % list(HOWS))
    else:
        try:
            datetime.date.fromisoformat(k["checked"])
        except (TypeError, ValueError):
            errs.append("call.contract.checked must be YYYY-MM-DD")
    spec = contracts.get(c["tool"])
    if spec is None:
        return errs + ["tool %r has no contract: the form cannot be checked" % c["tool"]]
    if c["tool"] in ("Bash", "PowerShell") and isinstance(k, dict) and k.get("how") == "schema":
        errs.append("a shell command is free text: contract.how is never schema")
    errs += ["arg %r is not in the %s contract" % (a, c["tool"]) for a in sorted(set(c["args"]) - set(spec["props"]))]
    errs += ["required arg %r missing for %s" % (a, c["tool"]) for a in sorted(set(spec["required"]) - set(c["args"]))]
    for a, allowed in spec["enums"].items():
        if a in c["args"] and not (isinstance(c["args"][a], str) and c["args"][a].startswith("<")) and c["args"][a] not in allowed:
            errs.append("arg %s=%r is not one of %s" % (a, c["args"][a], allowed))
    return errs


def _check_routing(e):
    errs = []
    ap, vd, a, r = e["applicability"], e["vendor"], e["actor"], e["recipient"]
    if not (isinstance(ap, list) and ap and set(ap) <= {"product", "tsar", "steward"} and (ap == ["product"] or "product" not in ap)):
        errs.append("applicability is [product] (any room) or a list of rooms drawn from tsar, steward")
    if not (isinstance(vd, list) and vd and (vd == ["ANY"] or set(vd) <= {"claude", "codex"})):
        errs.append("vendor is [ANY] or a list drawn from claude, codex (a call form is vendor-specific)")
    if not (isinstance(a, list) and a and (a == ["ANY"] or set(a) <= set(roles.ROLES))):
        errs.append("actor must be [ANY] or a list drawn from %s" % list(roles.ROLES))
    if not (r is None or (isinstance(r, list) and r and all(isinstance(x, str) and x in RECIPIENTS for x in r))):
        errs.append("recipient must be null or a list of roles, jake or room")
    elif isinstance(a, list) and a != ["ANY"] and r and set(a) & set(r):
        errs.append("actor %s is also the recipient: a seat cannot be told to ask or send to itself" % sorted(set(a) & set(r)))
    elif isinstance(a, list) and a == ["ANY"] and r and not expand_actor(a, r):
        errs.append("actor expands to nobody once the recipient is removed")
    if "needs" in e and not (isinstance(e["needs"], list) and e["needs"] and all(_need_ok(n) for n in e["needs"])):
        errs.append("needs is a list of role:<ROLE>, permission:<name> or none")
    if "view" in e and not (isinstance(e["view"], list) and e["view"] and set(e["view"]) <= set(VIEWS)):
        errs.append("view is a non-empty list drawn from %s" % list(VIEWS))
    return errs


def check(e, seen, contracts):
    """The problems with one entry (an empty list means valid). `seen` collects ids, so a duplicate is refused."""
    if not isinstance(e, dict):
        return ["entry is not an object"]
    errs = ["unknown key %r" % k for k in sorted(set(e) - KEYS - OPTIONAL)] + ["missing key %r" % k for k in sorted(KEYS - set(e))]
    if errs:
        return errs
    if not re.fullmatch(r"IM-\d{4}", str(e["id"])):
        errs.append("id %r is not IM-nnnn" % e["id"])
    elif e["id"] in seen:
        errs.append("duplicate id %s" % e["id"])
    seen.add(e["id"])
    errs += ["%s must be a non-empty string of at most 140 chars" % k
             for k in ("task", "trigger") if not isinstance(e[k], str) or not e[k] or len(e[k]) > 140]
    errs += _check_routing(e)
    kind = e["kind"]
    if kind not in ("call", "operational", "rule"):
        errs.append("kind must be call, rule or operational")
    elif kind == "call":
        errs += _check_call(e["call"], contracts)
    elif e["call"] is not None:
        errs.append("a %s entry has call null" % kind)
    if kind == "operational" and not (isinstance(e["guide"], str) and e["guide"]):
        errs.append("an operational entry names its guide and carries no call form")
    elif kind != "operational" and e["guide"] is not None:
        errs.append("guide is only for an operational entry")
    if not (isinstance(e["source"], list) and e["source"] and all(isinstance(s, str) and s for s in e["source"])):
        errs.append("source must be a non-empty list of strings")
    h = e["home"]
    if not (isinstance(h, dict) and set(h) == {"kind", "ref", "verified"} and h["kind"] in HOME_KINDS and isinstance(h["ref"], str)
            and isinstance(h["verified"], bool)):
        errs.append("home must be {kind in %s, ref string, verified bool}" % sorted(HOME_KINDS))
    elif h["kind"] == "none" and (h["verified"] or h["ref"]):
        errs.append("home none carries no ref and is never verified")
    elif h["kind"] != "none" and not h["ref"]:
        errs.append("a home other than none needs a ref")
    if e["refuse"] is not None and not isinstance(e["refuse"], str):
        errs.append("refuse is a string or null")
    x = e["escalate"]
    if x is not None and not (isinstance(x, dict) and set(x) == {"to", "via"} and all(isinstance(x[k], str) and x[k] for k in x)):
        errs.append("escalate is null or {to, via}")
    errs += _check_status(e, h)
    try:
        datetime.date.fromisoformat(e["checked"])
    except (TypeError, ValueError):
        errs.append("checked must be YYYY-MM-DD")
    return errs


def _check_status(e, h):
    if e["status"] not in STATUSES:
        return ["status must be one of %s" % list(STATUSES)]
    errs = []
    if e["status"] != "live" and not e.get("flag"):
        errs.append("a %s entry needs a flag naming what it waits for" % e["status"])
    if e["status"] == "live":
        if isinstance(e["call"], dict) and isinstance(e["call"].get("contract"), dict) and e["call"]["contract"].get("how") == "canon":
            errs.append("a live call form is never copied from canon text: contract.how canon is for a draft only")
        if not (isinstance(h, dict) and h.get("kind") != "none" and h.get("verified") is True):
            errs.append("a live entry needs a verified authority home")
        if e.get("flag"):
            errs.append("a live entry carries no flag")
        if not (isinstance(e["refuse"], str) and e["refuse"].strip()):
            errs.append("a live entry names its refusal path (a non-empty refuse)")
    if e["status"] == "unhomed" and isinstance(h, dict) and h.get("kind") != "none":
        errs.append("unhomed means home none")
    return errs


def parse(text, contracts):
    """The entries of a file's text, whole-file validated: any problem raises ManualError naming the line."""
    seen, entries = set(), []
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except ValueError as ex:
            raise ManualError("line %d: not JSON (%s)" % (n, ex)) from None
        try:
            errs = check(e, seen, contracts)
        except (TypeError, KeyError, AttributeError) as ex:         # a value of the wrong shape: refused as an entry problem, with its line
            raise ManualError("line %d: malformed entry (%s: %s)" % (n, type(ex).__name__, ex)) from None
        if errs:
            raise ManualError("line %d: %s" % (n, "; ".join(errs)))
        entries.append(e)
    return entries


def load(folder=None):
    """(entries, sha256 of the entries file's bytes) from `folder` (default: the installed canon/manual), or ManualError."""
    folder = pathlib.Path(folder or source_dir())
    try:
        data = (folder / "entries.jsonl").read_bytes()
        external = json.loads((folder / "contracts.json").read_text(encoding="utf-8"))["tools"]
        return parse(data.decode("utf-8"), _contracts(external)), hashlib.sha256(data).hexdigest()
    except ManualError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:    # ValueError covers a bad byte, bad JSON
        raise ManualError("%s: %s: %s" % (folder, type(e).__name__, e)) from None


def views_of(e):
    """The lists an entry feeds: its own `view`, else tools for a call or operational entry and sop for a rule."""
    return e.get("view") or (["tools"] if e["kind"] in ("call", "operational") else ["sop"])


def _met(need, held_roles, permissions):
    kind, _, name = need.partition(":")
    return kind == "none" or (name in held_roles if kind == "role" else name.replace(" ", "_") in permissions)


def serve(entries, held_roles, room, vendor, permissions, view=None, q=None):
    """The live entries a seat is served: any held role in the entry's actor (ANY expanded minus the recipient), the room's class
    in its applicability, the vendor, EVERY `needs` met (a role held, a permission granted), `view` among its lists, and `q` a
    case-insensitive substring of its id, task or trigger."""
    held = {roles.role_key(r) for r in held_roles}
    q = (q or "").lower()
    return sorted((e for e in entries
                   if e["status"] == "live" and held & set(expand_actor(e["actor"], e["recipient"]))
                   and (e["applicability"] == ["product"] or room in e["applicability"])
                   and (e["vendor"] == ["ANY"] or vendor in e["vendor"])
                   and all(_met(n, held, set(permissions or ())) for n in e.get("needs", ["none"]))
                   and (view is None or view in views_of(e)) and (not q or q in " ".join((e["id"], e["task"], e["trigger"])).lower())),
                  key=lambda e: e["id"])


def render(served, sha, heading):
    lines = ["%s (%d entries; entries.jsonl sha256 %s)\n" % (heading, len(served), sha)]
    for e in served:
        c = e["call"]
        lines += ["%s  %s" % (e["id"], e["task"]), "  when: %s" % e["trigger"],
                  "  needs: %s   lists: %s" % (", ".join(e.get("needs", ["none"])), ", ".join(views_of(e)))]
        if c:
            lines.append("  call: %s %s" % (c["tool"], json.dumps(c["args"])))
        elif e["guide"]:
            lines.append("  guide: %s" % e["guide"])
        lines += ["  refuse: %s" % (e["refuse"] or "-"), "  escalate: %s" % (json.dumps(e["escalate"]) if e["escalate"] else "-"),
                  "  home: %s" % e["home"]["ref"], ""]
    return "\n".join(lines)


def for_seat(held_roles, project, vendor, permissions, view=None, q=None, folder=None):
    """The rendered list for one seat, or ManualError. `view` None means every list (tools, sop and quickref together)."""
    if view is not None and view not in VIEWS:
        raise ManualError("view is one of %s" % list(VIEWS))
    entries, sha = load(folder)
    room = room_class(project)
    served = serve(entries, held_roles, room, vendor, permissions, view, q)
    return render(served, sha, "MANUAL for %s in room %s on %s%s" % (
        "+".join(held_roles), room, vendor, " (view %s)" % view if view else ""))


def boot_text(held_roles, project, vendor, permissions, folder=None):
    """The chair's boot list: the tools and quickref entries once each. A manual that will not load never blocks the boot; the file
    says so instead of reading as an empty list."""
    try:
        entries, sha = load(folder)
    except ManualError as e:
        return UNAVAILABLE % e
    room = room_class(project)
    served = [e for e in serve(entries, held_roles, room, vendor, permissions) if set(views_of(e)) & set(BOOT_VIEWS)]
    return render(served, sha, "MANUAL for %s in room %s on %s: call mcp__room__tsartools (view tools|sop|quickref, q) "
                  "for the current list, and the sop view for procedures" % ("+".join(held_roles), room, vendor))


if __name__ == "__main__":
    try:
        n = len(load()[0])
    except ManualError as ex:
        print("REFUSED: %s" % ex)
        sys.exit(1)
    print("manual ok: %d entries" % n)
