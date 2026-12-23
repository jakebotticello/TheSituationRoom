"""The guest tool surface (oc#202, oc#229, canon/build-specs/contracts/guest_contract.md §2): a guest is a room member that holds
no authority. Messaging (say, ask, inbox, checkin, history), reading (log, rows, status, canon) and the shared notebook (board,
note), and nothing else.

A guest is not a chair. This table is its OWN entries, never a filter over mcp.Room.TOOLS, so a tool added to the room later
cannot reach a guest by omission. `call` refuses every other name by name before anything runs, and the route (server.py
`/guest/mcp`) checks the guest's own credential first. mcp.handle serves it unchanged: it only needs `tools_list()` and
`call(who, name, args)`. A tool here calls the room's shared services (mcp.log_page, mcp.board_write, ledger, canon) under the
verified guest id, and never a room handler, so no chair is forged and no relay file is written.
"""
import threading

from . import board, bridge, canon, config, db, hidden_seats, jake_say, mcp, roomconfig
from .desk import ASK_LOCK, DECISION, item_tags, retag
from .mcp import ToolError

BOARD_OPS = ("add", "claim", "done", "defer", "skip")        # not `verify`: a provenance claim is a trust call


class GuestRoom:
    TOOLS = {
        "say": {"description": "Send a message as yourself. to: room, a chair, @ROLE, jake or another guest (a list is allowed). "
                               f"Local direct addresses also accept name@{config.ROOM_TAG}. "
                               "Words only: it never acts for you. Not huddle, phone, foreign tags or qualified roles. "
                               "A say to jake is refused as a routine wrap-up (SOP #1: your reply already shows in his Conversation "
                               "pane) unless it cites a message of his to you in refs, or carries alert=true (an urgent alert; to "
                               "jake only). A decision goes through ask.",
                "properties": {"to": {"type": ["string", "array"]}, "body": {"type": "string"},
                               "refs": {"type": "array", "items": {"type": "string"}},
                               "alert": {"type": "boolean"}},
                "required": ["to", "body"]},
        "ask": {"description": "Ask for a decision. items: lines like 'D1: text' or 'A1: text'; an item may add one line "
                               "'\\n  options: a | b' (two or more different choices), which the Desk shows as buttons. to: as say. The answer arrives "
                               f"in your inbox. Local direct addresses also accept name@{config.ROOM_TAG}. An ask to jake is "
                               "renumbered on his Desk; the return's tags are the ones to answer by.",
                "properties": {"to": {"type": ["string", "array"]},
                               "items": {"type": "array", "items": {"type": "string"}},
                               "refs": {"type": "array", "items": {"type": "string"}}},
                "required": ["to", "items"]},
        "inbox": {"description": "Mail sent directly to you that you have not been handed. Each message is served once: it "
                                 "is marked read before this answer returns, so a lost answer leaves it read but unseen "
                                 "(history shows it). Never room-wide traffic.",
                  "properties": {"limit": {"type": "integer"}}, "required": []},
        "checkin": {"description": "A cheap look at your mailbox that consumes nothing: how many messages wait, the newest id, "
                                   "and next_check_s, the room's advice for when to look again (it follows the room's mode). "
                                   "It returns no bodies and marks nothing read. The room never wakes you, so arm your own "
                                   "timer for next_check_s and call checkin on it. A light poller calls checkin and never "
                                   "inbox: when unread_count is above 0 the MAIN agent calls inbox, which serves each "
                                   "message once.",
                    "properties": {}, "required": []},
        "history": {"description": "Your own correspondence, oldest first: what you sent, what was sent to you, and your "
                                   "delivery receipts. Never the room's log.",
                    "properties": {"limit": {"type": "integer"}}, "required": []},
        "log": {"description": "Read the room's stream on your arc. Filters: since, from, kind, q, limit. With NONE of since, "
                               "from, kind or q you get the NEWEST page (tail: true). The cursor is a seq of THIS boot "
                               "(boot_id): to page on, pass since=<cursor> AND boot=<boot_id>. A call examines a bounded "
                               "stretch of the log, so a page can be EMPTY with more=true: keep paging with the cursor. A page "
                               "ends at whole events near 16 KB; `more` says there is a next page.",
                "properties": {"since": {"type": "integer"}, "boot": {"type": "string"}, "from": {"type": "string"},
                               "kind": {"type": "string"}, "q": {"type": "string"}, "limit": {"type": "integer"}},
                "required": []},
        "rows": {"description": "Read your arc's note and change rows, newest first. Filters: chair, role, kind "
                                "(all|note|change), history, limit.",
                 "properties": {"chair": {"type": "string"}, "role": {"type": "string"}, "kind": {"type": "string"},
                                "history": {"type": "boolean"}, "limit": {"type": "integer"}},
                 "required": []},
        "status": {"description": "The roster (who is seated, busy or idle, their backlog), the room's mode, and `roles`: "
                                  "who holds each role now (OC, DESK and the rest), so you can address them.",
                   "properties": {}, "required": []},
        "board": {"description": "Your arc's project board. op: add (lede, summary) | claim | done | defer | skip (both need "
                                 "home and trigger), each naming the item's key but add; or show, which only reads (owner, "
                                 "last optional). Items are yours: logged under your guest id.",
                  "properties": {"op": {"type": "string", "enum": [*BOARD_OPS, "show"]}, "key": {"type": "string"},
                                 **{f: {"type": "string"} for f in board.FIELDS},
                                 "owner": {"type": "string"}, "last": {"type": "integer"}},
                  "required": ["op"]},
        "note": {"description": "Record ONE concise line the log can't hold: ruling, an optional why, and at least one ref "
                                "(room:N or a sha) as its evidence; or none: true. supersedes or retire take only your own "
                                "notes.",
                 "properties": {"ruling": {"type": "string"}, "why": {"type": "string"}, "canon": {"type": "string"},
                                "none": {"type": "boolean"}, "retire": {"type": "array", "items": {"type": "string"}},
                                "supersedes": {"type": "array", "items": {"type": "string"}},
                                "refs": {"type": "array", "items": {"type": "string"}}},
                 "required": []},
        "canon": {"description": "Read one doc of the repo's canon (a build spec, a handoff, a contract). path: relative to "
                                 "canon/, forward slashes, ending .md, .json, .txt or .toml. Serves at most "
                                 f"{canon.GUEST_READ_CAP // 1024} KiB and returns path, sha256, size and text.",
                  "properties": {"path": {"type": "string"}}, "required": ["path"]},
    }

    def __init__(self, room, guests):
        self.room, self.guests = room, guests
        self._inbox_lock = threading.Lock()      # the unread read and its receipt are one step, so mail is served once

    def tools_list(self):
        return [{"name": n, "description": t["description"],
                 "inputSchema": {"type": "object", "properties": t["properties"],
                                 "required": t["required"], "additionalProperties": False}}
                for n, t in self.TOOLS.items()]

    def call(self, name, tool, args):
        """`name` is the verified guest id (Guests.verify), never read from the arguments."""
        if not isinstance(tool, str) or tool not in self.TOOLS:
            raise ToolError(f"no tool {tool!r}; a guest has {sorted(self.TOOLS)}")
        mcp._only(args, self.TOOLS[tool]["properties"], tool)
        return getattr(self, "_" + tool)(name, args)

    @staticmethod
    def _limit(a, tool):
        limit = a.get("limit", 50)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ToolError(f"{tool}: limit must be an integer 1..200")
        return limit

    def _targets(self, name, to, tool="say"):
        """The `to` list, each address one a guest may speak to. A role is the room's to resolve (refused when nobody holds
        it); a chair must be a seat, so a say never succeeds and reaches nobody (Project Canon 0.4)."""
        to = mcp._addresses(to, tool, None)
        mcp.qualified_targets(to, tool, self.guests, self.room.occupancy)
        cfg, guests = roomconfig.current(), self.guests.names()
        removed = hidden_seats.load()
        refused = []
        for a in to:
            target = mcp._resolve(a)
            if target == name or target in ("all", "huddle", roomconfig.PHONE, roomconfig.DESKTOP) or mcp.PREV_RE.fullmatch(target):
                refused.append(a)
            elif a == "room" or a == "jake" or roomconfig.ROLE_ADDRESS.fullmatch(a):
                continue
            elif target in guests:
                if not self.guests.live(target):
                    refused.append(a)
            elif target not in cfg.chairs or target in removed:
                refused.append(a)
        if refused:
            raise ToolError(f"{tool}: not sent: {refused} is not an address a guest may speak to; use room, a chair, @ROLE, "
                            "jake or another guest")
        return to

    def _record(self, name, to, body, refs, kind, meta=None):
        cfg = roomconfig.current()
        arc = next((cfg.arc_of(c) for c in map(mcp._resolve, to) if c in cfg.chairs), None) or self.guests.arc_of(name)
        meta = dict(meta or {}, guest=True)
        roles = mcp.resolved(to)
        if roles:
            meta["resolved_at_send"] = roles          # the audit of who a role reached, as a chair's say records it
        return db.record(self.room.log, self.room.store, frm=name, to=to, kind=kind, body=body, arc=arc, refs=refs, meta=meta)

    def _say(self, name, a):
        to = self._targets(name, a.get("to"))
        refs, alert = mcp._refs(a, "say"), a.get("alert")
        refused = jake_say.check(self.room.store, name, self.guests.arc_of(name), to, refs, alert)     # P57-5: SOP #1 at the owner-directed send
        if refused:
            raise ToolError(refused)
        ev = self._record(name, to, mcp._body(a.get("body"), "say"), refs, "say", {"alert": True} if alert else None)
        return {"id": ev["id"], "to": ev["to"], "kind": "say"}

    def _ask(self, name, a):
        items = mcp.ask_items(a)
        to =self._targets(name, a.get("to"), "ask")
        with ASK_LOCK:      # the chair's ask shares this lock (mcp._ask): numbering through record
            if "jake" in to:
                items = retag(self.room.store, items)
            ev = self._record(name, to, mcp._body("\n".join("- " + i for i in items), "ask"), mcp._refs(a, "ask"), "ask",
                              {"ask_type": DECISION})
        return {"id": ev["id"], "to": ev["to"], "items": len(items), "tags": item_tags(items)}

    def _inbox(self, name, a):
        limit = self._limit(a, "inbox")
        with self._inbox_lock:
            evs = self.guests.unread(name)
            page = mcp._page(evs, limit)
            # The receipt is written BEFORE the answer: at most once. A lost answer leaves these read but unseen; history has them.
            delivered = bridge.deliver(self.room.store, self.room.log, name, config.ROOM_ARC, [e["id"] for e in page], "inbox") \
                if page else []
        return {"events": page, "more": len(evs) > len(page), "delivered": delivered}

    def _checkin(self, name, a):
        """Read-only: no receipt, no delivery. last_seen moved already, in Guests.verify, as for any authenticated call."""
        evs = self.guests.unread(name)
        mode = self.room.mode.name() if self.room.mode is not None else "live"
        return {"unread_count": len(evs), "newest_id": evs[-1]["id"] if evs else None,
                "next_check_s": config.GUEST_CHECK_S[mode],
                "action": "call inbox now (the main agent, not a poller)" if evs else "nothing waits"}

    def _history(self, name, a):
        limit = self._limit(a, "history")
        mine, receipts = self.guests.history(name)
        page = mcp._page(mine[-limit:][::-1], limit)[::-1]          # the byte cap drops the OLDEST of the window, never the newest
        return {"events": page, "older": len(mine) > len(page),
                "receipts": [{"id": e["id"], "ts": e.get("ts"), "refs": e.get("refs")} for e in receipts[-limit:]]}

    def _log(self, name, a):
        return mcp.log_page(self.room.store, a, self.guests.arc_of(name))

    def _rows(self, name, a):
        return mcp.rows_view_checked(self.room.store, self.guests.arc_of(name), a)

    def _status(self, name, a):
        arc, cfg = self.guests.arc_of(name), roomconfig.current()
        rows, hidden = mcp.roster_view(self.room.store)
        mode = self.room.mode
        return {"boot_id": self.room.store.boot_id, "you": name, "arc": arc, "mode": mode.get() if mode else None,
                "roster": rows, "hidden": hidden,
                "roles": {r: list(cfg.holders(r, bridge.role_arc(r, arc))) for r in roomconfig.ROLES}}

    def _board(self, name, a):
        op, arc = a.get("op"), self.guests.arc_of(name)
        if op == "show":
            return mcp.board_show(self.room.store, arc, a)
        if op not in BOARD_OPS:
            raise ToolError(f"board: op must be one of {[*BOARD_OPS, 'show']}, got {op!r}")
        return mcp.board_write(self.room.log, self.room.store, name, arc, a)

    def _note(self, name, a):
        """The chair's note, under the guest's id: ledger.check's rules and the chair cap (config.ROW_CHARS), no roles."""
        return mcp.note_write(self.room.log, self.room.store, name, name, None, self.guests.arc_of(name), a, config.ROW_CHARS,
                              extra={"guest": True})

    def _canon(self, name, a):
        try:
            return canon.read_repo_canon(a.get("path"))
        except canon.CanonError as e:
            raise ToolError(str(e)) from None
