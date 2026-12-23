"""The room's own review records: the `review` MCP tool's lifecycle, replayed from the room log. What is still due is
read by `review op=due`, the handoff's pending list and the commit guard; the cockpit's Reviews card is QCA's Fable queue
(fable.py).

    reviews.project(events, arc) -> {due}               the open review members, replayed from the room log
    reviews.checked(args, lifecycle, chair)             the `review` tool's one rule owner
    reviews.unreviewed(events, arc, tree, paths)        the due rows a commit would land (approve.py refuses it)
"""
import os
import re
import stat

from .jsonstore import file_sha256

# ---- the room's own review lifecycle -------------------------------------------------------------------------------
# A review is two kinds of event in the room log, written by the room MCP tool `review` (mcp.py) and read back here:
#   request  {review_id, subject?, paths:[{path, sha}], reviewer?, model?}   each path becomes DUE
#   result   {review_id, status, paths:[{path, sha}], reviewer?, model?, ref?} clears only what it names
# The tool adds the caller as `requester` / `reporter` after `checked`, so `checked`'s meta never carries them.
# The due list is a replay of those events, so a restart projects the same list; there is no second, mutable store. Due is
# per member (review_id, path, sha): a review's result clears only that review's members, so another review of the same
# bytes stays due until its own result. A newer request for a path (new bytes) reopens it, and a result for older bytes
# never clears newer ones.
EVENT = "review"
STATUSES = ("pass", "object", "declined")
REVIEW_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#:-]{0,79}\Z")     # \Z, never $: "abc\n" is not "abc"
SHA = re.compile(r"^[0-9a-f]{64}\Z")
PATHS_MAX = 50
FIELDS = {"request": ({"op", "review_id", "paths"}, {"subject", "reviewer", "model"}),
          "result": ({"op", "review_id", "paths", "status"}, {"reviewer", "model", "ref"})}


def lifecycle(events, arc):
    """{review_id: {"request": meta, "results": [meta, ...]}} for one arc, from the room's events in seq order."""
    out, here = {}, (arc or "").lower()
    mine = [ev for ev in events if (ev.get("meta") or {}).get("event") == EVENT and (ev.get("arc") or "").lower() == here]
    for ev in sorted(mine, key=lambda e: e.get("seq") or 0):
        meta = ev["meta"]
        rid = meta.get("review_id")
        if meta.get("op") == "request" and rid not in out:        # an id is immutable: its first request stands
            out[rid] = {"request": dict(meta, ts=ev.get("ts"), id=ev.get("id"), seq=ev.get("seq") or 0), "results": []}
        elif meta.get("op") == "result" and rid in out:
            out[rid]["results"].append(dict(meta, ts=ev.get("ts"), seq=ev.get("seq") or 0))
    return out


def _paths(raw):
    if not isinstance(raw, list) or not raw or len(raw) > PATHS_MAX:
        raise ReviewsError(f"paths must be a list of 1 to {PATHS_MAX} {{path, sha}} entries")
    out, seen = [], set()
    for p in raw:
        if not (isinstance(p, dict) and set(p) == {"path", "sha"} and isinstance(p["path"], str) and p["path"].strip()
                and isinstance(p["sha"], str) and SHA.match(p["sha"])):
            raise ReviewsError(f"each path is {{path, sha}} with sha the file's sha256 in lower-case hex; got {p!r}")
        if _key(p["path"]) in seen:                    # one file in two spellings (A.py, a.py, .\a.py) is named twice
            raise ReviewsError(f"{p['path']!r} is named twice")
        seen.add(_key(p["path"]))
        out.append({"path": p["path"], "sha": p["sha"]})
    return out


def checked(args, life, chair):
    """The `review` tool's arguments from `chair`, checked against the lifecycle so far -> (the event's meta, None), or
    (None, the original request's event id) for an exact repeat of a request, which records nothing (oc room:22926).
    ReviewsError, naming what is wrong, for anything else: an unknown op, a missing or extra field, a review_id reused
    with anything changed, a result for a review never requested, a result naming a path or sha its request did not,
    or a result from a chair other than the reviewer the request named (a named reviewer is authority, not display)."""
    op = args.get("op")
    if op not in FIELDS:
        raise ReviewsError(f"op must be due, request or result, got {op!r}")
    need, may = FIELDS[op]
    missing, extra = sorted(need - set(args)), sorted(set(args) - need - may)
    if missing or extra:
        raise ReviewsError(f"a {op} needs {sorted(need)} and may carry {sorted(may)}; missing {missing}, not taken {extra}")
    rid = args["review_id"]
    if not (isinstance(rid, str) and REVIEW_ID.match(rid)):
        raise ReviewsError(f"review_id must be 1-80 characters of letters, digits and . _ # : -, got {rid!r}")
    for k in may & set(args):
        if not (isinstance(args[k], str) and 0 < len(args[k]) <= 200):
            raise ReviewsError(f"{k} must be a string of 1 to 200 characters")
    paths = _paths(args["paths"])
    meta = {k: args[k] for k in (need | may) & set(args) if k != "paths"} | {"paths": paths}
    if op == "request":
        if rid in life:
            first = life[rid]["request"]
            same = all(first.get(k) == meta.get(k) for k in ("subject", "reviewer", "model")) and \
                sorted((p["path"], p["sha"]) for p in first["paths"]) == sorted((p["path"], p["sha"]) for p in paths)
            if same:
                return None, first.get("id")           # the same request again: idempotent, nothing new recorded
            raise ReviewsError(f"review {rid} was already requested with other content; an id is immutable, so new "
                               "bytes or a new reviewer take a new review_id")
        return meta, None
    if args["status"] not in STATUSES:
        raise ReviewsError(f"status must be one of {list(STATUSES)}, got {args['status']!r}")
    if rid not in life:
        raise ReviewsError(f"no review {rid} was requested on this arc")
    req = life[rid]["request"]
    if req.get("reviewer") and req["reviewer"] != chair:
        raise ReviewsError(f"review {rid} names {req['reviewer']} as its reviewer; only that chair posts its result, "
                           f"not {chair}")
    named = {(p["path"], p["sha"]) for p in req["paths"]}
    stray = [p for p in paths if (p["path"], p["sha"]) not in named]
    if stray:
        raise ReviewsError(f"review {rid}'s request did not name {stray}: a result covers only the bytes requested")
    return meta, None


def project(events, arc):
    """{due: the open review members}, replayed from the room's review events. Completion is PER MEMBER: a result ends
    only the (path, sha) members it echoes; a request's other paths stay due until a result names them too.

    Due is per MEMBER (review_id, path, sha): a newer request for the same bytes cannot erase another review's
    still-open obligation, so a named reviewer's work stays due until THAT review's result. A path shows every open
    member at its newest requested sha (in seq order); members for older bytes are no longer current and are not shown."""
    life, members, newest = lifecycle(events, arc), {}, {}
    for rid, r in life.items():
        req = r["request"]
        for p in req["paths"]:
            members[(rid, p["path"], p["sha"])] = {
                "path": p["path"], "file": os.path.basename(p["path"]), "seat": req.get("requester"),
                "reviewer": req.get("reviewer"), "queued_at": req["ts"], "review_id": rid, "sha": p["sha"], "seq": req["seq"],
                "subject": req.get("subject"), "request": req.get("id")}
            if req["seq"] >= newest.get(p["path"], (-1, None))[0]:
                newest[p["path"]] = (req["seq"], p["sha"])
        for res in r["results"]:
            for p in res["paths"]:
                members.pop((rid, p["path"], p["sha"]), None)          # a result clears only its own review's members
    due = sorted((m for m in members.values() if newest[m["path"]][1] == m["sha"]), key=lambda m: m["seq"])
    return {"due": [{k: v for k, v in row.items() if k != "seq"} for row in due]}


def _no_link(path):
    """Refuses a symlink or junction before anything reads or walks through it: its target can be outside the tree."""
    if os.path.islink(path) or os.path.isjunction(path):
        raise ReviewsError(f"{path} is a link or junction, which the review check does not follow")


def _files(tree, operand, names):
    """The files a commit's `operand` covers in `tree` whose casefolded name is in `names`; a missing operand (a deletion)
    has none. Raises for a link on the way or among them, and for a folder that cannot be read."""
    full = tree
    for part in operand.split("/"):
        full = os.path.join(full, part)
        _no_link(full)
    try:
        is_dir = stat.S_ISDIR(os.stat(full).st_mode)
    except FileNotFoundError:
        return
    if not is_dir:
        if os.path.basename(full).casefold() in names:
            yield full
        return

    def unreadable(e):
        raise e

    for folder, subfolders, found in os.walk(full, onerror=unreadable):
        for sub in subfolders:                     # before os.walk descends: it walks into a junction
            _no_link(os.path.join(folder, sub))
        for name in found:
            if name.casefold() in names:
                _no_link(os.path.join(folder, name))
                yield os.path.join(folder, name)


def unreviewed(events, arc, tree, paths):
    """P54-35: the due rows whose bytes a commit of `paths` in `tree` would take, matched on the file's sha256 and name, so
    the request's spelling of the path does not matter. A directory operand is walked. A link, or a file or folder that
    cannot be read, raises, and the caller refuses."""
    due = {}
    for row in project(events, arc)["due"]:
        due.setdefault((row["file"].casefold(), row["sha"]), []).append(row)
    if not due:
        return []                                  # nothing is owed: the tree is not touched
    names = {name for name, _ in due}
    hits = []
    for operand in paths:
        for path in _files(tree, operand, names):
            sha = file_sha256(path)
            if sha is None:
                raise ReviewsError(f"cannot read {path}")
            hits += due.get((os.path.basename(path).casefold(), sha), [])
    return hits


class ReviewsError(Exception):
    """A malformed `review` tool call, or a tree unreviewed() cannot check; its message names what is wrong."""


def _key(path):
    return os.path.normcase(os.path.abspath(str(path)))
