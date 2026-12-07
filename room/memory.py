"""oc#190: seats' memories go through the room (owner room:140124, REV room:140255, oc room:140290, 141305). A chair
proposes a memory, the code checks it, OC rules on its fit, and the Desk's call has the daemon write the exact payload OC
accepted, plus its MEMORY.md line. No chair writes the memory folder itself.

    m = Memory(room)
    m.propose(chair, arc, args)     checked, rendered and pinned: the file's bytes and the target's base, said to OC
    m.rule(chair, id, verdict, why) OC accepts or rejects; an accept is said to the Desk
    m.write(chair, id)              the accepted bytes, if nothing moved, then the index line; both read back. A file
                                    written without its line is partial, and a retry writes only the line
    m.listed()                      every proposal and its state

A proposal's state is folded from its room events (meta.event "memory"), so a restart loses nothing. `check` is the one
owner of what may be written where: propose, the accept and the write all call it.

Deferred (oc room:141305 D1): retiring or merging a memory under a DIFFERENT name, which deletes a file. HOME: an oc#190
follow-up. TRIGGER: the first time OC rules that a memory must be removed or merged. A replace is same-name only.
"""
import hashlib
import json
import os
import re
import tempfile
import threading

from . import config, db, resolve, roles as role_table, roomconfig, transcript
from .jsonstore import file_sha256

EVENT = "memory"
TYPES = ("user", "feedback", "project", "reference")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
INDEX = "MEMORY.md"
BODY_BYTES = 6144
LINE_CHARS = 200
ABSENT = "absent"
PARTIAL = "partial"                      # the file is written and its index line isn't: the Desk retries the line
OPEN = ("proposed", "accepted", PARTIAL)
FIELDS = ("name", "description", "type", "body", "index", "replaces")


class Refused(ValueError):
    """What the room refuses. The message is what the chair reads."""


def folder():
    """The project's memory folder, where Claude keeps it for the repo's own path."""
    return os.path.join(str(config.PROJECTS_DIR), transcript.slug(os.path.normpath(str(config.PROJECT_DIR))), "memory")


def render(name, description, type_, body):
    """The file's bytes. The description is a JSON string, which YAML reads as a quoted scalar whatever it holds."""
    return (f"---\nname: {name}\ndescription: {json.dumps(description, ensure_ascii=False)}\nmetadata:\n"
            f"  type: {type_}\n---\n\n{body.strip()}\n").encode("utf-8")


def _read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _norm(text):
    return " ".join(text.split())


def _body_of(text):
    """A memory file's body: what follows its frontmatter, or the whole text when it has none."""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            return text[end + 4:]
    return text


def _one_line(value, what):
    if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
        raise Refused(f"{what} is one non-empty line")
    if len(value.strip()) > LINE_CHARS:
        raise Refused(f"{what} is {len(value.strip())} characters, over {LINE_CHARS}")
    return value.strip()


def _plain(path):
    if os.path.lexists(path) and not resolve.same_forms(path):
        raise Refused(f"{path} is, or sits under, a link or reparse point: the room writes only plain files")


def check(a, root, others=()):
    """(the fields, the file's bytes, its target path, the target's sha256 or ABSENT now) when `a` is a memory the room
    may write, else Refused by name. `others`: the normalised bodies of the other open proposals."""
    extra = sorted(set(a) - set(FIELDS))
    if extra:
        raise Refused(f"unknown fields {extra}; a proposal has {list(FIELDS)}")
    name = a.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name) or name == INDEX[:-3].lower():
        raise Refused(f"{name!r} is not a memory name: lowercase letters, digits and -, at most 64, and not "
                          f"{INDEX[:-3].lower()!r}")
    description = _one_line(a.get("description"), "description")
    type_ = a.get("type")
    if type_ not in TYPES:
        raise Refused(f"type must be one of {list(TYPES)}")
    body = a.get("body")
    if not isinstance(body, str) or not body.strip():
        raise Refused("body is the memory itself and can't be empty")
    if len(body.strip().encode("utf-8")) > BODY_BYTES:
        raise Refused(f"body is {len(body.strip().encode('utf-8'))} bytes, over {BODY_BYTES}: one fact per memory")
    index = _one_line(a.get("index"), "index")
    if index.count(f"({name}.md)") != 1 or not index.startswith("- ["):
        raise Refused(f"index is the MEMORY.md line, `- [Title]({name}.md) — hook`, linking {name}.md once")
    replaces = a.get("replaces")
    if replaces is not None and replaces != name:
        raise Refused(f"replaces names the memory being overwritten, which is this one ({name!r}); retiring or "
                          f"merging another name is not built (oc room:141305 D1)")
    if not os.path.isdir(root):
        raise Refused(f"the memory folder {root} does not exist")
    target = os.path.join(root, f"{name}.md")
    for p in (root, target, os.path.join(root, INDEX)):
        _plain(p)
    if os.path.lexists(target) and not os.path.isfile(target):
        raise Refused(f"{target} is not a regular file")
    base = file_sha256(target) if os.path.lexists(target) else ABSENT
    if base != ABSENT and replaces is None:
        raise Refused(f"{name}.md exists: give replaces: {name!r} to overwrite it, after reading it")
    if base == ABSENT and replaces is not None:
        raise Refused(f"{name}.md doesn't exist, so there is nothing to replace; drop replaces")
    data = render(name, description, type_, body)
    if hashlib.sha256(data).hexdigest() == base:
        raise Refused(f"{name}.md already holds exactly these bytes")
    mine = _norm(body)
    for entry in sorted(os.listdir(root)):
        path = os.path.join(root, entry)
        if (entry.lower().endswith(".md") and entry != INDEX and entry.lower() != f"{name}.md" and os.path.isfile(path)
                and _norm(_body_of(_read(path))) == mine):
            raise Refused(f"{entry} already says exactly this: an exact duplicate")
    if mine in others:
        raise Refused("an open proposal already says exactly this: an exact duplicate")
    fields = {"name": name, "description": description, "type": type_, "body": body.strip(), "index": index,
              **({"replaces": replaces} if replaces else {})}
    return fields, data, target, base


def _atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=f".{os.path.basename(path)}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def indexed(text, name, line):
    """MEMORY.md with every line linking `name`.md dropped and `line` appended, in the file's own line ending."""
    nl = "\r\n" if "\r\n" in text else "\n"
    kept = [ln for ln in text.splitlines() if f"({name}.md)" not in ln]
    return nl.join([*kept, line]) + nl


class Memory:
    def __init__(self, room, root=None):
        self.room, self.root = room, root or folder()
        self._lock = threading.Lock()      # a proposal's checks and its event are one step, and so is a write

    def _events(self):
        return self.room.store.bucket(("event", EVENT))

    def _fold(self):
        """{proposal id: {its event, its state}}, oldest first."""
        out = {}
        for e in self._events():
            m = e["meta"]
            if m.get("op") == "propose":
                out[e["id"]] = {"event": e, "state": "proposed"}
            elif m.get("proposal") in out:
                out[m["proposal"]]["state"] = ({"accept": "accepted", "reject": "rejected"}[m["verdict"]]
                                               if m.get("op") == "rule" else m["status"])
        return out

    def _open_bodies(self, but=None):
        return {_norm(p["event"]["meta"]["fields"]["body"]) for i, p in self._fold().items()
                if p["state"] in OPEN and i != but}

    def _say(self, frm, to, arc, body, meta):
        return db.record(self.room.log, self.room.store, frm=frm, to=list(dict.fromkeys(to)), kind="say", arc=arc,
                         body=body, meta=dict(meta, event=EVENT))

    def propose(self, chair, arc, a):
        with self._lock:
            fields, data, target, base = check(a, self.root, self._open_bodies())
            name = fields["name"]
            if any(p["event"]["meta"]["fields"]["name"] == name and p["state"] in OPEN
                   for p in self._fold().values()):
                raise Refused(f"{name} already has an open proposal; wait for its ruling")
            sha = hashlib.sha256(data).hexdigest()
            how = "new" if base == ABSENT else f"replaces {name}.md at {base[:12]}"
            ev = self._say(chair, roomconfig.current().oc_of(arc), arc,
                           f"memory proposal {name} ({fields['type']}, {how}), from {chair}. Rule it with memory op=rule.\n"
                           f"{fields['index']}\n\n{data.decode('utf-8')}",
                           {"op": "propose", "fields": fields, "sha": sha, "base": base, "proposer": chair})
        return {"id": ev["id"], "name": name, "sha": sha, "base": base, "state": "proposed"}

    def _get(self, pid):
        p = self._fold().get(pid) if isinstance(pid, str) else None
        if p is None:
            raise Refused(f"{pid!r} is not a memory proposal; `memory op=list` shows them")
        return p

    def rule(self, chair, pid, verdict, why):
        if verdict not in ("accept", "reject"):
            raise Refused("verdict is accept or reject")
        if not isinstance(why, str) or not why.strip():
            raise Refused("a ruling carries its reason")
        with self._lock:
            p = self._get(pid)
            if p["state"] != "proposed":
                raise Refused(f"{pid} is {p['state']}, not open for a ruling")
            m, arc = p["event"]["meta"], p["event"].get("arc")
            desk = ()
            if verdict == "accept":
                self._still(m, pid)
                cfg = roomconfig.current()
                desk = tuple(dict.fromkeys(h for role in role_table.with_behavior("writes_memory")
                                           for h in cfg.holders(role, arc)))
                if not desk:
                    raise Refused(f"no DESK on {arc} to write accepted memory {pid}")
            ev = self._say(chair, [m["proposer"], *desk], arc,
                           f"memory {m['fields']['name']} ({pid}) {verdict}ed by {chair}: {why.strip()}"
                           + (". Desk: write it with memory op=write." if verdict == "accept" else ""),
                           {"op": "rule", "proposal": pid, "verdict": verdict, "why": why.strip()})
        return {"id": ev["id"], "proposal": pid, "state": f"{verdict}ed"}

    def _still(self, m, pid):
        """The proposal checks again as it did, to the same bytes over the same base: Refused when anything moved."""
        fields, data, _, base = check(m["fields"], self.root, self._open_bodies(but=pid))
        if hashlib.sha256(data).hexdigest() != m["sha"] or base != m["base"]:
            raise Refused(f"{fields['name']}.md is at {base[:12]} now, not the proposal's {m['base'][:12]}: reject it, "
                          f"and the chair proposes again over what is there")
        return data

    def write(self, chair, pid):
        """The file, then its index line, each read back (Project Canon §0.4: the echo, never the call's return). Two files
        can't be replaced as one, so a file that landed without its line is PARTIAL, by name, and a retry writes only the
        line, while the file still reads as the written sha (REV room:141391, oc room:141436)."""
        with self._lock:
            p = self._get(pid)
            if p["state"] not in ("accepted", PARTIAL):
                raise Refused(f"{pid} is {p['state']}; only an accepted or partial proposal is written")
            m, arc = p["event"]["meta"], p["event"].get("arc")
            name, line = m["fields"]["name"], m["fields"]["index"]
            target, path = os.path.join(self.root, f"{name}.md"), os.path.join(self.root, INDEX)
            status, detail = "failed", ""
            try:
                if p["state"] == "accepted":
                    _atomic(target, self._still(m, pid))
                if file_sha256(target) != m["sha"]:
                    raise Refused(f"{name}.md reads as {file_sha256(target)[:12]}, not the written {m['sha'][:12]}")
                status = PARTIAL
                _plain(path)
                _atomic(path, indexed(_read(path) if os.path.exists(path) else "", name, line).encode("utf-8"))
                if _read(path).splitlines().count(line) != 1:
                    raise Refused(f"{INDEX} doesn't read back with the line exactly once")
                status, detail = "written", ""
            except (Refused, OSError) as e:
                detail = str(e)
            said = {"written": f"written by {chair}: {target} at {m['sha'][:12]}, and its {INDEX} line",
                    PARTIAL: f"PARTIAL: {name}.md is written at {m['sha'][:12]}, but not its {INDEX} line: {detail}. "
                             f"Desk: retry with memory op=write, which writes only the line",
                    "failed": f"FAILED: {detail}"}[status]
            ev = self._say("room", [m["proposer"], chair, *roomconfig.current().oc_of(arc)], arc,
                           f"memory {name} ({pid}) {said}",
                           {"op": "write", "proposal": pid, "status": status, "by": chair, "detail": detail})
        return {"id": ev["id"], "proposal": pid, "state": status, **({"detail": detail} if detail else {})}

    def listed(self):
        return [{"id": i, "name": p["event"]["meta"]["fields"]["name"], "state": p["state"],
                 "proposer": p["event"]["meta"]["proposer"], "sha": p["event"]["meta"]["sha"],
                 "base": p["event"]["meta"]["base"]} for i, p in self._fold().items()]
