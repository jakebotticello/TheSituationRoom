"""One safe read of a document (oc#45; occ room:11984 + cxc2 room:11996: ONE snapshot_doc, every caller).

    snap = snapshot_doc(path, cap)     -> {path, bytes, sha256, size, id}, or SnapshotError naming why

The document is a regular file reached by no link: the path as written is the path as resolved (so no symlink or
junction sits anywhere on it), and the file itself is neither a link nor a reparse point (os.lstat, and on Windows its
FILE_ATTRIBUTE_REPARSE_POINT). Its size is in (0, cap]. Its identity (st_dev, st_ino, st_size, st_mtime_ns) is the
same at the check, on the open handle before the read and on it after, so a file swapped or written mid-read is
refused rather than half-read. The caller keeps the snapshot and never reopens the path.
"""
import hashlib
import os
import stat

from . import resolve

REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

# The seams a test drives (a swap before the open, a write during the read). Nothing else calls them.
_lstat = os.lstat
_open = lambda p: os.open(p, os.O_RDONLY | getattr(os, "O_BINARY", 0))     # noqa: E731
_read = os.read


class SnapshotError(ValueError):
    """A document the room will not read, by name."""


def _identity(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def snapshot_doc(path, cap):
    if not isinstance(path, str) or not path.strip():
        raise SnapshotError("document missing: no path given")
    path = os.path.abspath(path)
    if resolve.same_forms(path) is None:           # the ONE written-vs-resolved check (oc 17545, cxc2 17513)
        raise SnapshotError(f"document {path} is reached through a link or junction; name the file itself")
    try:
        st = _lstat(path)
    except FileNotFoundError:
        raise SnapshotError(f"document missing: {path}") from None
    except OSError as e:
        raise SnapshotError(f"document {path} cannot be read: {e.strerror or e}") from None
    if stat.S_ISLNK(st.st_mode):
        raise SnapshotError(f"document {path} is a link")
    if getattr(st, "st_file_attributes", 0) & REPARSE_POINT:
        raise SnapshotError(f"document {path} is a reparse point")
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotError(f"document {path} is not a regular file")
    if st.st_size <= 0:
        raise SnapshotError(f"document {path} is empty")
    if st.st_size > cap:
        raise SnapshotError(f"document {path} is {st.st_size} bytes, over the {cap}-byte cap")
    want = _identity(st)
    try:
        fd = _open(path)
    except OSError as e:
        raise SnapshotError(f"document {path} cannot be opened: {e.strerror or e}") from None
    try:
        before = _identity(os.fstat(fd))
        chunks, left = [], cap + 1
        while left > 0:
            chunk = _read(fd, left)
            if not chunk:
                break
            chunks.append(chunk)
            left -= len(chunk)
        after = _identity(os.fstat(fd))
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if not (want == before == after) or len(data) != want[2]:
        raise SnapshotError(f"document {path} changed while it was read; write it once, then hand off")
    return {"path": path, "bytes": data, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "id": want}
