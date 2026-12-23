"""P52-10: who is looking at a board, and what was just edited.

    activity = codeboard_activity.Activity(boards)
    activity.handlers()                          # activity.focus, activity.list

Presence is only presence: held in memory, gone EXPIRY_SECONDS after it was last said, never a lock and never a log
event. Edit marks are read from the versions the store already keeps."""
import threading
import time
from datetime import datetime, timezone

from . import codeboard_model as model

EXPIRY_SECONDS = 60
EDIT_SECONDS = 600
EDIT_VERSIONS = 20


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def blocks_of(blocks):
    """{block id: block}, sections' children included."""
    out = {}
    for block in blocks:
        out[block["id"]] = block
        out.update(blocks_of(block.get("children", [])))
    return out


def _own(block):
    return None if block is None else {key: value for key, value in block.items() if key != "children"}


def _touched(record, before):
    """The ids of `record`'s blocks that its version changed. A changed id names a block, a lens or the board itself.
    Blocks and lenses share one id space but the board's id is outside it, so a block spelled like its board is marked
    only when the block's own fields differ."""
    document = record["document"]
    blocks = blocks_of(document["blocks"])
    was = blocks_of(before["document"]["blocks"]) if before else {}
    return [ident for ident in record["changed"]
            if ident in blocks and (ident != document["id"] or _own(blocks[ident]) != _own(was.get(ident)))]


class Activity:
    def __init__(self, boards, clock=time.time):
        self.boards, self.clock = boards, clock
        self._present = {}                       # (arc, board id) -> {(actor kind, actor id): (expires, Activity)}
        self._lock = threading.Lock()

    def handlers(self):
        return {"activity.focus": self.focus, "activity.list": self.listing}

    def focus(self, ctx, args):
        board_id, block_id = args["boardId"], args.get("blockId")
        document = self.boards.record(ctx, board_id)["document"]
        if block_id is not None and block_id not in blocks_of(document["blocks"]):
            raise model.CodeboardError("not_found", f"board '{board_id}' has no block '{block_id}'")
        return {"activity": self.note(ctx, board_id, args["surface"], block_id)}

    def note(self, ctx, board_id, surface, block_id=None):
        """Record that the caller is on a board the caller has already been checked against. -> the Activity."""
        now = self.clock()
        said = {"boardId": board_id, "actor": ctx.actor, "surface": surface, "at": _iso(now),
                "expiresAt": _iso(now + EXPIRY_SECONDS)}
        if block_id is not None:
            said["blockId"] = block_id
        with self._lock:
            self._expire((ctx.arc, board_id), now)
            held = self._present.setdefault((ctx.arc, board_id), {})
            held[ctx.actor["kind"], ctx.actor["id"]] = (now + EXPIRY_SECONDS, said)
        return said

    def listing(self, ctx, args):
        board_id = args["boardId"]
        edits = self._edits(ctx, board_id)       # first: it refuses a board that is not the caller's
        now = self.clock()
        with self._lock:
            self._expire((ctx.arc, board_id), now)
            held = self._present.get((ctx.arc, board_id), {})
            present = [said for _, (_, said) in sorted(held.items())]
        return {"activities": present, "edits": edits}

    def _expire(self, board, now):
        """Under _lock: expire only this board; requests never walk another board's presence."""
        held = self._present.get(board, {})
        for actor in [actor for actor, (expires, _) in held.items() if expires <= now]:
            del held[actor]
        if not held:
            self._present.pop(board, None)

    def sweep(self):
        """Maintenance owns the global pass, including boards no caller visits again."""
        now = self.clock()
        with self._lock:
            for board in list(self._present):
                self._expire(board, now)

    def _edits(self, ctx, board_id):
        """EditMarks of the recent versions, the newest per block, newest first."""
        history = self.boards.history(ctx, {"boardId": board_id, "limit": EDIT_VERSIONS})
        marks, since = {}, self.clock() - EDIT_SECONDS
        for meta in history["versions"]:
            if _epoch(meta["at"]) < since:
                break
            version = meta["version"]
            record = dict(self.boards.record(ctx, board_id, version), changed=meta["changed"])
            before = self.boards.record(ctx, board_id, version - 1) if version > 1 else None
            for ident in _touched(record, before):
                marks.setdefault(ident, {"blockId": ident, "actor": meta["actor"], "version": version, "at": meta["at"]})
        return list(marks.values())
