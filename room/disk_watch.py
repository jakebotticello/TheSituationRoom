"""P36-16: the disk reading for the Steward's watch. Measures only; the poller, the once-per-episode alert state and the
phone text belong to steward_watch.

One reading walks every registered room's `project_dir` and `room_home` whole with os.scandir: lstat sizes only, no file
is opened, and no symlink or junction is followed. Rows that share a project_dir (or nest one in another) are ONE physical
tree and give one measure. Gitignored `_scratch` and trash count: the walk knows nothing of git.

A `state` folder under a room home is walked and counted in the total, but only its first-level name and one aggregate size
are kept: nothing below it leaves the walk, so no filename from it can reach an event or a phone line. The top folders named
in a measure are the directory names one level under a root.

Each survey yields one Measure per key (size, growth, and one per drive), always, whether or not it crosses: steward_watch
decides crossing and re-arm, and `readings` hands it the Measures as its own Reading rows. The growth baseline is in memory, so a restart costs one window of growth detection.
Limits: logical bytes (st_size), not allocated clusters; a folder that will not list is counted in `unreadable` and walked
no further; the walk is not atomic, so a tree that is changing is a snapshot.
"""
import os
import shutil
import stat
import time
from collections import deque, namedtuple

from . import config, registry, steward_watch

GB = 1024 ** 3
TOP_N = 5
WINDOW_S = 75 * 60            # growth is measured against the oldest sample inside this window (an hourly poll jitters)
SAMPLE_GAP_S = 55 * 60        # a survey closer than this to the last sample is not kept, so a tool read moves no baseline

Limits = namedtuple("Limits", "tree_bytes growth_bytes drive_free_bytes",
                    defaults=(config.WATCH_TREE_BYTES, config.WATCH_GROWTH_BYTES, config.WATCH_DRIVE_FREE_BYTES))
Tree = namedtuple("Tree", "name rooms roots")                       # name: the first row's id; roots: non-nested paths
Walked = namedtuple("Walked", "bytes top unreadable")
Measure = namedtuple("Measure", "key kind value threshold detail")   # kind: size | growth | drive; value in bytes
Survey = namedtuple("Survey", "measures trees elapsed")             # trees: name -> Walked


def _key(path):
    return os.path.normcase(os.path.normpath(path))


def _inside(inner, outer):
    return inner == outer or inner.startswith(outer.rstrip("\\/") + os.sep)


def trees(rows):
    """The physical trees of registry rows: rows sharing a project_dir are one tree; a root nested in another root of the same
    tree is dropped; two groups whose roots nest merge. Order follows the rows."""
    groups = []                                              # [rooms, {key: path}]
    for room_id, row in rows.items():
        mine = {_key(row[f]): row[f] for f in ("project_dir", "room_home")}
        hit = [g for g in groups if any(_inside(a, b) or _inside(b, a) for a in mine for b in g[1])]
        if not hit:
            groups.append([[room_id], mine])
            continue
        first = hit[0]
        first[0].append(room_id)
        first[1].update(mine)
        for other in hit[1:]:
            first[0].extend(other[0])
            first[1].update(other[1])
            groups.remove(other)
    out = []
    for rooms, paths in groups:
        roots = [p for k, p in paths.items() if not any(k != o and _inside(k, o) for o in paths)]
        out.append(Tree(rooms[0], tuple(rooms), tuple(roots)))
    return out


def _is_reparse(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def walk(root, scandir=os.scandir):
    """Total bytes under `root`, the largest first-level folders, and the count of folders that would not list. Only a
    first-level folder's name is kept, so nothing below a room home's `state` can leave the walk."""
    total, unreadable, first = 0, 0, {}
    pending = deque([(root, None)])                          # (folder, the first-level name it sits under)
    while pending:
        folder, top = pending.popleft()
        try:
            with scandir(folder) as it:
                entries = list(it)
        except OSError:
            unreadable += 1
            continue
        for e in entries:
            try:
                st = e.stat(follow_symlinks=False)
                if _is_reparse(st):
                    continue
                is_dir = stat.S_ISDIR(st.st_mode)
            except OSError:
                unreadable += 1
                continue
            if is_dir:
                pending.append((e.path, e.name if top is None else top))
            else:
                total += st.st_size
                if top is not None:
                    first[top] = first.get(top, 0) + st.st_size
    return Walked(total, tuple(sorted(first.items(), key=lambda kv: kv[1], reverse=True)[:TOP_N]), unreadable)


def _tree_walk(tree, scandir):
    parts = [walk(root, scandir) for root in tree.roots]
    merged = {}
    for w in parts:
        for name, size in w.top:
            merged[name] = merged.get(name, 0) + size
    top = tuple(sorted(merged.items(), key=lambda kv: kv[1], reverse=True)[:TOP_N])
    return Walked(sum(w.bytes for w in parts), top, sum(w.unreadable for w in parts))


class DiskCheck:
    def __init__(self, limits=Limits(), load=registry.listing, scandir=os.scandir, usage=shutil.disk_usage,
                 now=time.time, clock=time.monotonic):
        self.limits, self.load, self.scandir, self.usage = limits, load, scandir, usage
        self.now, self.clock = now, clock
        self._history = {}                                   # tree name -> deque[(epoch, bytes)], in memory

    def run(self, limits=None):
        """One survey. A registry that will not load raises (the shell counts a failed pass); an unreadable folder does not."""
        limits = limits or self.limits
        rows = self.load()
        began, at = self.clock(), self.now()
        walked, measures, drives = {}, [], {}
        for tree in trees(rows):
            w = _tree_walk(tree, self.scandir)
            walked[tree.name] = w
            detail = _detail(tree, w)
            measures.append(Measure(f"disk:{tree.name}:size", "size", w.bytes, limits.tree_bytes, detail))
            measures.append(Measure(f"disk:{tree.name}:growth", "growth", self._growth(tree.name, at, w.bytes),
                                    limits.growth_bytes, detail))
            for root in tree.roots:
                drives.setdefault(os.path.splitdrive(os.path.abspath(root))[0].upper() or os.sep, root)
        for drive, sample in sorted(drives.items()):
            free = self.usage(sample).free
            measures.append(Measure(f"disk:drive:{drive}", "drive", free, limits.drive_free_bytes,
                                    f"{drive} free {free / GB:.1f} GB (floor {limits.drive_free_bytes / GB:.1f} GB)"))
        return Survey(tuple(measures), walked, self.clock() - began)

    def readings(self):
        """steward_watch's Check.run: the Measures as Reading rows; a drive breaches when LOW."""
        return [steward_watch.Reading(m.key, m.value, m.threshold, m.detail, below=m.kind == "drive") for m in self.run().measures]

    def _growth(self, name, at, size):
        """Bytes gained against the oldest sample inside WINDOW_S, 0 with no baseline yet. Records this sample."""
        hist = self._history.setdefault(name, deque())
        while hist and at - hist[0][0] > WINDOW_S:
            hist.popleft()
        gained = size - hist[0][1] if hist else 0
        if not hist or at - hist[-1][0] >= SAMPLE_GAP_S:       # an on-demand read between polls leaves the baseline alone
            hist.append((at, size))
        return max(gained, 0)


def probe_pick(readings):
    """The reading a disk PROBE is built from: the largest tree's SIZE reading, whose text names the repo, its size and its top
    folders. Never a growth or a drive reading."""
    return max((r for r in readings if r.key.endswith(":size")), key=lambda r: r.value)


def _detail(tree, w):
    rooms = ", ".join(tree.rooms)
    tops = "; ".join(f"{n} {b / GB:.1f} GB" for n, b in w.top)
    return f"{rooms}: {w.bytes / GB:.1f} GB" + (f" (top: {tops})" if tops else "")
