"""P57-8 / P57-7: what in a `_scratch` folder does tracked code still name? Read-only; it moves and deletes nothing.

    python tools/scratch_deps.py <folder>                         one row per file: REFERENCED, CITED or unreferenced
    python tools/scratch_deps.py <folder> --closeout [--keep a,b]  an item's closeout lists: PROTECTED, KEPT, REFERENCED, DISPOSABLE

The folder is a `_scratch` folder of this repo, absolute or relative to the repo root (the item's own is `_scratch/<chair>/<item>`).

A file is NAMED when a tracked text file holds its repo-relative path (either slash, or the doubled backslash of a string literal), or the path of
a directory above it down to the folder's top level. REFERENCED: a tracked file other than a document names it. CITED: only a .md or canon/ file
does. This finds LITERAL names only, so "unreferenced" is an aid to the owner's judgement and never a licence to delete. A tracked file naming
the folder itself blocks every entry in it. A path built at run time, or named in untracked text, is invisible here.

Blind spots, by design (no parser or inference is added for them): a name is read as `_scratch` followed by letters, digits, `_`, `.` and `-` only, so
a literal holding a space or other punctuation is cut short at it; a partial or generated filename (a prefix, a glob, a format string) is not an
exact literal and names nothing; a directory is never named for its own sake, so an empty one is invisible to a reference. A tracked file over 2 MB,
or one whose first 4 KB holds a NUL byte, is skipped unread.

Exit 0 when nothing is named; 1 when a file is REFERENCED or CITED (resolve it first: migrate it, or flag it kept); 2 on a bad argument.
With `--closeout`, exit 1 means an entry that is neither PROTECTED nor KEPT is still named (it is listed REFERENCED). Each entry is in one list, the
first that fits: PROTECTED, KEPT, REFERENCED, DISPOSABLE, so `--keep` outranks a reference. Names match without regard to case on Windows.
It prints a `trash source=` line for each DISPOSABLE entry, or one for the whole folder when every entry is disposable and the folder is an item's
own, `_scratch/<chair>/<item>` (its leaf is the item, so the Desk's delete card shows it). Any other folder gets one line per entry. An entry that is
not named by the item's prefix is warned about when it is one of several.
"""
import argparse
import collections
import os
import pathlib
import re
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRATCH = "_scratch"
MAX_BYTES = 2_000_000
TOKEN = re.compile(r"_scratch(?:/[\w.\-]+)*")
# Never disposable, relative to the repo root: the worktrees, the QCA venv, the chairs tripwire, handoffs until acked, the Desk's seam receipts, open push
# bundles, the daemon's log (orch room:1702533), and any `misc` folder (scratch with no item).
PROTECTED = ("_scratch/wt", "_scratch/qc", "_scratch/chairs", "_scratch/handoff", "_scratch/desk", "_scratch/push-bundles", "_scratch/room.log")


def norm(text):
    return text.replace("\\\\", "/").replace("\\", "/").lower()


def fold(name):
    """The one name normalisation for `--keep`: case-insensitive on Windows, exact elsewhere."""
    return os.path.normcase(name)


def tracked(repo):
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def index(repo):
    """{token: [(tracked file, line), ...]} for every `_scratch/...` token in a tracked text file."""
    found = collections.defaultdict(list)
    for rel in tracked(repo):
        path = repo / rel
        try:
            if path.stat().st_size > MAX_BYTES:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\0" in raw[:4096]:
            continue
        for n, line in enumerate(norm(raw.decode("utf-8", "replace")).splitlines(), 1):
            for token in TOKEN.findall(line):
                found[token.rstrip(".-")].append((rel, n))
    return found


def is_doc(rel):
    return rel.endswith(".md") or rel.startswith("canon/")


def relative(repo, path):
    return pathlib.Path(path).resolve().relative_to(repo).as_posix()


def named_by(found, repo, folder, file):
    """[(kind, consumer file, line, the name matched)] for tracked text naming `file` or a directory of it inside `folder` (the folder itself excluded)."""
    parts = [relative(repo, file)]
    top = relative(repo, folder)
    while parts[-1].lower() != top.lower() and "/" in parts[-1]:
        parts.append(parts[-1].rsplit("/", 1)[0])
    return [("CITED" if is_doc(rel) else "REFERENCED", rel, n, form.lower()) for form in parts[:-1] for rel, n in found.get(form.lower(), [])]


def folder_hits(found, repo, folder):
    top = relative(repo, folder).lower()
    return [] if top == SCRATCH else [("CITED" if is_doc(rel) else "REFERENCED", rel, n, top) for rel, n in found.get(top, [])]


def protected(repo, path):
    rel = relative(repo, path).lower()
    segments = rel.split("/")
    return any(rel == p or rel.startswith(p + "/") for p in PROTECTED) or "misc" in segments or ".git" in segments or os.path.islink(path)


def target(args):
    """(repo, folder, folder relative to the repo, None), or (None, None, None, the refusal)."""
    repo = pathlib.Path(args.repo).resolve()
    folder = pathlib.Path(args.folder if os.path.isabs(args.folder) else repo / args.folder).resolve()
    try:
        top = relative(repo, folder)
    except ValueError:
        return None, None, None, f"REFUSED: {folder} is not inside {repo}"
    if not (top == SCRATCH or top.startswith(SCRATCH + "/")) or not folder.is_dir():
        return None, None, None, f"REFUSED: {args.folder} must be an existing folder under {SCRATCH}/"
    return repo, folder, top, None


def print_rows(repo, top, files, named):
    """One row per file; a directory named in tracked text is ONE row with a count, not one per file under it. -> 1 when anything is named."""
    folders = {}
    for p in files:
        own = relative(repo, p).lower()
        hits = sorted(named[p], key=lambda h: (h[0] != "REFERENCED", h[3] != own))     # a source reference, then the file's own name, lead
        if hits and hits[0][3] != own:
            row = folders.setdefault(hits[0][3], [hits[0][0], 0, hits[0]])
            row[1] += 1
            continue
        kind = hits[0][0] if hits else "unreferenced"
        by = "  <- " + ", ".join(f"{rel}:{n}" for _, rel, n, _f in hits[:3]) if hits else ""
        print(f"{kind:<12} {relative(repo, p)}{by}")
    for form, (kind, count, first) in sorted(folders.items()):
        print(f"{kind:<12} {form}/ ({count} files)  <- {first[1]}:{first[2]}")
    print(f"{len(files)} files in {top}: {sum(1 for p in files if named[p])} named by tracked text")
    return int(any(named.values()))


def classify(repo, folder, files, named, keep):
    """Each top-level entry in exactly one list, the first that fits: PROTECTED, KEPT, REFERENCED (with who names it), DISPOSABLE."""
    lists = {"PROTECTED": [], "KEPT": [], "REFERENCED": [], "DISPOSABLE": []}
    for entry in sorted(folder.iterdir()):
        under = [p for p in files if p == entry or entry in p.parents]
        hits = [h for p in under for h in named[p]]
        if protected(repo, entry) or any(protected(repo, p) for p in under):         # one protected file below keeps the whole entry
            lists["PROTECTED"].append((entry, ""))
        elif fold(entry.name) in keep:
            lists["KEPT"].append((entry, ""))
        elif hits:
            kind = "REFERENCED" if any(h[0] == "REFERENCED" for h in hits) else "CITED"
            lists["REFERENCED"].append((entry, f"{kind} by " + ", ".join(sorted({f"{rel}:{n}" for _, rel, n, _f in hits})[:3])))
        else:
            lists["DISPOSABLE"].append((entry, ""))
    return lists


def print_closeout(top, folder, lists, keep):
    """The four lists, the `--keep` names that are not there, and the trash lines. -> 1 when an unkept, unprotected entry is still named."""
    for name, rows in lists.items():
        print(f"{name} ({len(rows)})")
        for entry, why in rows:
            print(f"  {entry.name}{'  ' + why if why else ''}")
    missing = sorted(keep - {fold(e.name) for e in folder.iterdir()})
    if missing:
        print("WARNING: --keep names not in the folder: " + ", ".join(missing))
    disposable = lists["DISPOSABLE"]
    is_item = len(top.split("/")) == 3                  # _scratch/<chair>/<item>: the only folder whose leaf names an item
    everything = is_item and disposable and len(disposable) == len(list(folder.iterdir()))
    for entry, _ in ([(folder, "")] if everything else disposable):
        print(f"trash source={entry}")
    bare = [e.name for e, _ in disposable if not e.name.lower().startswith(folder.name.lower())]
    if bare and not everything:
        print(f"WARNING: no item prefix `{folder.name}`, so the Desk's delete card will not show the item: " + ", ".join(bare))
    return int(bool(lists["REFERENCED"]))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="scratch_deps", allow_abbrev=False)
    ap.add_argument("folder")
    ap.add_argument("--closeout", action="store_true")
    ap.add_argument("--keep", default="")
    ap.add_argument("--repo", default=str(REPO))
    args = ap.parse_args(argv)
    repo, folder, top, refusal = target(args)
    if refusal:
        print(refusal)
        return 2
    found = index(repo)
    whole = folder_hits(found, repo, folder)
    files = sorted(p for p in folder.rglob("*") if p.is_file() or p.is_symlink())
    named = {p: (named_by(found, repo, folder, p) + whole) for p in files}
    if not args.closeout:
        return print_rows(repo, top, files, named)
    keep = {fold(k.strip()) for k in args.keep.split(",") if k.strip()}
    return print_closeout(top, folder, classify(repo, folder, files, named, keep), keep)


if __name__ == "__main__":
    sys.exit(main())
