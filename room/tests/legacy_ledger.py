"""Old-shape phase rulings for the tests that pin the ledger's historical fold (orch ledger S3).

The ledger no longer takes amend, check, defer, undefer, pass or reopen, but its history still holds them and as-of, rebuild and
export fold them. `rule` appends one such event exactly as the retired writer did, with no guard of its own, so those pins keep
reading real old-shape events. Nothing in room/ imports this."""
import json

from room import phases
from room.store import utc_now


def rule(service, op, actor="oc", generation=7, evidence="fixture walk", authority=("room:1",), request_id=None, **f):
    """Append one retired-op phase_rule event to `service`'s ledger; -> the first result dict (id, version, cursor)."""
    def work(tx):
        view = phases._snapshot(tx.query, service.arc)
        if op in ("pass", "reopen"):
            payload = {"phase_id": f["phase_id"]}
        elif op == "add_phase":
            payload = {"phase_id": f["phase_id"], "ordinal": len(view["phases"]), "fields": dict(f["fields"], id=f["phase_id"])}
        elif op == "add_item":
            fields = f["fields"]
            ordinal = tx.query("SELECT COALESCE(MAX(ordinal),-1)+1 FROM phase_items WHERE arc=? AND phase_id=?", (service.arc, f["phase_id"]))[0][0]
            payload = {"phase_id": f["phase_id"], "item_id": f["item_id"], "ordinal": ordinal, "revision": 1,
                       "board_keys": fields["board_keys"], "fields": {k: v for k, v in fields.items() if k != "board_keys"}}
        else:
            pid, ordinal, revision, raw, keys = tx.query(
                "SELECT phase_id,ordinal,revision,fields_json,board_keys_json FROM phase_items WHERE arc=? AND item_id=?",
                (service.arc, f["item_id"]))[0]
            current = json.loads(raw)
            payload = {"phase_id": pid, "ordinal": ordinal, "revision": revision, "item_id": f["item_id"]}
        record = {"phase": payload["phase_id"], "by": actor, "generation": generation, "at": utc_now(),
                  "evidence": evidence, "authority": list(authority)}
        if op in ("check", "defer", "undefer"):
            record["observation"] = current["acceptance"]
            if op == "defer":
                record.update(deferred=True, home=f["home"], trigger=f["trigger"])
        elif op == "amend":
            fields = f["fields"]
            target = fields.get("phase_id", pid)
            changed = dict(current, **{k: v for k, v in fields.items() if k in ("name", "description", "acceptance")})
            if target != pid:
                ordinal = tx.query("SELECT COALESCE(MAX(ordinal),-1)+1 FROM phase_items WHERE arc=? AND phase_id=?", (service.arc, target))[0][0]
            payload.update(phase_id=target, ordinal=ordinal, revision=revision + (changed["acceptance"] != current["acceptance"] or target != pid),
                           fields=changed, board_keys=fields.get("board_keys", json.loads(keys)))
            record["phase"] = target
        payload["record"] = record
        version = view["version"] + 1
        ev = tx.event(frm=actor, to=["room"], kind="system", arc=service.arc, refs=list(authority), body="phase " + op,
                      meta={"event": "phase_rule", "op": op, "payload": payload, "request_id": request_id or f"legacy-{version}",
                            "fingerprint": "legacy", "version": version, "actor": actor, "generation": generation})
        return ev, {"id": ev["id"], "version": version, "cursor": ev["source"]["rowid"]}
    ev, result = service.log.transact(work)
    service._publish(ev)
    return result
