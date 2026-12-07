"""P52-3: what a board is about. Resolves a request (the plan, commits, a pull request, or the working files) to
immutable ids once, captures a working snapshot without staging or touching the checkout, and reports what moving a
board to the new pins does to its source references.

    targets = codeboard_targets.Targets(boards, source, remote)
    targets.handlers()          # target.resolve
    targets.head(ctx)           # the project's current commit as a Rev: reads only, captures and writes nothing"""
import hashlib
import os
import secrets

from . import codeboard_model as model, projectmap
from .codeboard_source import FILE_CAP, View, commit_id, fence, git, lines_of, readable, refuse

SNAPSHOT_CAP = 32 * 1024 * 1024
NAMED = 5
EOL_ATTRS = ("text", "eol", "filter", "crlf", "working-tree-encoding")
TRUE = (b"true", b"yes", b"on", b"1", b"input")        # the core.autocrlf values under which check-in converts


def _within(path, root):
    return os.path.normcase(os.path.realpath(path)).startswith(os.path.normcase(os.path.realpath(root)) + os.sep)


def _listed(paths):
    more = len(paths) - NAMED
    return ", ".join(paths[:NAMED]) + (f" and {more} more" if more > 0 else "")


def _eol_rules(root, paths):
    """{path: "text" | "auto" | "keep" | "unknown"}: what git itself does to the path's CRLF at check-in. Only
    attributes and core.autocrlf are read, so no clean or process filter runs. "unknown": something else has a say."""
    if not paths:
        return {}
    autocrlf = git(root, "config", "--get", "core.autocrlf", ok=(0, 1)).strip().lower() in TRUE
    asked = "".join(f"{path}\0" for path in paths).encode("utf-8")
    fields = git(root, "check-attr", "-z", "--stdin", *EOL_ATTRS, stdin=asked).decode("utf-8", "replace").split("\0")
    found = {(path, name): value for path, name, value in zip(fields[::3], fields[1::3], fields[2::3])}
    rules = {}
    for path in paths:
        text, eol, *other = (found[path, name] for name in EOL_ATTRS)
        if any(value != "unspecified" for value in other):
            rules[path] = "unknown"
        elif text != "unspecified":
            rules[path] = {"set": "text", "auto": "auto", "unset": "keep"}.get(text, "unknown")
        elif eol != "unspecified":
            rules[path] = "text" if eol in ("lf", "crlf") else "unknown"
        else:
            rules[path] = "auto" if autocrlf else "keep"
    return rules


def _checked_in(data, rule, was):
    """The working bytes with the line endings check-in would store. `was` is the committed file, if there is one:
    under "auto" git leaves a file alone that looks binary or whose committed copy already holds CRLF."""
    if rule == "auto":
        if b"\0" in data or data.count(b"\r") != data.count(b"\r\n") or \
                (was and (was.status == "too_large" or b"\r\n" in was.data)):
            return data
    elif rule != "text":
        return data
    return data.replace(b"\r\n", b"\n")


class Targets:
    def __init__(self, boards, source, remote):
        self.boards, self.source, self.remote = boards, source, remote

    def handlers(self):
        return {"target.resolve": self.resolve}

    def head(self, ctx):
        repo, root = self.source.project(ctx)
        return {"repo": repo, "commit": self._commit(root, "HEAD")}

    def _commit(self, root, name):
        found = commit_id(root, name)
        if found is None:
            refuse("not_found", f"no commit '{name}' in the repository")
        return found

    def resolve(self, ctx, args):
        """A write: a working snapshot is captured, and the answer is the same on a retry."""
        def prepare():
            repo, root = self.source.project(ctx)
            request, capture, notes = args["request"], None, []
            if request["kind"] == "plan":
                target, pins = {"kind": "plan"}, {"head": self.head(ctx)}
            elif request["kind"] == "commits":
                target, pins = {"kind": "commits"}, {}
                for side in ("base", "head"):
                    if side in request:
                        target[side] = self._commit(root, request[side])
                        target[side + "Ref"] = request[side]
                        pins[side] = {"repo": repo, "commit": target[side]}
            elif request["kind"] == "pr":
                target, notes = self.remote.pull_request(repo, str(root), request["number"])
                pins = {side: {"repo": repo, "commit": target[side]} for side in ("base", "head")}
            else:
                snapshot = secrets.token_hex(16)
                manifest, contents, notes = self._capture(str(root), request)
                capture = (snapshot, manifest, contents)
                target = {"kind": "snapshot", "snapshot": snapshot}
                if "worktree" in request:
                    target["worktree"] = request["worktree"]
                pins = {"base": {"repo": repo, "commit": manifest["base"]}, "head": {"repo": repo, "snapshot": snapshot}}
            report = self._report(ctx, args, str(root), pins, capture) if "boardId" in args else []

            def work(tx, event):
                if capture:
                    self.boards.save_snapshot(tx, ctx, capture[0], repo, capture[1], capture[2].values())
                return {"target": target, "pins": pins, "report": report, "notes": notes}
            return work
        return self.boards.write(ctx, "target.resolve", args, prepare)

    def _capture(self, root, request):
        """-> (manifest, {sha256: content}, notes) of the working files that differ from HEAD. Untracked files are
        taken only when named."""
        if "worktree" in request:
            try:
                root = str(projectmap.locate(root, request["worktree"]))
            except ValueError as e:
                refuse("not_found", str(e))
            except projectmap.GitError as e:
                refuse("unavailable", str(e))
        base = self._commit(root, "HEAD")
        tracked, untracked = [], []
        for record in git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").split(b"\0"):
            if record:
                (untracked if record[:2] == b"??" else tracked).append(record[3:].decode("utf-8", "replace"))
        include = sorted(set(request.get("includeUntracked", [])))
        for path in include:
            fence(root, path)
            if path not in untracked:
                refuse("invalid", f"'{path}' is not an untracked file there")
        entries, contents, left_out, as_is, total = {}, {}, [], [], 0
        shown = [p for p in tracked if readable(root, p)]
        committed = self.source.load(View(root, base), shown)
        rules = _eol_rules(root, shown + include)
        for path in tracked + include:
            full, why = os.path.join(root, path), None
            if path in tracked and not readable(root, path):
                why = "withheld: a credential file, a room secret or a refused path form"
            elif not os.path.lexists(full):
                entries[path] = None
                continue
            elif not _within(full, root):
                if path in include:
                    refuse("forbidden", f"'{path}' leads outside the checkout")
                why = "a link out of the checkout"
            elif os.path.islink(full) or not os.path.isfile(full):
                why = "not a regular file"
            if why:
                entries[path] = {"detail": why}
                left_out.append(path)
                continue
            size = os.path.getsize(full)
            if size > FILE_CAP:
                entries[path] = {"size": size}
                continue
            with open(full, "rb") as f:
                data = f.read()
            if rules[path] == "unknown" and b"\r\n" in data:
                as_is.append(path)
            data = _checked_in(data, rules[path], committed.get(path))     # a checkout's line endings are not an edit
            total += len(data)
            if total > SNAPSHOT_CAP:
                refuse("invalid", f"the working changes are over the {SNAPSHOT_CAP // (1024 * 1024)} MB snapshot cap")
            digest = hashlib.sha256(data).hexdigest()
            contents[digest] = data
            entries[path] = {"sha256": digest, "size": len(data)}
        if commit_id(root, "HEAD") != base:
            refuse("conflict", "the checkout moved while it was captured; resolve again")
        notes = []
        if len(untracked) > len(include):
            notes.append(f"{len(untracked) - len(include)} untracked file(s) not included")
        if left_out:
            notes.append(f"not captured: {_listed(left_out)}")
        if as_is:
            notes.append(f"line endings kept as on disk: {_listed(as_is)}")
        return {"base": base, "files": entries, "untracked": include}, contents, notes

    def _report(self, ctx, args, root, pins, capture):
        """AnchorChecks for the board's references that would follow its pins: those with no pin of their own."""
        wanted = {key: args[key] for key in ("boardId", "version") if key in args}
        document = self.boards.get(ctx, wanted)["record"]["document"]
        views, report = {}, []
        for found in model.source_refs(document):
            ref, side = found["ref"], found["ref"]["side"]
            if "pin" in ref or found["pin"] != document["pins"].get(side):
                continue
            if side not in views and side in pins:
                views[side] = View(root, capture[1]["base"], capture[1]["files"], frozenset(capture[1]["untracked"]),
                                   capture[2].__getitem__) if "snapshot" in pins[side] else \
                    self.source.view(ctx, pins[side])
            report.append({"owner": found["owner"], "ref": ref, **self._check(ctx, found, views.get(side))})
        return report

    def _check(self, ctx, found, view):
        ref = found["ref"]
        if view is None:
            return {"status": "missing"}
        now = self.source.load(view, [ref["path"]])[ref["path"]]
        if now.status != "ok":
            return {"status": "missing"}
        try:
            was, _ = self.source.span(self.source.view(ctx, found["pin"]), ref)
        except model.CodeboardError as e:
            if e.code != "not_found":                   # the old pin is gone: one anchor's finding, not the report's
                raise
            was = None
        if was is None:
            return {"status": "changed"}
        lines = [line.rstrip("\r\n") for line in lines_of(now)]
        size, start = len(was), ref["startLine"] - 1
        at = [i for i in range(len(lines) - size + 1) if lines[i:i + size] == was]
        if start in at:
            return {"status": "unchanged"}
        if len(at) != 1:                                # gone, or in several places: nothing says which one moved
            return {"status": "changed"}
        moved = {key: value for key, value in ref.items() if key != "quote"}
        return {"status": "moved", "suggested": dict(moved, startLine=at[0] + 1, endLine=at[0] + size)}
