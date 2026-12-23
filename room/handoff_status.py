"""Read-only handoff evidence and request-keyed alert episodes. No clock, I/O or recovery action."""
import json
import re


EVENTS = ("request_failed", "request_refused", "occupant_candidate", "occupant_activated", "booted",
          "boot_ack_refused", "spawn", "final_response", "handoff_reconcile_open", "handoff_unreconciled",
          "handoff_exchange_incomplete", "handoff_lease_closed", "steward_intent", "steward_action", "request_acked")
COLD = ("final_response", "booted")
ALERT_EVENTS = tuple(n for n in EVENTS if n != "final_response")    # fold's `alert` never reads a final_response (only its stage does)


def evidence(store, arc, kinds=EVENTS):
    """Only the relevant indexed events of `kinds`, scoped before selection (the fold orders them by rowid). The `COLD` kinds are
    capped and evicted from the Store (eviction.CAPPED_MAIL, eviction.PLAN), so with a cold reader their rows come from SQLite,
    hot ones included. A caller that needs only the alert passes ALERT_EVENTS and never decodes the largest cold kind."""
    cold = getattr(store, "cold", None)
    names = [n for n in kinds if cold is None or n not in COLD]
    found = [e for e in store.bucket(*(("event", name) for name in names)) if e.get("arc") == arc]
    for name in (n for n in COLD if n in kinds) if cold is not None else ():
        found += cold.by_kind(name, arc=arc)
    return tuple(found)


def _meta(event):
    return event.get("meta") or {}


def _place(event):
    return (event.get("source") or {}).get("rowid", 0)


def _superseded(request, events, failure):
    """The first later same-chair activation with its validated handoff ack. No boot/spawn or rename inference."""
    floor = max(request["generation"], request.get("successor") or request["generation"])
    arc = request.get("arc") or failure.get("arc")
    activated = {}
    for e in events:
        m = _meta(e)
        if (e.get("from") != "room" or e.get("arc") != arc or m.get("chair") != request["chair"]
                or _place(e) <= _place(failure)):
            continue
        rid, name = m.get("request"), m.get("event")
        if not rid or rid == request["id"]:
            continue
        if (name == "occupant_activated" and isinstance(m.get("generation"), int) and m["generation"] > floor
                and isinstance(m.get("predecessor"), int) and isinstance(m.get("sha256"), str)
                and re.fullmatch(r"[0-9a-f]{64}", m["sha256"])):
            activated[rid] = e
        elif name == "request_acked" and rid in activated:
            prior = activated[rid]
            if (m.get("kind") == "handoff" and m.get("generation") == _meta(prior)["predecessor"]
                    and m.get("sha256") == _meta(prior)["sha256"] and _place(e) > _place(prior)):
                return prior, e
    return None


def fold(request, events, receipt_id=None):
    """Named metadata only; callers project/redact the result before exporting it.

    A resume retains its generation. A failed start recovers its predecessor; a failed exchange recovers its successor.
    A wrapped request is not proof of reconciliation. An accepted boot ack proves recovery, not reconciliation.
    """
    rid, chair, generation = request["id"], request["chair"], request["generation"]
    successor = request.get("successor")
    events = sorted(events, key=_place)

    def bound(e):
        m = _meta(e)
        if e.get("from") != "room" or m.get("chair") != chair:
            return False
        if m.get("request") == rid or (m.get("exchange") or {}).get("request") == rid:
            return True
        return (m.get("event") == "handoff_unreconciled" and m.get("generation") == generation
                and successor is not None and m.get("successor") == successor)

    owned = [e for e in events if bound(e)]
    failures = [e for e in owned if _meta(e).get("event") in
                ("request_failed", "request_refused", "handoff_exchange_incomplete") or
                (_meta(e).get("event") == "handoff_unreconciled" and _meta(e).get("reconciled") is False)]
    failure = failures[0] if failures else None
    opened = [e for e in owned if _meta(e).get("event") == "handoff_reconcile_open"]
    reconciled = [e for e in owned if
                  (_meta(e).get("event") == "handoff_unreconciled" and _meta(e).get("reconciled") is True) or
                  (_meta(e).get("event") == "handoff_lease_closed" and
                   _meta(e).get("why") == "ledger reconcile: reconciled" and
                   any(_place(o) < _place(e) for o in opened))]
    incomplete = next((e for e in owned if _meta(e).get("event") == "handoff_exchange_incomplete"), None)
    exchange = "incomplete" if incomplete else request.get("exchange_status", "pending" if
        request.get("oc_exchange") and request.get("state") in ("activated", "ack_timeout", "acked") else "unknown")
    reconcile = "reconciled" if reconciled else "unreconciled" if any(
        _meta(e).get("event") == "handoff_unreconciled" and _meta(e).get("reconciled") is False for e in owned
    ) else "open" if opened else "unknown"

    stage, refs = "unknown", {}
    action = "unknown"
    if receipt_id:
        for e in events:
            m = _meta(e)
            if e.get("from") != "room" or m.get("receipt_id") != receipt_id:
                continue
            if m.get("event") == "steward_action":
                try:
                    detail = json.loads(m.get("detail", ""))
                except (ValueError, TypeError):
                    continue
                if not isinstance(detail, dict) or detail.get("seat") != chair:
                    continue
                action = "accepted" if m.get("outcome") == "ok" and detail.get("outcome") in (
                    "started", "recovered", "seated") else "refused" if m.get("outcome") == "refused" else "failed"
                stage, refs["action"] = "action accepted" if action == "accepted" else action, e["id"]

    target = successor if successor is not None else generation if failure else request.get("candidate") or generation
    after = _place(failure) if failure else request.get("from_row", 0)
    spawns = [e for e in events if e.get("from") == "room" and _meta(e).get("chair") == chair
              and _meta(e).get("generation") == target and _place(e) > after
              and ((_meta(e).get("event") == "spawn" and _meta(e).get("action") == "resume") if failure
                   else (_meta(e).get("event") in ("spawn", "occupant_candidate")))]
    recovered = []
    for index, spawn in enumerate(spawns):
        end = _place(spawns[index + 1]) if index + 1 < len(spawns) else float("inf")
        boots = [e for e in events if e.get("from") == "room" and _meta(e).get("chair") == chair
                 and _meta(e).get("generation") == target and _meta(e).get("event") == "booted"
                 and _place(spawn) < _place(e) < end]
        if failure and boots:
            recovered.append(boots[0])
        if index != len(spawns) - 1:
            continue
        stage, refs["spawn"] = "spawn", spawn["id"]
        if boots:
            boot = boots[0]
            stage, refs["boot_ack"] = "boot ack", boot["id"]
            live = next((e for e in events if e.get("from") == chair and
                         _meta(e).get("generation") == target and _meta(e).get("event") == "final_response"
                         and _place(boot) < _place(e) < end), None)
            if live:
                stage, refs["live_turn"] = "first live turn", live["id"]
        else:
            refused = next((e for e in events if e.get("from") == "room" and _meta(e).get("chair") == chair
                            and _meta(e).get("generation") == target and _meta(e).get("event") == "boot_ack_refused"
                            and _place(spawn) < _place(e) < end), None)
            if refused:
                stage, refs["refusal"] = "refused", refused["id"]
    if failure and not spawns:
        stage = "failure"
    if reconciled:
        stage, refs["reconciled"] = "handoff reconciled", reconciled[0]["id"]
    closures = [(e, "reconciled") for e in reconciled if not failure or _place(e) > _place(failure)]
    closures += [(e, "recovered") for e in recovered]
    superseded = _superseded(request, events, failure) if failure else None
    if superseded:
        closures.append((superseded[1], "superseded"))
    closed = min(closures, key=lambda pair: _place(pair[0])) if closures else None
    superseding = {}
    if closed and closed[1] == "superseded":
        activation, ack = superseded
        stage = "superseded"
        refs.update(superseding_activation=activation["id"], superseding_ack=ack["id"])
        superseding = {"superseding_request": _meta(activation)["request"], "superseding_generation": _meta(activation)["generation"]}
    doc = request.get("doc") or {}
    return {"request": rid, "chair": chair, "generation": generation, "candidate": request.get("candidate"),
            "successor": successor, "state": request.get("state"),
            "reason": (_meta(failure).get("why") if failure else None) or request.get("why"),
            "doc": {"sha256": doc.get("sha256"), "size": doc.get("size"),
                    "availability": "expired" if request.get("doc_kept") is False else "retained" if
                    doc.get("sha256") and doc.get("size") is not None else "unknown"},
            "ack": request.get("ack"), "exchange": exchange, "reconcile": reconcile,
            "stage": stage, "action": action, "evidence": refs,
            "alert": {"state": "closed" if closed and failure else "open" if failure else "none",
                      "opened": failure["id"] if failure else None,
                      "closed": closed[0]["id"] if closed and failure else None,
                      "resolution": closed[1] if closed and failure else None, **superseding}}
