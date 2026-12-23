"""P54-17: a call too long for its ask is saved whole, so the decider rules on everything it can read, never on a cut. The room
writes the file under its own home, outside every chair's tree, and names it by the sha256 of its bytes."""
import hashlib
import json
import os
import threading

from . import config, jsonstore
from .codex import mask_userinfo

FOLDER = "overcap"
END = "== end =="                     # the file's last line, so a cut read shows; a line of the call starts "| " or "> "
LINE = 1500                           # characters of the call on one file line: a reader's tool cuts a very long one
HEAD_BYTES, WHY_BYTES = 600, 800      # what the ask itself shows of the call and the reason; with its frame they stay under the cap


def _shown(text):
    """Non-printing characters escaped, so nothing in the call is invisible to whoever approves it."""
    return "".join(c if c.isprintable() or c == "\t" else c.encode("unicode_escape").decode("ascii") for c in text)


def _lines(text):
    """`text`, masked as a short ask masks it, one "| " line per line; a long line continues on "> " lines. No line of the call can
    pass for a field header."""
    for line in mask_userinfo(text).split("\n"):
        shown = _shown(line)
        yield "| " + shown[:LINE]
        for at in range(LINE, len(shown), LINE):
            yield "> " + shown[at:at + LINE]


def _fields(name, value):
    if isinstance(value, dict) and value:
        for key in sorted(value):
            yield from _fields(f"{name}.{key}", value[key])
    elif isinstance(value, list) and value:
        for at, each in enumerate(value):
            yield from _fields(f"{name}[{at}]", each)
    else:
        yield f"== {_shown(name)} =="
        yield from _lines(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str))


def save(chair, tool, why, size, tool_input, changes=None):
    """-> the path of the file holding the whole call and reason: moved into place whole, then read back against its own name.
    OSError when it cannot be written or does not read back."""
    text = "\n".join([
        f"TSaR call too long for its ask: {chair} wants {tool}; {size} bytes as the ask would show it.",
        'A line of the call starts "| "; "> " continues the line above; non-printing characters are shown escaped.',
        "== reason ==", *_lines(why), *_fields("call", {"changes": changes} if changes else tool_input), END]) + "\n"
    data = text.encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    path = os.path.join(str(config.ROOM_HOME), FOLDER, sha + ".txt")
    if jsonstore.file_sha256(path) != sha:            # an identical call's file is left alone: a reader may hold it open
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
        if jsonstore.file_sha256(path) != sha:
            raise OSError(f"{path} does not read back as written")
    return path.replace("\\", "/")


def _clip(text, cap):
    data = text.encode("utf-8")
    return text if len(data) <= cap else data[:cap].decode("utf-8", "ignore") + "…"


def item(tool, call, size, path, why):
    """The short ask: where the whole call is, then how it starts and why it asks. `call` arrives already masked."""
    return (f"D1: allow this {tool} call? It is {size} bytes, too long to show here: read ALL of {path} before you answer, "
            f"through its last line \"{END}\". Starts: {_clip(call, HEAD_BYTES)} {_clip(why, WHY_BYTES)}")
