"""G15 Fix A r2: tell the owner when a Claude conversation owner's Remote Control login lapses.

One system record is known: type "system", subtype "informational", a `content` that names "OAuth token unavailable" and
"/login". Each such record, no older than MAX_AGE_S when read, gets ONE room event to jake and the OC holders, in every mode,
and in Away mode ONE phone line from `_phone`, the only caller of the send. The phone outcome is its own event: sent, failed,
unpaired or unconfirmed (unknown, it may have gone; never worded "not reached", never retried). Filing is not delivery.

Alert only: no wake suppression, no state flag. A later assistant line is activity and suppresses nothing. This module holds
no recovery state and looks for no reconnect marker. The key is (session, record timestamp), looked up in the store before
filing, so a rescan or a restart files nothing and a second lapse (a new timestamp) alerts again.
If filing raises, the file's cursor goes back to where this batch began and the error goes on to the bridge's auth_lapse key:
the next ordinary pass reads the batch again, and the keys of lines already filed skip them. That is a replay on the pass
cadence, not a retry worker and not a delivery guarantee: a failure that never clears keeps the reader at that batch, so the
rest of this pass's sessions wait behind it (loudly), and a record that ages past MAX_AGE_S while it waits is not announced.
Limits: only this one record; Claude conversation owners only (prompts.oc_sessions); a lapse read more than MAX_AGE_S after it
was written (the daemon was down) is not announced; a first look at a transcript reads its last FIRST_TAIL bytes only; a crash
between the room event and the phone send leaves no phone outcome event, and the filed key keeps it from being sent later.
"""
import json
import os
import time

from . import clock, db, roomconfig, telegram

EVENT, PHONE_EVENT = "auth_lapse", "auth_lapse_phone"
MAX_AGE_S = 15 * 60
FIRST_TAIL = 256 * 1024
TEXT = "Claude login lapsed on {chair} (Remote Control): run /login in its pane"
PHONE_SAID = {"sent": "the phone line was sent", "failed": "the phone line send failed ({why}); delivery is not confirmed either way",
              "unpaired": "no phone is paired, so no phone line was sent",
              "unconfirmed": "the phone line is UNCONFIRMED: it may have been sent"}


def lapse(d):
    """The record's timestamp (epoch seconds) when `d` is the Remote Control lapse line, else None."""
    content = d.get("content")
    if d.get("type") != "system" or d.get("subtype") != "informational" or not isinstance(content, str):
        return None
    if "OAuth token unavailable" not in content or "/login" not in content:
        return None
    return clock.epoch(d.get("timestamp"))


class Detector:
    def __init__(self, log, store, arc, holders, mode, send, now=time.time):
        self.log, self.store, self.arc = log, store, arc
        self.holders, self.mode, self.send, self.now = holders, mode, send, now   # -> OC holders; -> the mode name; the phone send
        self._seen = {}            # (chair, session_id, path) -> {offset, ino, partial, drop, begin}, in memory

    def pass_(self, sessions):
        for chair, sid, path in sessions:
            key = (chair, sid, path)
            for raw in self._lines(key, path):
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                at = lapse(d) if isinstance(d, dict) else None
                if at is not None and self.now() - at <= MAX_AGE_S:
                    try:
                        self._alert(chair, sid, d["timestamp"])
                    except Exception:
                        s = self._seen[key]               # this file's cursor, as it stood when this batch began
                        s["offset"], s["partial"], s["drop"] = s["begin"]
                        raise

    def _lines(self, key, path):
        """Whole new lines since the last look. A first look, or a file that shrank or was replaced, starts FIRST_TAIL from
        the end and drops its first line, which may be cut."""
        try:
            st = os.stat(path)
        except OSError:
            return []
        s = self._seen.get(key)
        if s is None or st.st_size < s["offset"] or st.st_ino != s["ino"]:
            start = max(0, st.st_size - FIRST_TAIL)
            s = self._seen[key] = {"offset": start, "ino": st.st_ino, "partial": b"", "drop": start > 0}
        if st.st_size == s["offset"]:
            return []
        s["begin"] = (s["offset"], s["partial"], s["drop"])     # by value, after any first-look or reset above
        with open(path, "rb") as fh:
            fh.seek(s["offset"])
            got = fh.read()
        s["offset"] += len(got)
        *lines, s["partial"] = (s["partial"] + got).split(b"\n")
        if s["drop"] and lines:
            lines.pop(0)
            s["drop"] = False
        return lines

    def _alert(self, chair, sid, stamp):
        key = f"{EVENT}:{sid}:{stamp}"
        if key in {(e.get("meta") or {}).get("key") for e in self.store.bucket(("event", EVENT))}:
            return
        to, text = ["jake", *self.holders()], TEXT.format(chair=chair)
        arc = roomconfig.current().arc_of(chair) or self.arc
        ev = db.record(self.log, self.store, frm="room", to=to, kind="system", arc=arc, body=text,
                       meta={"event": EVENT, "key": key, "chair": chair, "session_id": sid, "at": stamp})
        if self.mode() == "away":
            self._phone(chair, key, text, ev, to, arc)

    def _phone(self, chair, key, text, ev, to, arc):
        """The one caller of the phone send. Its outcome is recorded as its own event; nothing is retried."""
        why = ""
        try:
            self.send(text, ev["id"])
            outcome = "sent"
        except telegram.TelegramUnpaired:
            outcome = "unpaired"
        except telegram.TelegramUnconfirmed:
            outcome = "unconfirmed"
        except Exception as e:  # noqa: BLE001 — a TelegramError, or an OSError out of the direct path: failed, and said
            outcome, why = "failed", telegram.scrub(f"{type(e).__name__}: {e}")
        db.record(self.log, self.store, frm="room", to=to, kind="system", arc=arc,
                  body=f"{chair}: " + PHONE_SAID[outcome].format(why=why),
                  meta={"event": PHONE_EVENT, "key": key, "chair": chair, "outcome": outcome})
