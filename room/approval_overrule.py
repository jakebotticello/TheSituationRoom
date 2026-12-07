"""The owner's one-call permission override. Log owns every write, including admission."""
import copy
import hashlib
import json
import re

from . import config, db, resolve
from .codex import SECRET_SHAPED, mask_userinfo
from .rules import SECRET_WHY

TRANSPORT = frozenset({"threadId", "turnId", "itemId", "approvalId", "startedAtMs"})
SELECT = """SELECT c.id,c.identity_json,c.call_json,c.call_sha256,c.state,c.final_event_id,
                   o.issue_event_id,o.mode,o.state,o.consumed_event_id
            FROM approval_calls c LEFT JOIN approval_overrules o ON o.approval_id=c.id"""
LIST_SELECT = SELECT.replace("c.call_json", "''").replace("o.consumed_event_id", "o.consumed_event_id,c.rowid")   # no private call; rowid orders it
ANSWERED_MAX = 100                                      # history shown under Answered; the actionable set is never capped
FINDING_MAX = 200                                       # characters of the Steward's one-line finding kept on the issue event
STEWARD_REFUSED_CLASSES = frozenset({"secret", "config surface"})   # denies the Steward never overrules: OC's narrowing (orch 808137, §2.14)
SHELL_METHOD = "item/commandExecution/requestApproval"       # the one Codex context that is a single tool call with no checks
# A re-judged class the Steward may overrule: policy classes where the rules named what the call is. This proves no more than
# the rules do (a class is not a proof that no secret is reachable). An allow-list: unjudged, opaque, empty and any class not
# here go to the owner. "git push" is deliberately absent: a push goes only through the protected broker, and a retry admitted
# ahead of the rules would bypass it.
STEWARD_JUDGED_CLASSES = frozenset({"default", "routine", "question", "delete", "destructive", "history rewrite", "git commit",
                                    "sweep add", "sweep commit", "desk worktree git", "desk branch delete", "test run",
                                    "test run form", "node syntax check", "eng read probe", "run local"})
ORDER_PREVIEW_MAX = 1500                              # bytes of redacted call a retry order carries
# Prefix: the key (it may carry a _key or _value suffix), its own closing quote, one separator run of space : =, then the
# value's opening quote, so the separator never eats the value's leading space. An escaped quote (a serialized call,
# \"password\": \"x\") counts, a backslash only before a quote, so canon\secret\x is not a key. A value opened by a quote
# runs to its closing quote, spaces included; with no opening quote it is one unquoted word.
SECRET_VALUE = re.compile(r"""(?i)(bearer\s+|(?:token|authorization|api[_-]?key|password|secret)(?:[_-]?(?:key|value))?(?:\\?["'])?[\s:=]+(?:\\?["'])?(?:(?:basic|bearer|digest|negotiate|token)\s+)?)((?<=")(?:[^"\\]|\\(?!"))+|(?<=')(?:[^'\\]|\\(?!'))+|(?<!["'])(?:[^\s"'\\]|\\(?!["']))+)""")
SECRET_KEYS = re.compile(r"(?i)authorization|token|api[_-]?key|passw|secret|credential|private[_-]?key")   # a substring of the key: client_secret, GITHUB_TOKEN, accessToken


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def redacted(value):
    if isinstance(value, dict):
        return {k: "[redacted]" if SECRET_KEYS.search(k) else redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redacted(v) for v in value]
    if isinstance(value, str):
        value = SECRET_VALUE.sub(r"\1[redacted]", mask_userinfo(value))
        return SECRET_SHAPED.sub(lambda m: (m.group(1) or "") + "[redacted]", value)
    return value


def flag_targets(log, arc, ids):
    """The OC's jake_needed ids -> [{approval, call_sha256}], all or none: each must be a recorded denied call of this room
    and arc, else a ValueError names it. The call itself is never read."""
    out = []
    for target in ids:
        rows = log.approval_read(LIST_SELECT + " WHERE c.id=? OR c.final_event_id=?", (target, target))
        if not rows:
            raise ValueError(f"jake_needed: {target} is not a recorded permission call")
        row, identity = rows[0], json.loads(rows[0][1])
        if identity.get("room_id") != config.PROJECT or identity.get("arc") != arc:
            raise ValueError(f"jake_needed: {target} belongs to another room or arc")
        if row[4] != "denied":
            raise ValueError(f"jake_needed: {target} is {row[4]}, not denied")
        flag = {"approval": row[5] or row[0], "call_sha256": row[3]}
        if flag not in out:
            out.append(flag)
    return out


class Overrules:
    def __init__(self, approvals):
        self.approvals = approvals
        self._recover()

    @property
    def room(self):
        return self.approvals.room

    def identity(self, chair, generation=None):
        proof = self.approvals.session_of(chair) or {}
        return {"room_id": config.PROJECT, "arc": self.room._arc(chair) if self.room else config.ROOM_ARC, "chair": chair,
                "generation": proof.get("generation") if generation is None else generation,
                "session": proof.get("occupant_session"), "vendor": proof.get("vendor"),
                "launch_sha256": proof.get("launch_sha256"),
                "workspace": resolve.real(self.approvals.workspace_of(chair) or "")}

    def bind(self, chair, payload, generation, action_context=None):
        identity = self.identity(chair, generation)
        proof = self.approvals.session_of(chair) or {}
        valid = (type(generation) is int and generation == proof.get("generation")
                 and bool(identity["session"]) and payload.get("session_id") == identity["session"]
                 and self._launch_valid(identity))
        call = {k: copy.deepcopy(payload.get(k)) for k in ("tool_name", "tool_input", "cwd", "permission_mode")}
        call["workspace"] = identity["workspace"]
        if action_context is not None:
            action = copy.deepcopy(action_context)
            action["params"] = {k: v for k, v in action.get("params", {}).items() if k not in TRANSPORT}
            call["action_context"] = action
        raw = canonical(call)
        return {"identity": identity, "raw": raw, "sha": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
                "valid": valid}

    def _read(self, target):
        if not isinstance(target, str):
            raise ValueError("approval must name one recorded permission call")
        rows = self.room.log.approval_read(SELECT + " WHERE c.id=? OR c.final_event_id=?", (target, target))
        if not rows:
            raise ValueError("approval unavailable: no complete recorded call")
        return rows[0]

    def _handed_off(self, identity):
        """The handoff wording when a LATER generation now holds the recorded chair, else None: a missing session or a changed launch or
        workspace names no cause, so those keep the old text. Words only: nothing rebinds (Coding_Harness_Canon 2.15, P44-2)."""
        asked, now = identity.get("generation"), (self.approvals.session_of(identity["chair"]) or {}).get("generation")
        if type(asked) is int and type(now) is int and now > asked:
            return (f"the seat that asked (g{asked}) has handed off to g{now}; an overrule binds to the process that asked, so this one "
                    "can no longer be used. A fresh submission by the current seat gets normal room judgment.")
        return None

    @staticmethod
    def _launch_valid(identity):
        stamp = identity.get("launch_sha256")
        return isinstance(stamp, str) and re.fullmatch(r"[a-f\d]{64}", stamp) is not None

    def _event(self, tx, identity, name, body, refs, frm="room", kind="system", **meta):
        return tx.event(frm=frm, to=[identity["chair"]], kind=kind, arc=identity["arc"], body=body,
                        refs=refs, meta={"event": name, **identity, **meta})

    def _publish(self, events):
        for event in events:
            db.publish(self.room.log, self.room.store, event)

    def _recover(self):
        if self.room is None:
            return
        rows = self.room.log.approval_read(SELECT + " WHERE c.state='pending'")
        if not rows:
            return
        def work(tx):
            events = []
            for row in rows:
                identity = json.loads(row[1])
                if row[8] == "issued":
                    events.append(self._expire(tx, row, "original hold interrupted"))
                events.append(self._event(tx, identity, "approval_interrupted", "Original permission hold interrupted; admission is unknown.",
                                          [row[0]], approval=row[0], call_sha256=row[3]))
                tx.run("UPDATE approval_calls SET state='denied',identity_json=? WHERE id=? AND state='pending'",
                       (canonical(dict(identity, session=None)), row[0]))
            return events
        self._publish(self.room.log.transact(work))

    def _expire(self, tx, row, reason):
        identity = json.loads(row[1])
        ev = self._event(tx, identity, "approval_overrule_expired", f"Overrule expired: {reason}", [row[0], row[6]],
                         approval=row[5] or row[0], state="expired", call_sha256=row[3])
        tx.run("UPDATE approval_overrules SET state='expired',reason=? WHERE approval_id=? AND state='issued'",
               (reason, row[0]))
        return ev

    def preview(self, target):
        row = self._read(target)
        identity = json.loads(row[1])
        valid = (type(identity["generation"]) is int and bool(identity["session"]) and self._launch_valid(identity)
                 and identity == self.identity(identity["chair"]))
        if row[8] == "issued" and not valid:
            def work(tx):
                fresh = tx.query(SELECT + " WHERE c.id=?", (row[0],))[0]
                return [self._expire(tx, fresh, "occupant or workspace changed")] if fresh[8] == "issued" else []
            self._publish(self.room.log.transact(work))
            row = self._read(target)
        if not valid and row[8] != "expired":
            raise ValueError("approval unavailable: " + (self._handed_off(identity) or "current verified occupant is missing or changed"))
        return {"approval": target, **identity, "call_sha256": row[3], "call": redacted(json.loads(row[2])),
                "state": row[8] or row[4], "mode": row[7] or ("held" if row[4] == "pending" else "retry"),
                "available": valid, "id": row[6]}

    def preview_for_steward(self, arc, target):
        """The Steward's view of one deny (orch#262 P36-20): preview()'s payload, redacted call included, and only for what the owner's Desk
        card lists as open for this arc right now: a DENIED call the OC flagged for the owner. A held call, an unflagged, dismissed,
        superseded or overruled one, another arc's, or one whose occupant changed is refused by name. A read: nothing is written."""
        row = self._read(target)
        identity = json.loads(row[1])
        if identity.get("arc") != arc:
            raise ValueError("approval unavailable: it belongs to another arc")
        approval = row[5] or row[0]
        open_denies = {(v["approval"], v["call_sha256"]) for v in self.rows(arc)["approvals"] if v["state"] == "denied"}
        if (approval, row[3]) not in open_denies:
            raise ValueError("not an open deny the OC flagged for the owner (a held, unflagged, dismissed, superseded or overruled call is not shown)")
        return self.preview(target)

    def steward_issued(self, target, call_sha256):
        """-> {id, state, mode, chair} of the overrule the Steward issued for this call, or None. A read of the overrule row and its issue event,
        for a receipt that has an intent and no outcome: it says whether the issue happened, so the caller never issues twice."""
        row = self._read(target)
        if row[3] != call_sha256 or not row[6]:
            return None
        found = self.room.log.approval_read("SELECT meta_json FROM events WHERE rowid=?", (int(row[6][5:]),)) if re.fullmatch(r"room:\d+", row[6]) else None
        if not found or (json.loads(found[0][0]) or {}).get("by") != "steward":
            return None
        return {"id": row[6], "state": row[8], "mode": row[7], "chair": json.loads(row[1])["chair"]}

    def _dismissed(self, arc, query=None):
        return {r[0] for r in (query or self.room.log.approval_read)(
            "SELECT json_extract(meta_json,'$.approval') FROM events WHERE arc=? "
            "AND json_extract(meta_json,'$.event')='approval_dismissed'", (arc,))}

    def _flagged(self, arc, query=None):
        """{(approval, call_sha256)} the OC flagged as needing the owner: the jake_needed of this arc's notes (mcp.note_write), less
        the flags of a note that a later note supersedes or retires (a retire is a tombstone note carrying `supersedes`), so
        the OC withdraws a flag the way it withdraws any note. Another, still-live flag on the same pair keeps counting.
        `query` is a transaction's read when the caller needs the answer inside its write."""
        notes = (query or self.room.log.approval_read)(
            "SELECT rowid, json_extract(meta_json,'$.jake_needed'), json_extract(meta_json,'$.supersedes') FROM events "
            "WHERE arc=? AND json_extract(meta_json,'$.event')='note' AND (json_extract(meta_json,'$.jake_needed') IS NOT NULL "
            "OR json_extract(meta_json,'$.supersedes') IS NOT NULL)", (arc,))
        gone = {i for _, _, sup in notes if sup for i in json.loads(sup)}
        return {(t["approval"], t["call_sha256"]) for rowid, flags, _ in notes
                if flags and f"room:{rowid}" not in gone for t in json.loads(flags)}

    def rows(self, arc):
        """The Desk's permission list: {approvals, answered, due}. `approvals` is every row the owner can still act on, picked from
        the whole arc BEFORE any cap: pending, or denied and flagged by the OC as needing the owner (this approval and call hash
        only); no overrule yet, the same live occupant, not dismissed, and not overtaken by a later allowed call with the
        same verified identity and call hash. Repeats of one identity and hash show once, newest first, so a later unflagged
        repeat hides an older flagged one. Everything else is history: `answered`, newest ANSWERED_MAX. `due` counts `approvals`."""
        rows = self.room.log.approval_read(LIST_SELECT + " WHERE c.arc=? ORDER BY c.rowid DESC", (arc,))
        allowed = {}
        for row in rows:
            if row[4] == "allowed":
                allowed.setdefault((row[1], row[3]), row[10])        # the newest allowed rowid per identity and call
        dismissed, flagged, seen, due, answered = self._dismissed(arc), self._flagged(arc), set(), [], []
        for row in rows:
            if row[4] == "allowed" and not row[6]:
                continue
            identity = json.loads(row[1])
            valid = type(identity["generation"]) is int and bool(identity["session"]) and self._launch_valid(identity)
            valid = valid and identity == self.identity(identity["chair"])
            approval = row[5] or row[0]
            view = {"approval": approval, **identity, "call_sha256": row[3],
                    "state": ("expired" if not valid and row[8] == "issued" else row[8]) or row[4],
                    "mode": row[7] or ("held" if row[4] == "pending" else "retry"),
                    "available": valid, "reason": "" if valid else self._handed_off(identity) or "current verified occupant unavailable"}
            key = (row[1], row[3])
            if row[8] is not None:
                seen.add(key)        # a newer identical deny already took an overrule: an older repeat must not become Open
            if row[8] is None and row[4] in ("pending", "denied") and valid:
                if approval in dismissed:
                    view.update(state="dismissed", reason="dismissed by the owner")
                elif allowed.get(key, 0) > row[10]:
                    view.update(state="superseded", reason="a later identical call was allowed")
                elif key in seen:
                    view.update(state="superseded", reason="a newer identical deny is listed")
                elif row[4] == "denied" and (approval, row[3]) not in flagged:
                    view.update(reason="not flagged as needing the owner")
                else:
                    seen.add(key)
                    due.append(view)
                    continue
                seen.add(key)
            answered.append(view)
        return {"approvals": due, "answered": answered[:ANSWERED_MAX], "due": len(due)}

    def dismiss(self, payload, principal):
        """The owner sets one denied call aside. A log event only: no approval_calls or approval_overrules write, so it grants and
        revokes nothing; a held or issued call stays on the list. Repeating it returns the first event."""
        if principal != "jake":
            raise ValueError("only the authenticated owner may dismiss a permission call")
        if not isinstance(payload, dict) or set(payload) != {"approval", "call_sha256"}:
            raise ValueError("dismiss accepts exactly approval and call_sha256")
        row = self._read(payload["approval"])
        identity = json.loads(row[1])
        approval = row[5] or row[0]
        if payload["call_sha256"] != row[3]:
            raise ValueError("call hash changed; reload the list")
        if row[4] != "denied" or row[8] is not None:
            raise ValueError(f"only a denied call with no overrule can be dismissed; this one is {row[8] or row[4]}")
        def work(tx):
            found = tx.query("SELECT rowid FROM events WHERE arc=? AND json_extract(meta_json,'$.event')='approval_dismissed' "
                             "AND json_extract(meta_json,'$.approval')=?", (identity["arc"], approval))
            if found:
                return [], "room:" + str(found[0][0])
            ev = tx.event(frm="room", to=["room"], kind="system", arc=identity["arc"],
                          body=f"The owner dismissed permission call {approval} from the Desk list.",
                          refs=[approval], meta={"event": "approval_dismissed", "approval": approval,
                                                 "call_sha256": row[3], "chair": identity["chair"], "by": "jake"})
            return [ev], ev["id"]
        events, event = self.room.log.transact(work)
        self._publish(events)
        return {"id": event, "approval": approval, "call_sha256": row[3], "chair": identity["chair"], "state": "dismissed"}

    @staticmethod
    def _event_row(tx, event_id):
        """(meta, body) of the log event named "room:<rowid>", read inside the transaction, or None."""
        if not isinstance(event_id, str) or not re.fullmatch(r"room:\d+", event_id):
            return None
        found = tx.query("SELECT meta_json,body FROM events WHERE rowid=?", (int(event_id[5:]),))
        return (json.loads(found[0][0]), found[0][1]) if found else None

    def _rejudge(self, row, identity):
        """BEFORE the transaction (Rules.evaluate can reach git through worktrees.roots_of, so it must not sit under the log
        lock): judge the stored call as the rules would today, every adapter check of it (a Codex patch's tool_input holds only
        its first path), with the original chair, cwd, workspace and verified context. A cap or adapter-policy deny never
        reached the rules, and a retry is admitted before they run, so the deny's own label proves nothing about reach. The
        call is never executed. Anything missing, malformed, unjudged or errored goes to the owner."""
        why = "the stored call cannot be re-judged for secret or config reach, so it goes to the owner"
        try:
            call = json.loads(row[2])
            action = call.get("action_context")
            if action is None or (isinstance(action, dict) and "checks" not in action and action.get("method") == SHELL_METHOD):
                checks = [{"tool_name": call.get("tool_name"), "tool_input": call.get("tool_input")}]     # a genuine single-tool call
            elif isinstance(action, dict) and isinstance(action.get("checks"), list) and action["checks"]:
                checks = action["checks"]                       # a patch: every path it reaches is a check
            else:
                raise ValueError(why)                           # a patch context without its checks, or one we do not know
            chair, context = identity["chair"], dict(self.approvals.session_of(identity["chair"]) or {}, session_id=identity["session"])
            for check in checks:
                if not isinstance(check, dict) or not isinstance(check.get("tool_name"), str) or not isinstance(check.get("tool_input"), dict):
                    raise ValueError(why)
                verdict = self.approvals.rules.evaluate(check["tool_name"], check["tool_input"], call.get("cwd"),
                                                        self.approvals.workspace_of(chair), chair=chair, context=context)
                if not isinstance(verdict, dict):
                    raise ValueError(why)
                if verdict.get("class") in STEWARD_REFUSED_CLASSES:
                    raise ValueError("the stored call reaches a secret or config surface, so it goes to the owner, not the Steward")
                if verdict.get("class") not in STEWARD_JUDGED_CLASSES:          # unjudged, opaque, empty or unknown: the owner
                    raise ValueError(why)
        except json.JSONDecodeError as e:
            raise ValueError(why) from e
        except ValueError:
            raise
        except Exception as e:
            raise ValueError(why) from e

    def _steward_gate(self, tx, fresh, identity, judged):
        """Stew's rail (orch#262 P36-20): the OC-flagged, still-open deny the owner's Desk card shows, judged as transaction reads
        immediately before the INSERT. `judged` is the row _rejudge evaluated: the stored call, hash and identity must still
        be exactly it. Refuses by name; any doubt about secret, key, credential or config reach goes to the owner."""
        if fresh[1:4] != judged[1:4]:
            raise ValueError("the stored call changed after it was judged")
        if fresh[4] != "denied":
            raise ValueError(f"only a denied call can be overruled by the Steward; this one is {fresh[4]} (a held call stays the owner's)")
        if fresh[6]:
            if fresh[8] == "issued" and (self._event_row(tx, fresh[6]) or ({}, ""))[0].get("by") == "steward":
                return                                  # the Steward's own duplicate: issue() hands back its first receipt
            raise ValueError(f"this call's overrule is already {fresh[8]}, or was issued by the owner; the Steward cannot issue a second")
        approval = fresh[5] or fresh[0]
        if (approval, fresh[3]) not in self._flagged(identity["arc"], tx.query):
            raise ValueError("not flagged by the OC as needing the owner")
        if approval in self._dismissed(identity["arc"], tx.query):
            raise ValueError("dismissed by the owner")
        if tx.query("SELECT 1 FROM approval_calls WHERE arc=? AND identity_json=? AND call_sha256=? "
                    "AND rowid>(SELECT rowid FROM approval_calls WHERE id=?) LIMIT 1",
                    (identity["arc"], fresh[1], fresh[3], fresh[0])):
            raise ValueError("a later identical call exists; the Steward overrules only the newest")
        found = self._event_row(tx, fresh[5])
        if not found:
            raise ValueError("the stored deny cannot be read, so the Steward cannot judge it; it goes to the owner")
        meta, body = found
        text = " ".join(str(x) for x in (meta.get("class"), meta.get("rung"), meta.get("rule"), body))
        if meta.get("class") in STEWARD_REFUSED_CLASSES or SECRET_WHY in text or SECRET_KEYS.search(text):
            raise ValueError("a secret, credential or config-class deny goes to the owner, not the Steward")

    @staticmethod
    def _steward_finding(payload):
        """The Steward's body is exactly approval, call_sha256 and finding; -> the finding as one redacted line."""
        if not isinstance(payload, dict) or set(payload) != {"approval", "call_sha256", "finding"}:
            raise ValueError("the Steward overrule takes exactly approval, call_sha256 and finding")
        if not isinstance(payload["finding"], str) or not payload["finding"].strip():
            raise ValueError("finding must be one non-empty line")
        return " ".join(redacted(payload["finding"]).split())[:FINDING_MAX]

    def issue(self, payload, principal):
        steward = principal == "steward"
        if steward:
            finding = self._steward_finding(payload)
        elif principal != "jake":
            raise ValueError("only the authenticated owner may overrule a permission call")
        elif not isinstance(payload, dict) or set(payload) - {"approval", "call_sha256", "body"}:
            raise ValueError("overrule accepts only approval, call_sha256 and optional body")
        elif "body" in payload and (not isinstance(payload["body"], str) or payload["body"].strip().lower() != "chimichanga"):
            raise ValueError("reply must be the exact standalone word chimichanga")
        target = payload.get("approval")
        row = self._read(target)
        identity = json.loads(row[1])
        if payload.get("call_sha256") != row[3]:
            raise ValueError("call hash changed; reload the complete preview")
        if (type(identity["generation"]) is not int or not identity["session"] or not self._launch_valid(identity)
                or identity != self.identity(identity["chair"])):
            raise ValueError("approval unavailable: current occupant or execution context changed")
        call_id = row[0]
        if steward:
            self._rejudge(row, identity)
        def work(tx):
            if identity != self.identity(identity["chair"]):
                raise ValueError("occupant changed before permission could be issued")
            fresh = tx.query(SELECT + " WHERE c.id=?", (call_id,))[0]
            if steward:
                self._steward_gate(tx, fresh, identity, row)
            if fresh[6]:
                return [], {"id": fresh[6], "state": fresh[8], "mode": fresh[7]}
            if fresh[4] == "allowed":
                raise ValueError("call already allowed; no second admission is authorized")
            mode = "held" if fresh[4] == "pending" else "retry"
            text = ("Permission issued; the original held call will continue; do not retry." if mode == "held" else
                    self._retry_text(target, fresh, "The Steward, on the owner's delegated authority," if steward else "The owner"))
            by = {"by": "steward", "finding": finding} if steward else {}
            ev = self._event(tx, identity, "approval_overrule", text, [target], frm="room" if steward else "jake", kind="order",
                             approval=fresh[5] or fresh[0], call_sha256=fresh[3], mode=mode, state="issued", **by)   # the key every reader joins on
            tx.run("INSERT INTO approval_overrules(approval_id,issue_event_id,mode,state) VALUES (?,?,?,'issued')",
                   (call_id, ev["id"], mode))
            return [ev], {"id": ev["id"], "state": "issued", "mode": mode}
        events, receipt = self.room.log.transact(work)
        self._publish(events)
        return {**receipt, "approval": target, "call_sha256": row[3], "chair": identity["chair"],
                **({"by": "steward"} if steward else {})}

    @staticmethod
    def _retry_text(target, row, who="The owner"):
        """The retry order's body. The preview is redacted BEFORE it is cut, and is only a pointer to the call: the seat
        retries the ORIGINAL call, never this text."""
        call = redacted(json.loads(row[2]))
        text = canonical({k: call.get(k) for k in ("tool_name", "tool_input", "cwd")})
        raw = text.encode("utf-8")
        shown = raw[:ORDER_PREVIEW_MAX].decode("utf-8", "ignore")
        clipped = len(raw) > ORDER_PREVIEW_MAX
        return (f"{who} overruled deny {target} (call hash {row[3][:12]}): retry your ORIGINAL call once, in this process only. "
                f"Preview, redacted{' and clipped' if clipped else ''}, for finding it: {shown}{'…' if clipped else ''} "
                f"Retry the exact call you made, never this text. If you cannot recover the original, stop and say so.")

    def record(self, binding, meta, body):
        identity = binding["identity"]
        def work(tx):
            ev = self._event(tx, identity, "approval_pending", body, [], **meta, call_sha256=binding["sha"])
            tx.run("INSERT INTO approval_calls(id,room_id,arc,chair,generation,session,vendor,workspace,"
                   "identity_json,call_sha256,call_json,state) VALUES (?,?,?,?,?,?,?,?,?,?,?,'pending')",
                   (ev["id"], identity["room_id"], identity["arc"], identity["chair"], identity["generation"],
                    identity["session"] if binding["valid"] else None, identity["vendor"], identity["workspace"],
                    canonical(identity if binding["valid"] else dict(identity, session=None)), binding["sha"], binding["raw"]))
            return ev
        ev = self.room.log.transact(work)
        self._publish([ev])
        return ev["id"]

    def _consume(self, tx, row, meta, what):
        """`what` finishes "<issuer> overruled ...". The issuer is the issue event's own `by` (P36-38); an issue event that
        cannot be read refuses rather than naming the owner for what may be the Steward's overrule."""
        issued = self._event_row(tx, row[6])
        if issued is None:
            raise ValueError("the overrule's issue event cannot be read, so its issuer is unknown")
        if issued[0].get("by") not in (None, "steward"):
            raise ValueError("the overrule's issue event names an issuer this room does not know")
        steward = issued[0].get("by") == "steward"
        by = {"by": "steward"} if steward else {}
        who = "The Steward, on the owner's delegated authority," if steward else "The owner"
        reason = f"{who} overruled {what}"
        identity = json.loads(row[1])
        ev = self._event(tx, identity, "approval", reason, [row[0], row[6]],
                         **dict(meta, decision="allow", rung="Jake overrule", call_sha256=row[3], **by))
        consumed = self._event(tx, identity, "approval_overrule_consumed", "Permission consumed: one call allowed; running is unproven.",
                               [row[0], row[6], ev["id"]], approval=row[5] or row[0], call_sha256=row[3], state="consumed", **by)
        tx.run("UPDATE approval_overrules SET state='consumed',consumed_event_id=? WHERE approval_id=? AND state='issued'",
               (consumed["id"], row[0]))
        tx.run("UPDATE approval_calls SET state='allowed',final_event_id=COALESCE(final_event_id,?) WHERE id=?",
               (ev["id"], row[0]))
        return [ev, consumed], ev

    def retry(self, binding, meta):
        if self.room is None or not binding["valid"]:
            return None
        identity = binding["identity"]
        candidates = self.room.log.approval_read(SELECT + " WHERE c.chair=? AND o.state='issued' AND o.mode='retry'",
                                                (identity["chair"],))
        if not candidates:
            return None
        def work(tx):
            events = []
            if identity != self.identity(identity["chair"]):
                return events, None
            for candidate in candidates:
                row = tx.query(SELECT + " WHERE c.id=?", (candidate[0],))[0]
                if row[8] != "issued":
                    continue
                if json.loads(row[1]) != identity:
                    events.append(self._expire(tx, row, "occupant or workspace changed"))
                elif row[3] == binding["sha"]:
                    new, ev = self._consume(tx, row, meta, "the recorded exact permission call.")
                    return events + new, ev
            return events, None
        events, ev = self.room.log.transact(work)
        self._publish(events)
        return ev

    def finish(self, target, meta, reason, ask=None):
        def work(tx):
            final_meta, final_reason = meta, reason
            row = tx.query(SELECT + " WHERE c.id=?", (target,))[0]
            if row[4] != "pending":
                raise ValueError("permission hold already resolved or interrupted")
            identity = json.loads(row[1])
            if identity["session"] and identity != self.identity(identity["chair"]):
                final_meta = dict(meta, decision="deny")
                final_reason = "Occupant or execution context changed during the permission hold."
            if row[8] == "issued" and row[7] == "held":
                if identity == self.identity(identity["chair"]):
                    return self._consume(tx, row, final_meta, "the held original permission call.")
                expired = [self._expire(tx, row, "occupant or workspace changed")]
            else:
                expired = []
            ev = self._event(tx, identity, "approval", final_reason, [target] + ([ask] if ask else []),
                             **dict(final_meta, call_sha256=row[3]))
            tx.run("UPDATE approval_calls SET state=?,final_event_id=? WHERE id=? AND state='pending'",
                   ("allowed" if final_meta["decision"] == "allow" else "denied", ev["id"], target))
            return expired + [ev], ev
        events, ev = self.room.log.transact(work)
        self._publish(events)
        return ev

    def call_sha(self, target):
        return self._read(target)[3]

    def held_issued(self, target):
        row = self._read(target)
        return row[4] == "pending" and row[8] == "issued" and row[7] == "held"
