"""One changelog file per observed move of main, derived from git and the room log (oc#119).

The last rendered event is the durable cursor. A new installation records a baseline at
the current HEAD; a restart resumes from that event, so a failed write is retried by the
next ordinary board pass. The room writes the file; the Desk folds it into a later landing.
The file is a bounded export of git plus the arc's `change` rows (oc#188); the room's log is the record. Every section
is held to its own bytes and ends in a pointer when it overflows, so a render never fails on size and never retries.
Completed lists (oc#177) render last, in their own reserved share, cut with a room:N pointer.
"""
import hashlib
import os
import pathlib
import subprocess

from . import canon, config, db, ledger, registry

MAX_BYTES = 20_480
BASELINE = "changelog_baseline"
RENDERED = "changelog_rendered"
LIST_DONE = "list_done"
LISTS_BYTES = 8_192
COMMITS_BYTES, PATHS_BYTES = 6_144, 3_072  # oc#188: what git contributes; the change rows take the rest, under the cap
POINTER_RESERVE = 120                      # one "…K more" line, by construction shorter
TAIL_RESERVE = 200                         # room for both "…K more" lines


class ChangelogError(RuntimeError):
    """A render that cannot prove its source or result. `code` is git's exit code when git itself said no."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def _cut(text, n):
    """One line of at most n chars: a comment can't break the list or inject a heading into canon."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _lines(lines):
    return "".join(f"{line}\n" for line in lines).encode("utf-8")


def _size(lines):
    return len(_lines(lines))


def _section(title, items, budget, more):
    """`title` and as many of `items` as fit `budget` bytes (a pointer line reserved), then one pointer naming the count
    left out. An item too big for the whole budget is left out like the rest; nothing here raises.
    -> (lines, how many items shown)."""
    out, room = [title], budget - POINTER_RESERVE - _size([title])
    shown = 0
    for item in items:
        room -= _size([item])
        if room < 0:
            break
        out.append(item)
        shown += 1
    if shown < len(items):
        out.append(f"- …{len(items) - shown} {more}")
    elif not items:
        out.append("(none)")
    return out, shown


def _lists_section(lists, budget):
    """The Lists section in at most budget bytes: (bytes, ids shown, first list id not shown or None)."""
    head = _lines(["", "## Lists completed"])
    if not lists:
        none = head + _lines(["(none)"])
        return (none if len(none) <= budget else b""), [], None
    limit = budget - TAIL_RESERVE
    if len(head) > limit:
        return b"", [], lists[0]["id"]
    out, shown = head, []
    for i, e in enumerate(lists):
        m, later = e["meta"], lists[i + 1:]
        items = m.get("items") or []
        states = [it.get("state") for it in items]
        header = _lines([f"- {_cut(m.get('title'), 120)} · list {_cut(m.get('id'), 60)} · by "
                         f"{_cut(m.get('publisher'), 60)} · {states.count('complete')} complete · "
                         f"{states.count('defer')} deferred · {states.count('dismiss')} dismissed · {e['id']}"])
        if len(out) + len(header) > limit:
            return out + _lines([f"- …{len(lists) - i} more lists; full at {e['id']}"]), shown, e["id"]
        out += header
        shown.append(e["id"])
        for j, it in enumerate(items):
            comment = _cut(it.get("comment"), 240)
            rows = [f"  {j + 1}. [{it.get('state')}] {_cut(it.get('lede'), 120)}"]
            rows += [f"     {comment}"] if comment else []
            if len(out) + len(_lines(rows)) > limit:
                out += _lines([f"  …{len(items) - j} more items; full at {e['id']}"])
                if later:
                    out += _lines([f"- …{len(later)} more lists; full at {later[0]['id']}"])
                return out, shown, later[0]["id"] if later else None
            out += _lines(rows)
    return out, shown, None


def git(repo, *args):
    """git's stdout in `repo`; a failure or a nonzero exit raises ChangelogError naming the command."""
    try:
        done = subprocess.run(["git", *args], cwd=repo, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ChangelogError(f"git {args[0]}: {e}") from e
    if done.returncode:
        reason = done.stderr.decode("utf-8", "replace").strip()[-300:]
        raise ChangelogError(f"git {args[0]} exited {done.returncode}: {reason}", done.returncode)
    return done.stdout.decode("utf-8", "replace")


def window_base(repo, old, head):
    """Where the window of a move of main starts (oc#293): `old` when it is an ancestor of `head`, else the merge-base of the
    two, because main was rewritten (a fresh commit amended) after `old` was seen. --is-ancestor's exit 1 is that valid
    answer; a missing object, a timeout or no merge-base is some other failure and raises."""
    try:
        git(repo, "merge-base", "--is-ancestor", old, head)
        return old
    except ChangelogError as e:
        if e.code != 1:
            raise
    return git(repo, "merge-base", old, head).strip()


def has_git(repo):
    """A git project: `.git` as a checkout's directory or a worktree's file. A folder with neither has no main to render, so
    the room builds no Watch for it rather than fail `git rev-parse` on every board pass."""
    return (pathlib.Path(repo) / ".git").exists()


def pass_safely(watch, store):
    """Keep a failed render on its own error key; the board and Desk are already published."""
    try:
        result = watch.pass_()
        store.set_error("changelog", None)
        return result
    except Exception as e:                 # noqa: BLE001 — the next board pass retries the same boundary
        store.set_error("changelog", f"{type(e).__name__}: {e}")
        return None


class Watch:
    def __init__(self, log, store, repo=None, arc=None):
        self.log, self.store = log, store
        self.repo = pathlib.Path(repo or config.PROJECT_DIR)
        self.arc = arc or config.ROOM_ARC
        self._last_refstamp = object()

    def _refstamp(self):
        """The two local files that can hold main; unchanged means no git process this pass."""
        def stamp(path):
            try:
                st = os.stat(path)
            except FileNotFoundError:
                return None
            return st.st_mtime_ns, st.st_size, st.st_ino
        gitdir = self.repo / ".git"
        return stamp(gitdir / "refs" / "heads" / "main"), stamp(gitdir / "packed-refs")

    def _git(self, *args):
        return git(self.repo, *args)

    def _marker(self):
        marks = self.store.bucket(("event", BASELINE), ("event", RENDERED))
        return next((e for e in reversed(marks) if e.get("arc") == self.arc), None)

    def _cursor(self):
        return self.log.head()

    def _commits(self, old, head):
        if old == head:
            return []                    # a pure rewind: head is an ancestor of the last render, nothing new in the window
        lines = self._git("log", "--reverse", "--format=%H%x09%s", f"{old}..{head}").splitlines()
        commits = [line.split("\t", 1) for line in lines]
        if not commits or any(len(c) != 2 for c in commits):
            raise ChangelogError(f"main moved {old}..{head} but git returned no usable commits")
        return commits

    def _render(self, old, head, commits, rows, start, through, was=None):
        """The file: git's commits and paths plus the change rows of the window, each section held to its own bytes so
        the whole stays under MAX_BYTES with the Lists section's share reserved. A section that doesn't fit ends in one
        pointer line at the row view, where the database holds the rest. `old` is the window's start; `was` is the last
        render's head when main was rewritten past it (oc#293). -> (date, bytes, ids of the rows shown)."""
        date = self._git("show", "-s", "--format=%cI", head).strip()[:10]
        if len(date) != 10 or date[4] != "-" or date[7] != "-":
            raise ChangelogError(f"git gave no commit date for {head}")
        paths = [p for p in self._git("diff", "--name-only", "-z", old, head).split("\0") if p]
        top = [f"# Changelog · {date} · main {old[:12]}..{head[:12]}",
               f"Room log rows ({start}, {through}], {len(rows)} change rows. Generated by the room (oc#119, oc#188).", ""]
        if was and was != old:
            top[1:1] = [f"Main was rewritten: this window starts at the merge-base {old[:12]}; the last render was of {was[:12]}."]
        used = _size(top)
        out = list(top)
        for title, items, budget, more in (
                ("## Landed commits", [f"- `{sha}` · {_cut(subject, 300)}" for sha, subject in commits], COMMITS_BYTES,
                 "commits omitted: `git log` has them"),
                ("## Changed paths", [f"- `{p}`" for p in paths], PATHS_BYTES, "paths omitted: `git diff --name-only`")):
            block, _ = _section(title, items, budget, more)
            out += [*block, ""]
            used += _size(block) + 1
        lines = [f"- {r['id']} · {r['chair']}" + (f" g{r['generation']}" if r["generation"] is not None else "")
                 + f" · {r['line']} · " + (f"`{r['sha'][:12]}`" if r["sha"] else "unlanded")
                 + (f" · {_cut(r['key'] or ', '.join(r['files']), 120)}" if r["key"] or r["files"] else "")
                 for r in rows]
        block, shown = _section("## Changes", lines, MAX_BYTES - LISTS_BYTES - used, "rows omitted: `rows kind=change`")
        out += block
        return date, _lines(out), [r["id"] for r in rows[:shown]]

    def pass_(self):
        stamp = self._refstamp()
        if stamp == self._last_refstamp:
            return None
        head = self._git("rev-parse", "--verify", "refs/heads/main").strip()
        mark = self._marker()
        if mark is None:
            db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                      body=f"changelog baseline at main {head}",
                      meta={"event": BASELINE, "head": head, "through": self._cursor()})
            self._last_refstamp = stamp
            return None
        old, start = mark["meta"]["head"], mark["meta"]["through"]
        if head == old:
            self._last_refstamp = stamp
            return None
        base = window_base(self.repo, old, head)
        commits = self._commits(base, head)
        source = self.log.since(start)
        through = max((ledger._rowid(e) or 0 for e in source), default=start)
        # The rows come from the same durable slice that sets `through`, never from the Store: a change committed before its
        # live-view update failed is in the log, and must not fall outside every window. A landing mark of a row in the
        # window is itself after `start`, so the slice holds it.
        named = lambda name: [e for e in source if (e.get("meta") or {}).get("event") == name]      # noqa: E731
        rows = ledger.fold_change_rows(named(ledger.CHANGE), named(ledger.LANDED), self.arc)
        lists = [e for e in source if e.get("arc") == self.arc and e.get("from") == "room"
                 and (e.get("meta") or {}).get("event") == LIST_DONE]
        date, data, row_ids = self._render(base, head, commits, rows, start, through, was=old)
        section, shown, omitted = _lists_section(lists, min(LISTS_BYTES, MAX_BYTES - len(data)))
        data += section
        if len(data) > MAX_BYTES:                # the section budgets make this unreachable; a broken invariant is loud
            raise ChangelogError(f"changelog for {head} broke its own budget: {len(data)} bytes, over {MAX_BYTES}")
        suffix = "" if registry.shared_role(self.repo, self.arc) == "sole" else "_" + registry.tag_of({"arc": self.arc})
        path = self.repo / "canon" / "changelog" / f"CHANGELOG_{date}_{head}{suffix}.md"
        canon.write_atomic(str(path), data)
        reread = path.read_bytes()
        if reread != data or any(f"- {i} ·".encode("utf-8") not in reread for i in row_ids):
            raise ChangelogError(f"{path}: reread differs or a change row id is missing")
        if any(f"· {ref}\n".encode("utf-8") not in reread for ref in shown):
            raise ChangelogError(f"{path}: a shown list id is missing")
        sha = hashlib.sha256(reread).hexdigest()
        db.record(self.log, self.store, frm="room", to=["room"], kind="system", arc=self.arc,
                  body=f"changelog rendered {path}: {len(commits)} commits, {len(rows)} change rows "
                       f"({len(row_ids)} shown), {len(shown)} of {len(lists)} lists, sha256 {sha}"
                       + (f"; main was rewritten: window starts at {base[:12]}, the last render was {old[:12]}" if base != old else ""),
                  meta={"event": RENDERED, "path": str(path), "old": old, "base": base, "head": head,
                        "start": start, "through": through, "count": len(rows), "rows_shown": len(row_ids),
                        "commits": len(commits), "lists": len(lists), "lists_shown": len(shown), "lists_omitted_from": omitted,
                        "sha256": sha})
        self._last_refstamp = stamp
        return {"path": str(path), "start": start, "through": through, "count": len(rows),
                "lists": len(lists), "lists_shown": len(shown), "sha256": sha}
