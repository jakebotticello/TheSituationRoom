"""G28 S2 (REV 633029, orch 633047): the room's wake emitters toward the Steward, one attempt each, never on the caller's path.

    emit(log, store, arc, kind, fields, *, now=None, spawn=_spawn)

`kind` and `fields` are steward_link.FIELD_MAPS'. The source event (an ask, a refusal, an alarm, a handoff filing) is already durable
when this is called, and nothing here can change that: the send runs on its own thread, outside every mutation and approval lock,
and an exception from it is recorded, never raised. steward_link.send_event makes one attempt and keeps no queue; this adds none.
The outcome is one system row in this room's log, `steward_emit`: kind, event id, state (accepted | unknown | refused | not-linked |
invalid) and a short fixed detail. Ordinary emitters make one attempt. A caller supplying a fixed event_id may call again:
accepted delivery is read from the existing log; concurrent attempts are suppressed and failures are throttled for RETRY_S.
The caller keeps the fields and timestamp fixed, and owns the episode's closure; the retry clock never closes an episode.
"""
import threading
import time

from . import db, steward, steward_link

INVALID = "invalid"
_armed = False
_lock = threading.Lock()
_flights = set()
_retry_at = {}
RETRY_S = 60


def arm():
    """Runtime calls this once at boot (runtime.start). Until then emit is a no-op, so a unit test that drives an ask, a handoff or an
    alarm never starts a thread or sends; test_steward_emit pins that runtime arms it."""
    global _armed
    _armed = True


def _spawn(work):
    threading.Thread(target=work, name="steward_emit", daemon=True).start()


def accepted(store, event_id):
    """Read the existing outcome log, including after a daemon restart."""
    return any((e.get("meta") or {}).get("event_id") == event_id and e["meta"].get("state") == "accepted"
               for e in store.bucket(("event", "steward_emit")))


def emit(log, store, arc, kind, fields, *, now=None, spawn=_spawn, event_id=None):
    """Fire `kind` for the Steward and record how it went. -> None; the steward room itself emits nothing."""
    if not _armed or steward.is_steward_room():
        return
    key = (store, event_id)
    if event_id is not None:
        with _lock:
            if key in _flights or time.monotonic() < _retry_at.get(key, 0):
                return
            if accepted(store, event_id):
                return
            _flights.add(key)

    def work():
        try:
            ident = {"event_id": event_id} if event_id is not None else {}
            sent = steward_link.send_event(kind, fields, now=now, **ident)
            state, sent_id, detail, link = sent.state, sent.event_id, sent.detail, sent.link
            if event_id is not None and sent_id != event_id:
                state = "unknown"
        except ValueError as exc:                     # the sender's own check, named: a field this room built wrongly
            state, sent_id, detail, link = INVALID, event_id, str(exc)[:200], None
        except Exception as exc:                      # noqa: BLE001: the source event stands; only the way it went is lost
            state, sent_id, detail, link = "unknown", event_id, f"{type(exc).__name__} before the send finished", None
        try:
            db.record(log, store, frm="room", to=["room"], kind="system", arc=arc, body=f"steward {kind} {state}",
                      meta={"event": "steward_emit", "kind": kind, "state": state, "event_id": event_id or sent_id, "detail": detail,
                            "link": link})
        except Exception:                             # noqa: BLE001: nothing left to tell; the source row is untouched
            pass
        finally:
            if event_id is not None:
                with _lock:
                    _flights.discard(key)
                    _retry_at[key] = time.monotonic() + RETRY_S

    try:
        spawn(work)
    except Exception:
        with _lock:
            _flights.discard(key)
        raise
