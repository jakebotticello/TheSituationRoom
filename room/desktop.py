"""`say to=desktop`: an OC's note to the owner as a Windows toast, shown by the cockpit frame (frame/toasts.py).

    d = Desktop(store, log, arc)
    d.ready()          the frame polled the notice feed within HEARTBEAT_S; `say` refuses when it did not
    d.add(ev)          queue a logged say for the frame's next poll
    d.feed(after)      GET /api/notices: the unexpired notices past `after`, marked picked up; the poll is the heartbeat
    d.pass_()          the daemon tick: a notice no poll took within PICKUP_S is a room say to its sender

The log holds every body whole; the feed carries only what is still in memory, so a restart drops unshown notices (the
frame is polling again within a tick, and `say` refuses until it does). A pickup proves the frame fetched the notice,
never that Windows displayed it, and the sender is told no more than that."""
import threading
import time

from . import db

HEARTBEAT_S = 15
PICKUP_S = 30
KEEP_S = 10 * 60            # a notice older than this is never served
KEEP_N = 50
NOT_PICKED_UP = "NOT PICKED UP by desktop ({id}): the frame did not fetch it within {s} s"


class Desktop:
    def __init__(self, store, log, arc, now=time.time):
        self.store, self.log, self.arc, self.now = store, log, arc, now
        self._lock, self._polled, self._rows = threading.Lock(), None, []

    def ready(self):
        with self._lock:
            return self._polled is not None and self.now() - self._polled <= HEARTBEAT_S

    def add(self, ev):
        with self._lock:
            self._rows.append({"id": ev["id"], "seq": int(ev["id"].partition(":")[2]), "from": ev["from"], "body": ev["body"],
                               "at": self.now(), "picked": False})
            del self._rows[:-KEEP_N]

    def feed(self, after):
        now = self.now()
        with self._lock:
            self._polled = now
            rows = [r for r in self._rows if r["seq"] > after and now - r["at"] <= KEEP_S]
            for r in rows:
                r["picked"] = True
            return [{k: r[k] for k in ("id", "seq", "from", "body")} for r in rows]

    def pass_(self):
        """-> how many NOT PICKED UP says it recorded."""
        now = self.now()
        with self._lock:
            late = [r for r in self._rows if not r["picked"] and not r.get("told") and now - r["at"] > PICKUP_S]
            for r in late:
                r["told"] = True
        for r in late:
            db.record(self.log, self.store, frm="room", to=[r["from"]], kind="say", arc=self.arc, refs=[r["id"]],
                      body=NOT_PICKED_UP.format(id=r["id"], s=PICKUP_S),
                      meta={"event": "desktop_not_picked_up", "bridge": "desktop"})
        return len(late)
