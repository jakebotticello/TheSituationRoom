"""The lifecycle watch (owner 9-24 via oc _883, cxc2 _39): the room tells a seat when to find a seam and when to
hand off. It NOTIFIES; the seat acts. It never types /compact, never sends keys, never stops a seat.

    watch = lifecycle.Watch(room)
    watch.pass_(rows)            each roster pass, after context.annotate: rows carry role, context and session_id

Who: drawn (not hidden) rows from registered vendors on this arc with a session, whose session moved within FRESH_S
(a dead predecessor is never told to hand off). Roles with warm_handoff use the OC path; every
other role the CC path. `seam` and `limit` are the chair's own used-token points (RoomConfig.limits_of: its roles'
live limits, oc#182; `limit` is its handoff), the same whatever the chair's window (oc g83 room:70837). There are no
turn points (owner room:131468); the hard stop is enforced, not told (approve.Approvals.capped).
    CC  used >= seam                         the seat and OC: find a seam, hand off no later than `limit`
        used >= limit                        the seat, URGENT (an order, so it lands mid-turn): write your handoff
                                             document and hand off now, never TCP (owner room:72791); and OC
        compactions >= CC_MAX_COMPACTIONS    ENFORCED (the owner, oc room:4879): the seat, URGENT: write your handoff document
                                             now (_scratch/handoff/<chair>_<full session>.md in its own workspace); OC is told. Once that
                                             document exists, written after the order, the room files the chair's
                                             handoff request (requests.Requests, source lifecycle; oc#45), which starts
                                             the successor when the chair is idle. A relay seat gets one line on the owner's
                                             Desk: only he can open its window.
    OC  used >= seam                               the seat: find a seam for the warm handoff (ONE notice for the pair)
        used >= limit                              the seat: past the limit, hand off now (URGENT); a RELAY OC seat also
                                                   gets one line on the owner's Desk, since only they can open its window
        compactions >= OC_MAX_COMPACTIONS          the seat (URGENT), and the Desk for a relay OC seat only: no compactions
    OC  past its handoff point or compacted, no successor starting   a press to the seat every OC_PRESS_S (notices, not enforcement)
    ANY a room chair whose context the room cannot read (an error, not a stale idle reading), past CAP_GRACE_S: the seat and its
        OC every OC_PRESS_S, and the owner once per episode, as a say (never the Desk: a room chair's ask is a no-op there, and
        it is no decision). Before this a seat with no readable reading was skipped, so none of the above could fire (orch#130).
    The Desk carries only what needs the owner (oc room:5622): a room chair acts on its own order, so it puts nothing there.
Each (session, threshold) fires ONCE, recorded in <STATE>/lifecycle.json, so a restart never repeats one. A CC seat's
seam and limit RE-ARM at each compaction (cxc2 room:70795): with no compaction they keep their old keys (cc_seam, cc_tcp),
so a restart re-tells no live session; after compaction N they are cc_seam@N and cc_tcp@N. An unknown compaction count
is its own key, cc_seam@? and cc_tcp@?, told once and never re-armed, and the notice says the count is unknown: never
taken for a known cycle. An OC seat is not re-armed: its first compaction is already an order to hand off.

Sources, each read-only, and an unknown value never fires and is never guessed:
    used         the row's context (room/context.py): input + cache creation + cache read tokens. `pct` (of the window)
                 is only quoted in the text, and a row with no window still has `used`
    compactions  Claude session transcript's `"subtype":"compact_boundary"` lines, ONE per compaction (measured 9-24: each
                 compaction also writes one `isCompactSummary` line, so counting both would double it), read from the
                 offset last read, so a pass reads only what is new. A Codex seat's count is its rollout's parsed
                 top-level `compacted` lines, kept per thread as a fact that only goes up (_codex_comp); unreadable is unknown.
"""
import datetime
import json
import os
import pathlib
import re

from . import bridge, config, context, db, handoff_override, jsonstore, models, roles, roomconfig
from .desk import DECISION
from .transcript import transcript_path

PATH = config.STATE / "lifecycle.json"
TURNSTATE = pathlib.Path.home() / ".claude" / "turnstate"
OCCUPIED = ("idle", "busy", "waiting-approval", "waiting-input")      # adapter.LIVE less "starting", which the grace covers
FRESH_S = context.WINDOW_FRESH_S         # one name owns the freshness: a reading older than this is not moving
MARK = b'"subtype":"compact_boundary"'
ROLLOUT_MARK = b"compacted"                # the byte test only; the parsed top-level type decides (spaced JSON counts too)
THREAD = re.compile(r"-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")


def turn_of(session_id, root=None):
    try:
        with open(pathlib.Path(root or TURNSTATE) / f"{session_id}.json", encoding="utf-8") as fh:
            t = json.load(fh).get("turn")
        return t if type(t) is int and t >= 0 else None
    except (OSError, ValueError, AttributeError):
        return None


class Compactions:
    """Per transcript: (offset read to, count so far). A file that shrank is counted again from the start."""

    def __init__(self):
        self._seen = {}

    def __call__(self, path):
        try:
            size = os.path.getsize(path)
        except OSError:
            return None
        off, n = self._seen.get(path, (0, 0))
        if size < off:
            off, n = 0, 0
        if size > off:
            try:
                with open(path, "rb") as fh:
                    fh.seek(off)
                    data = fh.read(size - off)
            except OSError:
                return None
            cut = data.rfind(b"\n") + 1                 # count whole lines only; a half-written line waits for the next pass
            n += self._count(data[:cut])
            off += cut
            self._seen[path] = (off, n)
        return n

    def _count(self, chunk):
        return chunk.count(MARK)


class RolloutCompactions(Compactions):
    """A Codex rollout's compactions: lines whose PARSED top-level type is `compacted` (the sampled file has exactly one;
    its `ContextCompaction` item is a second record of the same event and is not counted). A quoted marker in message
    text is escaped, so it never matches, and a line is parsed only after the byte test."""

    def _count(self, chunk):
        n = 0
        for line in chunk.splitlines():
            if ROLLOUT_MARK in line:
                try:
                    n += json.loads(line).get("type") == "compacted"
                except (ValueError, AttributeError):
                    pass
        return n


def thread_of(path):
    """A rollout's thread id: the uuid ending its file name (rollout-<stamp>-<thread id>.jsonl), or None."""
    m = THREAD.search(os.path.basename(str(path or "")))
    return m.group(1) if m else None


def _age_s(iso, now):
    try:
        t = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return now - (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


def _k(tokens):
    """Used tokens as the notices say them: 142000 -> '142k'."""
    return f"{tokens / 1000:.0f}k"


def handoff_doc(chair, session_id):
    """The handoff document a CC seat is ordered to write at its compaction limit, in its own workspace."""
    return f"_scratch/handoff/{chair}_{session_id}.md"


class Watch:
    def __init__(self, room, path=None, compactions=None, clock=None, cfg=None, snapshot=None, rollouts=None):
        self.room, self.path = room, path or PATH
        self.compactions = compactions or Compactions()
        self.rollouts = rollouts or RolloutCompactions()
        self.clock = clock or (lambda: datetime.datetime.now(datetime.timezone.utc).timestamp())
        self.cfg = cfg
        self.snapshot = snapshot     # oc#96: (seat, session_id, compactions) -> the room's projection rendered to a file
        self.hold_for = lambda chair: None
        self._blind = {}             # seat -> (session_id, first pass it could not be read): this process only
        self._episodes = {}          # session_id -> unreadable episodes begun in this process

    # ---- the record of what was said ----------------------------------------------------------------------
    def _fire(self, session_id, key):
        """True the first time (session_id, key) is seen, ever; recorded before anything is sent."""
        first = []

        def mark(data):
            said = data.get(session_id) or []
            if key in said:
                return False
            data[session_id] = said + [key]
            first.append(True)
        jsonstore.update(self.path, mark)
        return bool(first)

    def _said(self, session_id, key):
        """True when (session_id, key) was already fired: a read, never a record."""
        return key in (jsonstore.load(self.path).get(session_id) or [])

    def _codex_comp(self, rollout, sid):
        """A Codex seat's compaction count for the existing thresholds, from its rollout, which must be the thread `sid`
        names (a Codex session id IS its thread id): None (unknown) without a readable rollout of that thread. A
        compaction seen is a fact kept per thread that only goes up (REV room:279073): a restart, a re-read or a path change
        never clears it, so the count is at least 1 for a thread that ever compacted. A thread with none seen is 0 only
        while its rollout is the one first read; once the path moves, history continuity is unknown and so is the count."""
        was = (jsonstore.load(self.path).get("_threads") or {}).get(sid)
        known = 1 if was and was["seen"] else None       # a confirmed compaction outlives an unreadable source
        if thread_of(rollout) != sid:
            return known                                  # another session's rollout is never this seat's evidence
        n = self.rollouts(rollout)
        if n is None:
            return known
        out = []

        def record(data):                                 # the fact is merged under the store's lock: a seen is never lost
            was = (data.get("_threads") or {}).get(sid)
            now = {"path": str(rollout), "seen": bool(was and was["seen"]) or n >= 1,
                   "sure": not was or (was["sure"] and was["path"] == str(rollout))}
            out.append(n if n else 1 if now["seen"] else 0 if now["sure"] else None)
            if now == was:
                return False
            data["_threads"] = {**(data.get("_threads") or {}), sid: now}
        jsonstore.update(self.path, record)
        return out[0]

    def compactions_of(self, vendor, ctx, cwd, sid):
        """The compaction count of seat session `sid` for the lifecycle pass and a handoff hold alike: a Codex seat's from its
        rollout (_codex_comp), a Claude seat's from its transcript, None (unknown) when neither can be read."""
        if vendor == "codex":
            return self._codex_comp(ctx.get("rollout"), sid)
        path = transcript_path(cwd or "", sid) if vendor == "claude" and cwd else None
        return self.compactions(path) if path else None

    # ---- delivery ---------------------------------------------------------------------------------------------
    def _tell(self, to, body, urgent, seated, event):
        """A room chair gets a log event (an `order` when urgent, so it lands mid-turn); a relay seat also gets its relay
        file, the room's own way out (bridge.relay_out; nothing when the bridge is off)."""
        room_chair = to in seated
        kind = "order" if urgent and room_chair else "say"
        text = body if room_chair or not urgent else f"URGENT: {body}"
        files = []
        if not room_chair and getattr(self.room, "relay_root", None):
            try:
                files = bridge.relay_out(self.room.relay_root, self.room.arc, "room", [to], "say", text)
            except bridge.BridgeError as e:
                event = dict(event, relay_error=str(e))
        db.record(self.room.log, self.room.store, frm="room", to=[to], kind=kind, arc=self.room.arc, body=text,
                  meta=dict(event, event="lifecycle", **({"relay_files": files} if files else {})))

    def _desk(self, body, event, seat, seated):
        """One line on the owner's Desk, only for what only the owner can do (oc room:5622): a RELAY seat, whose window only they can
        open. A room chair acts on its own order, so nothing goes there for it. The one gate for every threshold, so a
        new one can never forget it and put a chair's order back on the Desk (occ U1)."""
        if seat in seated:
            return None
        return db.record(self.room.log, self.room.store, frm="room", to=["jake"], kind="ask", arc=self.room.arc,
                         body=f"- A1: {body}", meta=dict(event, event="lifecycle", ask_type=DECISION))

    # ---- the pass ---------------------------------------------------------------------------------------------
    def pass_(self, rows):
        cfg = self.cfg or roomconfig.current()
        oc = cfg.oc_of()[0]
        seated = {r.get("chair") for r in rows if r.get("origin") == "room" and r.get("presence") == "room"}
        # P54-4: a room chair reading vacant (a restart's first passes, before its shim re-attaches) is still a room chair: the room starts its
        # successor, so it never reads as a relay seat whose window only the owner can open. `_handoffs` keeps the strict `seated`: it needs the chair live.
        homed = seated | {r.get("chair") for r in rows if r.get("origin") == "room" and r.get("presence") == "vacant"}
        now = self.clock()
        vendors = set(models.vendors())
        for r in rows:
            if r.get("idle_suspended"):
                continue
            role, sid = roomconfig.role_key(r.get("role")), r.get("session_id")
            if r.get("hidden") or r.get("vendor") not in vendors or r.get("arc") != config.ROOM_ARC or not sid:
                continue
            if role not in roomconfig.ROLES:            # a seat with no role is not watched
                continue
            ctx = r.get("context") if isinstance(r.get("context"), dict) else {}
            age = _age_s(ctx.get("read_at"), now) if ctx.get("read_at") else None
            if not ctx.get("read_at"):
                self._unreadable(r, ctx, oc, seated, now)
                continue
            self._blind.pop(r.get("chair"), None)
            if age is None or age > FRESH_S:
                continue                                # not moving: a predecessor, or an idle seat's old reading
            used, pct = (ctx.get(k) if type(ctx.get(k)) in (int, float) else None for k in ("used", "pct"))
            comp = self.compactions_of(r.get("vendor"), ctx, r.get("cwd"), sid)
            seat = r.get("chair")
            room_chair = r.get("origin") == "room"
            held_roles = (cfg.roles_of(seat) if room_chair else ()) or (role,)
            lim = (cfg.limits_of(seat) if room_chair else None) or roomconfig.limits_for((role,), cfg.role_limits)
            lim, _ = context.limits_with_window(lim, r.get("vendor"), ctx, now)
            if not roles.has_behavior(held_roles, "warm_handoff"):
                self._cc(seat, sid, lim, used, pct, comp, oc, homed)
            else:
                self._oc(seat, sid, role, lim, used, pct, comp, oc, seated,
                         ledger=roles.has_behavior(held_roles, "ledger_handoff"),
                         held=roles.has_behavior(held_roles, "held_when_away") and bool(self.hold_for(seat)))
        self._handoffs({r.get("chair"): r.get("session_id") for r in rows if r.get("chair") in seated}, oc, seated)

    def _unreadable(self, r, ctx, oc, seated, now):
        """A seated chair, idle or busy, whose context has no reading at all (an error, not an old one): once it has stayed so
        for CAP_GRACE_S the seat and its OC are told every OC_PRESS_S, and the owner once per episode as a say (the episode count lives
        in this process: after a restart the first NEW episode of a session stays silent to the owner; the seat and OC still hear it). A merely stale reading
        of an idle seat is silent (read_at moves with activity). Told, never acted on."""
        seat, sid = r.get("chair"), r.get("session_id")
        if seat not in seated or r.get("state") not in OCCUPIED:
            self._blind.pop(seat, None)
            return
        was = self._blind.get(seat)
        if not was or was[0] != sid:
            self._blind[seat] = was = (sid, now)
            self._episodes[sid] = self._episodes.get(sid, 0) + 1
        if now - was[1] < config.CAP_GRACE_S:
            return
        why = " ".join(str(ctx.get("error") or "no reason given").split())[:160]
        ev = {"session_id": sid, "seat": seat, "error": why}
        if self._fire(sid, f"unreadable@{int(now // config.OC_PRESS_S)}"):
            body = (f"{seat}'s context cannot be read ({why}), so the room cannot warn it at its seam, its handoff point or a "
                    "compaction. Check its statusline and transcript; watch your own context until it reads.")
            self._tell(seat, body, False, seated, dict(ev, threshold="unreadable"))
            if oc and oc != seat:
                self._tell(oc, body, False, seated, dict(ev, threshold="unreadable"))
        if self._fire(sid, f"unreadable_jake#{self._episodes[sid]}"):
            db.record(self.room.log, self.room.store, frm="room", to=["jake"], kind="say", arc=self.room.arc,
                      body=f"{seat}'s context has been unreadable for over {config.CAP_GRACE_S} s ({why}); its lifecycle "
                           "notices cannot fire until it reads. FYI, no action asked.",
                      meta=dict(ev, event="lifecycle", threshold="unreadable_jake"))

    # ---- the enforced CC handoff (oc room:4879) ------------------------------------------------------------------
    def _pending(self):
        return dict(jsonstore.load(self.path).get("_handoffs") or {})

    def _set_pending(self, seat, value):
        def edit(data):
            pend = dict(data.get("_handoffs") or {})
            if value is None:
                pend.pop(seat, None)
            else:
                pend[seat] = value
            data["_handoffs"] = pend
        jsonstore.update(self.path, edit)

    def _handoffs(self, live, oc, seated):
        """Each room chair ordered to hand off: once its document exists (written after the order), the room files its
        handoff request, a PRODUCER like the chair's own tool and the cockpit (oc#45, cxc2 room:11854): the request
        waits for the chair to be idle and starts the successor. The same document already requested joins that request;
        a conflict or refusal is the request's own logged event, and the next pass tries again. A chair whose session
        moved on (handed off another way) is done."""
        occ, reqs = getattr(self.room, "occupancy", None), getattr(self.room, "requests", None)
        for seat, p in self._pending().items():
            if seat not in live:
                continue                          # not seated this pass: wait, never cancel on a blink
            if live[seat] != p.get("session_id"):
                self._set_pending(seat, None)
                continue
            if occ is None or reqs is None:
                continue
            ws = occ.seating.workspace(seat)
            doc = os.path.normpath(os.path.join(str(ws), p["doc"])) if ws else None
            try:
                fresh = doc is not None and os.path.getmtime(doc) >= p.get("ordered_at", 0)
            except OSError:
                fresh = False
            if not fresh:
                continue
            try:
                out = reqs.file(seat, "lifecycle", doc)
            except Exception as e:                # noqa: BLE001 — Refused/Conflict: logged by the request, retried
                self.room.store.set_error("lifecycle_handoff", f"{seat}: {type(e).__name__}: {e}")
                continue
            self.room.store.set_error("lifecycle_handoff", None)
            self._set_pending(seat, None)
            ev = {"session_id": p["session_id"], "seat": seat, "threshold": "cc_handed_off", "doc": doc,
                  "request": out["request"]}
            self._tell(oc, f"{seat} reached its compaction limit: the room filed its handoff request {out['request']} "
                           f"from {doc}; its successor starts when it is idle.", False, seated, ev)

    def _cc(self, seat, sid, lim, used, pct, comp, oc, seated):
        ev = {"session_id": sid, "seat": seat, "used": used, "pct": pct, "compactions": comp}
        seam, limit = lim["seam"], lim["handoff"]
        if used is not None and used >= seam:
            cycle = "@?" if comp is None else f"@{comp}" if comp else ""    # re-armed per compaction (cxc2 70795)
            at = f"{seat} is at {_k(used)} used{f' ({pct:g}% of its window)' if pct is not None else ''}"
            after = ("; its compaction count is unknown, so this is not re-told after a compaction" if comp is None else
                     f", after {comp} compaction(s)" if comp else "")
            if used >= limit:
                self._fire(sid, f"cc_seam{cycle}")      # past both: the urgent notice is the one that matters
                if self._fire(sid, f"cc_tcp{cycle}"):
                    msg = (f"{at}, past the {_k(limit)} hand-off point{after}: write your handoff document and hand "
                           "off now.")
                    self._tell(seat, msg, True, seated, dict(ev, threshold=f"cc_tcp{cycle}"))
                    self._tell(oc, msg, False, seated, dict(ev, threshold=f"cc_tcp{cycle}"))
            elif self._fire(sid, f"cc_seam{cycle}"):
                msg = f"{at}{after}: find a seam; hand off no later than {_k(limit)} used."
                self._tell(seat, msg, False, seated, dict(ev, threshold=f"cc_seam{cycle}"))
                self._tell(oc, msg, False, seated, dict(ev, threshold=f"cc_seam{cycle}"))
        if comp is not None and comp >= config.CC_MAX_COMPACTIONS and self._fire(sid, "cc_compactions"):
            doc, room_chair = handoff_doc(seat, sid), seat in seated
            ev = dict(ev, threshold="cc_compactions", doc=doc)
            then = ("When it exists and you are idle, the room starts your successor from it." if room_chair else
                    "The owner opens your successor's window; they have a line on their Desk.")
            ready, where = False, doc
            occ = getattr(self.room, "occupancy", None)
            if room_chair and occ is not None:
                ws = occ.seating.workspace(seat)
                where = os.path.normpath(os.path.join(str(ws), doc))     # the seat is told the absolute path: a relative one has no base, and a confined seat is denied any other (P54-12)
                try:
                    (pathlib.Path(ws) / "_scratch" / "handoff").mkdir(parents=True, exist_ok=True)
                    ready = True
                except OSError:
                    pass                          # the order still lands; the chair gets the fallback instruction
            prep = "" if ready else "Create _scratch/handoff/ in your own workspace if needed, then "
            self._tell(seat, f"{seat}: you have compacted {comp} time(s), the limit. {prep}write your handoff document NOW as {where}: "
                             "what is done, what is open, and what a successor must not "
                             f"get wrong. Do not compact again. {then}", True, seated, ev)
            self._tell(oc, f"{seat} has compacted {comp} time(s): it is ordered to write {doc} and hand off"
                           f"{'; the room starts its successor' if room_chair else '; its successor is on the Desk'}.",
                       False, seated, ev)
            if room_chair:
                self._set_pending(seat, {"session_id": sid, "doc": doc, "ordered_at": self.clock()})
            self._desk(f"{seat} has compacted {comp} times and is ordered to hand off: open a successor window for "
                       f"it once {doc} is written.", ev, seat, seated)

    def _oc(self, seat, sid, role, lim, used, pct, comp, oc, seated, ledger=True, held=False):
        """The warm-handoff path, for an OC or a VAL chair, on its own tokens. `ledger`: only an OC's compaction
        snapshots its projection. `held`: the owner's hold lifts the seam and limit."""
        ev = {"session_id": sid, "seat": seat, "used": used, "pct": pct, "compactions": comp}
        values = f"{_k(used)} used{f' ({pct:g}% of its window)' if pct is not None else ''}" if used is not None else ""
        lim = handoff_override.limits(held, lim)
        told = False
        if used is not None and used >= lim["handoff"]:
            self._fire(sid, "oc_seam")
            if self._fire(sid, "oc_hard"):
                told = True
                msg = (f"{seat} is past the {role} limit ({values}; limit {_k(lim['handoff'])} used): hand off now, by "
                       "the warm handoff.")
                self._tell(seat, msg, True, seated, dict(ev, threshold="oc_hard"))
                self._desk(msg, dict(ev, threshold="oc_hard"), seat, seated)
        elif used is not None and used >= lim["seam"] and self._fire(sid, "oc_seam"):
            self._tell(seat, f"{seat} is at {values} (seam at {_k(lim['seam'])} used): find a seam for the warm handoff.",
                       False, seated, dict(ev, threshold="oc_seam"))
        # The room never closes the current OC at its hard stop (approve.capped), so it presses the swap instead: one urgent
        # reminder per OC_PRESS_S while no candidate or handoff request is live, and again if one fails. The cause is named as
        # it is: past the hard stop, past the handoff point, or compacted (orch#130). A reminder, not a guarantee the order is
        # obeyed. Past the handoff point or after a compaction the first reminder is the interval after the once-only order.
        past = (f"is past the hard stop ({values}; stop {_k(lim['hard'])} used)" if used is not None and used >= lim["hard"] else
                f"is past its handoff limit ({values}; limit {_k(lim['handoff'])} used)" if used is not None and used >= lim["handoff"] else
                f"has compacted {comp} time(s); OC sessions do not compact" if comp is not None and comp >= config.OC_MAX_COMPACTIONS
                else None)
        hard = used is not None and used >= lim["hard"]
        compacted = comp is not None and comp >= config.OC_MAX_COMPACTIONS
        first = told or (compacted and not self._said(sid, "oc_compaction"))      # its once-only order goes out this pass
        if ledger and seat in seated and past and not self._handing_off(seat):
            # The pass that sends the once-only order marks this bucket too, so the first press is the next bucket.
            if self._fire(sid, f"oc_press@{int(self.clock() // config.OC_PRESS_S)}") and (hard or not first):
                self._tell(seat, f"{seat} {past} with no successor starting: hand off now. You keep ruling until a successor "
                                 "is current.", True, seated, dict(ev, threshold="oc_press"))
        if ledger and comp and self.snapshot is not None and self._fire(sid, f"oc_snapshot_{comp}"):
            # oc#96 (cxc2 room:41233): the room snapshots its projection at each compaction it sees; a failure is one loud
            # line and never blocks anything.
            try:
                self.snapshot(seat, sid, comp)
            except Exception as e:                # noqa: BLE001 — told, never raised into the pass
                db.record(self.room.log, self.room.store, frm="room", to=[oc], kind="say", arc=self.room.arc,
                          body=f"{seat}: the room could not snapshot its context at compaction {comp}: "
                               f"{type(e).__name__}: {e}. Nothing is blocked.",
                          meta=dict(ev, event="snapshot_failed"))
        if comp is not None and comp >= config.OC_MAX_COMPACTIONS and self._fire(sid, "oc_compaction"):
            msg = f"{seat} has compacted {comp} time(s); OC sessions do not compact. Hand off by the warm handoff."
            self._tell(seat, msg, True, seated, dict(ev, threshold="oc_compaction"))
            self._desk(msg, dict(ev, threshold="oc_compaction"), seat, seated)

    def _handing_off(self, seat):
        """A candidate is booting, or a handoff request for the seat is open: the swap is already moving."""
        occ, reqs = getattr(self.room, "occupancy", None), getattr(self.room, "requests", None)
        return bool((occ is not None and occ.ref(seat, "candidate") is not None)
                    or (reqs is not None and reqs.open_for(seat)))
