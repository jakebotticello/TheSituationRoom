"""The room's own-folder fences, shared: what a tool that creates and deletes under a folder a chair can write into must check first.

    plain(path, directory=True)   lstat: the path exists and is a plain directory (or regular file), never a symlink, junction or reparse point
    is_link(st)                   True for an lstat result that is a symlink or a Windows reparse point
    marker(path, limit)           a small JSON object read from a plain file, or FenceError
    write(path, data)             a JSON marker written beside itself and swapped in (never half-written)
    clear_readonly(func, path, error)   shutil.rmtree's onexc: one retry after clearing a read-only bit, any other error raised
"""
import json
import os
import pathlib
import stat

REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


class FenceError(ValueError):
    pass


def is_link(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & REPARSE)


def plain(path, directory=True):
    try:
        st = os.lstat(path)
    except OSError as err:
        raise FenceError(f"{path}: cannot inspect ({err.strerror or type(err).__name__})") from None
    if is_link(st):
        raise FenceError(f"{path}: a link or junction")
    if not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)):
        raise FenceError(f"{path}: not a {'directory' if directory else 'regular file'}")
    return st


def marker(path, limit):
    if plain(path, False).st_size > limit:
        raise FenceError(f"{path}: marker over {limit} bytes")
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise FenceError(f"{path}: unreadable marker ({type(err).__name__})") from None
    if not isinstance(data, dict):
        raise FenceError(f"{path}: marker is not an object")
    return data


def write(path, data):
    path = pathlib.Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def clear_readonly(func, path, error):
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    func(path)
