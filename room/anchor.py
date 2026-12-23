"""OC-only, room-served canon re-anchor, due by context growth (Coding_Harness_Canon §3.5)."""

import os
import re
import threading
import time
from datetime import datetime, timezone

from . import arcid, canon, config, db, manual, resolve, roomconfig, starter_card, universal_local


TSAR_INDEX = ("Coding_Harness_Canon.md", "foundation")      # the tsar arc's own third source, after the person's universal docs
# A path may hold spaces (a person's folder name), so each path is taken up to the fixed field that follows it: sha256= for the document, via_sha256= for the IMPORT's via.
READ = re.compile(r"^READ\s+\d+\s+(.+?)\s+sha256=([0-9a-f]{64})\s+bytes=\d+$")
# A file the chair's launch instructions already carried whole (canon.import_evidence): coverage as full as a READ.
IMPORT = re.compile(r"^IMPORT\s+(.+?)\s+sha256=([0-9a-f]{64})\s+bytes=\d+\s+via=.+?\s+via_sha256=[0-9a-f]{64}$")
ENTRY = re.compile(r"^(READ\s+\d+|IMPORT)\s")      # a line that claims to be a manifest entry: it parses or the anchor refuses by name
# Due when the OC's context reading has grown this far since its baseline; with no fresh reading, after this many turns
# since the last serve. Every BACKSTOP-th anchor serves the universal docs and every operative project source whole.
GROWTH_TOKENS = 60_000
FALLBACK_TURNS = 10
READING_MAX_AGE_S = 600
BACKSTOP = 3
CARD = config.REPO / "canon" / "project" / "Anchor_Card.md"
CARD_NAME = "Anchor_Card.md"


class AnchorError(ValueError):
    pass


def _is_tsar(arc):
    """tsar's own room: the only one whose third source is Coding_Harness_Canon and that may serve the card. Only while that index is in the
    room's OWN registered foundation: the bundled room on a person's clone is id tsar but holds scaffold stubs (the release scrub removes the
    real canon), and it takes the generic foundation path instead of a "missing READ" for a file it can never have (P49-34). An absent or
    unset foundation is False, never an error."""
    if arc != config.ROOM_ARC or config.PROJECT != "tsar":
        return False
    try:
        foundation = (arcid.project(arc) or {}).get("canon_foundation")
    except (OSError, ValueError, KeyError):
        return False
    return bool(foundation) and os.path.isfile(os.path.join(foundation, TSAR_INDEX[0]))


def _manual(chair):
    """P57-3: the chair's manual list, whole and read now from the installed entries (not its boot copy), or None for a chair with no
    roles. A list that will not load says so in its text; it never stops the canon anchor."""
    cfg = roomconfig.current()
    seat = cfg.chairs.get(chair)
    if seat is None or not seat.roles:
        return None
    return manual.boot_text(list(seat.roles), config.PROJECT, seat.vendor, cfg.permissions_of(chair))


def _gap(arc):
    """What a project's anchor lacks: no foundation canon is configured, so only the universal docs are served."""
    if _is_tsar(arc):
        return None
    name, sources = canon.project_for_arc(arc)
    return None if sources["foundation"] else f"no foundation canon is configured for {name}; only the universal docs are served"


class Anchor:
    def __init__(self, store, log, arc, occupancy, activity, holders, ready=lambda: True):
        self.store, self.log, self.arc = store, log, arc
        self.occupancy, self.activity, self.holders, self.ready = occupancy, activity, holders, ready
        self._lock = threading.Lock()
        self._due, self._served = set(), set()
        # (chair, generation) -> n served, hashes last applied, the token baseline (None until a fresh reading),
        # the turn of the last serve or first sight, the turn the sources were last hashed at, the session those
        # turns were counted in (a resume keeps the generation and restarts the count), and the clock time of the last
        # serve (a reading taken before it cannot include the anchor, so it is no baseline), and the turn of the last serve
        # (no baseline is taken inside it)
        self._gen = {}
        for ev in store.all_events():
            meta = ev.get("meta") or {}
            key = self._key_from(meta)
            if key is None or ev.get("arc") != (roomconfig.current().arc_of(key[0]) or arc):
                continue
            bucket = {"anchor_due": self._due, "anchor_served": self._served}.get(meta.get("event"))
            if bucket is None:
                continue
            bucket.add(key)
            if bucket is self._served:
                state = self._state(*key[:2])
                if key[3] >= state["n"]:
                    state.update(n=key[3], turn0=meta.get("turn"), checked=meta.get("turn"), session=key[2],
                                 served_turn=meta.get("turn") if type(meta.get("turn")) is int else None,
                                 applied={d["name"]: d["sha256"] for d in meta.get("docs") or () if d.get("name")},
                                 served_at=meta.get("served_at") if type(meta.get("served_at")) in (int, float) else None)

    @staticmethod
    def _key_from(meta):
        if (isinstance(meta.get("chair"), str) and type(meta.get("generation")) is int
                and isinstance(meta.get("session"), str) and type(meta.get("bucket")) is int):
            return meta["chair"], meta["generation"], meta["session"], meta["bucket"]
        return None

    def _state(self, chair, generation):
        return self._gen.setdefault((chair, generation), dict(n=0, applied={}, baseline=None, turn0=None, checked=None,
                                                                          session=None, served_at=None, served_turn=None))

    def _record(self, event, key, to, body, kind="system", **extra):
        chair, generation, session, bucket = key
        arc = roomconfig.current().arc_of(chair) or self.arc
        db.record(self.log, self.store, frm="room", to=to, kind=kind, arc=arc, body=body,
                  meta=dict(event=event, chair=chair, generation=generation, session=session,
                            bucket=bucket, **extra))

    def _pin(self, chair):
        """The ONE verified universal snapshot for one anchor operation (None in legacy mode): resolved once, then every doc
        and the freshness line of that operation use its immutable folder and metadata. The next operation sees the next."""
        arc = roomconfig.current().arc_of(chair) or self.arc
        try:
            _, sources = canon.project_for_arc(arc)
            return canon.universal_info(sources)
        except canon.CanonError as e:
            raise AnchorError(f"{chair} on {arc}: {e}") from e

    def _baseline(self, chair, generation, info=False):
        path = config.CANON_MANIFESTS / f"{chair}_g{generation}.md"
        try:
            manifest = canon.read_doc(path)["text"]
        except (canon.CanonError, OSError) as e:
            raise AnchorError(f"manifest {path}: {e}") from e
        reads = {}
        ordered = []
        imported = set()
        for number, line in enumerate(manifest.splitlines(), 1):
            match = READ.fullmatch(line) or IMPORT.fullmatch(line)
            if not match and ENTRY.match(line):
                raise AnchorError(f"manifest {path}: line {number} is a malformed {line.split()[0]} entry")
            if match:
                if match[1] in reads:
                    raise AnchorError(f"manifest {path}: duplicate READ {match[1]}")
                reads[match[1]] = match[2]
                ordered.append((match[1], match[2]))
                if line.startswith("IMPORT"):
                    imported.add(match[1])
        arc = roomconfig.current().arc_of(chair) or self.arc
        try:
            _, sources = canon.project_for_arc(arc)
        except canon.CanonError as e:
            raise AnchorError(f"{chair} on {arc}: {e}") from e
        pinned = self._pin(chair) if info is False else info          # `info`: the caller's one pinned snapshot (serve)
        out, booted = [], []
        wanted = tuple((name, "universal") for name in canon.universal_docs()) + ((TSAR_INDEX,) if _is_tsar(arc) else ())
        for name, source in wanted:
            if source == "universal":
                current, entry, boot_sha = self._universal(path, ordered, name, sources, pinned)
            else:
                current = entry = canon.shown(os.path.abspath(os.path.join(sources[source], name)))
                boot_sha = reads.get(entry)
                if boot_sha is None:
                    raise AnchorError(f"manifest {path}: missing READ {entry}")
            booted.append(entry)
            out.append((name, current, boot_sha, "import" if entry in imported else "full"))
        rules = booted[0]
        if imported - {rules}:
            raise AnchorError(f"manifest {path}: IMPORT is only valid for {rules}")
        try:
            projected = _is_tsar(arc) and canon.project_set(sources["foundation"])
        except canon.CanonError as e:
            raise AnchorError(f"{chair} on {arc}: {e}") from e
        if projected:
            foundation = sources["foundation"]
            snapshot = canon.shown(os.path.abspath(config.CANON_MANIFESTS / f"{chair}_g{generation}_rules.md"))
            coverage = canon.snapshot_sources(snapshot, reads[snapshot], foundation) if snapshot in reads else {}
            for name in canon.PROJECT_CORE:
                expected = canon.shown(os.path.abspath(os.path.join(foundation, name)))
                boot_sha = reads.get(expected)
                mode = "full" if boot_sha else "summary" if name in coverage else "unapplied"
                out.append((name, expected, boot_sha or coverage.get(name), mode))
        if not _is_tsar(arc) and sources["foundation"]:
            # The chair's own identity, sop and tools READs sit between the IMPORT and the Governor (R27, P57-2): exactly this chair and
            # generation under this room's manifests, never another file or generation. Order compare and block slice share this list.
            own = {canon.shown(os.path.abspath(config.CANON_MANIFESTS / f"{chair}_g{generation}_{kind}.md"))
                   for kind in ("identity", "sop", "tools")}
            booting = [(doc, sha) for doc, sha in ordered if canon.shown(os.path.abspath(doc)) not in own]
            if [doc for doc, _ in booting[:len(out)]] != booted:
                raise AnchorError(f"manifest {path}: {arc} universal READs are not first in boot order")
            foundation = sources["foundation"]
            root = resolve.real(foundation)
            block = []
            for doc, boot_sha in booting[len(wanted):]:
                if not resolve.inside(resolve.real(doc), root):
                    break                       # the context snapshot follows the foundation READ block
                block.append((canon.shown(os.path.relpath(doc, foundation)), doc, boot_sha, "full"))
            if not block:
                raise AnchorError(f"manifest {path}: {arc} has no foundation READ under {foundation}")
            out.extend(block)
        return out

    @staticmethod
    def _universal(path, ordered, name, sources, pinned):
        """(current path, manifest path, boot sha) of universal doc `name`: the generation's ONE manifest entry for it,
        matched by logical name, whose folder is the configured source or this room's own <copy>/<snapshot id> (so a lookalike
        or foreign folder is refused); the boot sha is the manifest's, immutable. The current path is the verified local copy in
        snapshot mode, never the source (REV 471230)."""
        mine = [(doc, sha) for doc, sha in ordered if os.path.basename(doc).casefold() == name.casefold()]
        if not mine:
            raise AnchorError(f"manifest {path}: missing READ {canon.shown(os.path.abspath(os.path.join(sources['universal'], name)))}")
        if len(mine) > 1:
            raise AnchorError(f"manifest {path}: more than one entry for {name}: {', '.join(doc for doc, _ in mine)}")
        entry, boot_sha = mine[0]
        if not canon.universal_parent_ok(os.path.dirname(entry), sources):
            raise AnchorError(f"manifest {path}: {entry} is not under the universal source or this room's snapshot copy")
        return canon.shown(os.path.abspath(os.path.join(canon.universal_root(sources, pinned), name))), entry, boot_sha

    def _docs(self, chair, generation, info=False):
        docs = []
        state = self._state(chair, generation)
        for name, path, boot_sha, coverage in self._baseline(chair, generation, info):
            try:
                if name in canon.PROJECT_CORE and resolve.same_forms(path) is None:
                    raise canon.CanonError(f"{path}: a link or reparse point sits on its path")
                current = canon.read_doc(path)
            except (canon.CanonError, OSError) as e:
                raise AnchorError(f"READ {path}: {e}") from e
            docs.append(dict(name=name, path=path, text=current["text"], sha256=current["sha256"],
                             size=current["size"], boot_sha256=boot_sha,
                             changed_since_boot=current["sha256"] != boot_sha, boot_coverage=coverage,
                             needs_full=current["sha256"] != state["applied"].get(name, boot_sha)))
        return docs

    @staticmethod
    def _card_path(arc):
        if _is_tsar(arc):
            return CARD
        if not isinstance(arc, str) or not arcid.ARC_RE.fullmatch(arc):
            return None
        try:
            _, sources = canon.project_for_arc(arc)
        except canon.CanonError:
            return None
        foundation = sources["foundation"]
        if not foundation:
            return None
        folder = os.path.join(os.path.dirname(foundation), "anchors", arc)
        if not os.path.isdir(folder) or resolve.same_forms(folder) is None:
            return None
        return os.path.join(folder, CARD_NAME)

    def _card(self, path):
        """The anchor card as {text, sha256, size, sources: {name: sha}, pending}, or None when it is missing or unreadable:
        no card means every source is served whole, as before."""
        try:
            return canon.card_doc(path)
        except (canon.CanonError, OSError):
            return None

    def _reading(self, chair, session, now, after=None):
        """The chair's context tokens used from its roster row, or None when the row, the number or its read_at is not
        fresh enough (READING_MAX_AGE_S) to trust, or was read at or before `after` (the last serve)."""
        with self.store.lock:
            row = next((r for r in self.store.roster if r.get("chair") == chair and r.get("session_id") == session), None)
        ctx = (row or {}).get("context") or {}
        used = ctx.get("used")
        try:
            at = datetime.fromisoformat(str(ctx.get("read_at")).replace("Z", "+00:00"))
        except ValueError:
            return None
        if type(used) is not int or at.tzinfo is None or (now - at.timestamp()) > READING_MAX_AGE_S:
            return None
        if after is not None and at.timestamp() <= after:
            return None
        return used

    def _reasons(self, chair, generation, session, turn, now):
        """Why the next anchor is due now: growth, fallback, hash change. The sources are hashed once per turn."""
        state, reasons = self._state(chair, generation), []
        reading = self._reading(chair, session, now, state["served_at"])
        if state["session"] != session:                  # a new session's turns restart, so the old session's marks mean nothing
            state.update(session=session, turn0=turn, checked=None, served_turn=None)
        if state["turn0"] is None:
            state["turn0"] = turn
        if reading is None or (state["baseline"] is not None and reading < state["baseline"]):
            state["baseline"] = reading                  # stale, missing or falling: no baseline until a fresh one reads
        elif state["baseline"] is None:
            # The first observation after a serve, but not in the serve's own turn: a reading stamped there can still
            # predate the anchor result in context, and a baseline without it re-arms the anchor by its own payload.
            if state["served_turn"] is None or turn > state["served_turn"]:
                state["baseline"] = reading
        elif reading - state["baseline"] >= GROWTH_TOKENS:
            reasons.append(f"growth {reading - state['baseline']} tokens")
        if reading is None and turn - state["turn0"] >= FALLBACK_TURNS:
            reasons.append(f"fallback, {turn - state['turn0']} turns and no fresh context reading")
        if state["checked"] != turn:
            moved = [name for name, path, boot_sha, _ in self._baseline(chair, generation)
                     if canon.read_doc(path)["sha256"] != state["applied"].get(name, boot_sha)]
            state["checked"] = turn                      # only once hashed: a failed read tries again next pass
            if moved:
                reasons.append(f"hash change in {', '.join(moved)}")
        return reasons

    def pass_(self):
        if not self.ready():
            return
        now = datetime.now(timezone.utc).timestamp()
        with self._lock:
            failed = []
            for chair in self.holders():
                ref = self.occupancy.ref(chair)
                if ref is None or ref.booting or ref.pending_ignition or not ref.session_id:
                    continue
                turn = self.activity.turn(chair, ref.session_id, ref.generation)
                if type(turn) is not int or turn < 1:
                    continue
                ordinal = self._state(chair, ref.generation)["n"] + 1
                key = chair, ref.generation, ref.session_id, ordinal
                if key in self._due or key in self._served:
                    continue
                try:                    # one chair's bad manifest or a source mid-edit must not stop the holders after it
                    reasons = self._reasons(chair, ref.generation, ref.session_id, turn, now)
                    names = [name for name, _, _, _ in self._baseline(chair, ref.generation)] if reasons else ()
                except (AnchorError, canon.CanonError, OSError) as e:
                    failed.append(f"{chair}: {e}")
                    continue
                if not reasons:
                    continue
                arc = roomconfig.current().arc_of(chair) or self.arc
                instruction = ("read every doc it serves, the card or the whole body, and name which" if _is_tsar(arc)
                               else f"read all {len(names)} docs, the card or each whole body, and name which "
                                    f"({', '.join(names)})")
                gap = _gap(arc)
                if gap:
                    instruction += f". MISSING: {gap}"
                backstop = (f" Anchor {ordinal} is every {BACKSTOP}rd of this generation: all sources are served whole."
                            if ordinal % BACKSTOP == 0 else "")
                # kind "say", not "system": the inbox, the nudge and the waker serve only non-system mail.
                self._record("anchor_due", key, [chair],
                             f"OC canon anchor due (turn {turn}): {'; '.join(reasons)}. Call mcp__room__anchor now; "
                             f"{instruction} and report each in your own reply to the owner. This never blocks work.{backstop}",
                             turn=turn, kind="say", reasons=reasons)
                self._due.add(key)
            self.store.set_error("anchor_chairs", "; ".join(failed) or None)   # not "anchor": the poller clears that on return

    def _plan(self, docs, ordinal, card, path):
        """Mark each source `card` (the card carries it) or `full`; -> the card or None. A source whose hash is not the
        card's, every BACKSTOP-th anchor, or a pending card are served whole."""
        if not ordinal % BACKSTOP:
            card = None
        for doc in docs:
            doc["mode"] = "card" if card and not card["pending"] and not doc["needs_full"] \
                and card["sources"].get(doc["name"]) == doc["sha256"] \
                else "full"
        return (card, path) if card and any(doc["mode"] == "card" for doc in docs) else (None, None)

    def serve(self, chair, generation, session):
        with self._lock:
            ref = self.occupancy.ref(chair)
            if (ref is None or ref.generation != generation or ref.session_id != session
                    or ref.booting or ref.pending_ignition):
                raise AnchorError(f"{chair} generation {generation}: no current booted occupant")
            turn = self.activity.turn(chair, session, generation)
            if type(turn) is not int or turn < 1:
                raise AnchorError(f"{chair} generation {generation}: current turn is unknown")
            state = self._state(chair, generation)
            ordinal = state["n"] + 1
            pinned = self._pin(chair)
            docs = self._docs(chair, generation, pinned)
            if self.occupancy.ref(chair) is not ref:
                raise AnchorError(f"{chair} generation {generation}: occupant changed during anchor read")
            arc = roomconfig.current().arc_of(chair) or self.arc
            path = self._card_path(arc)
            found = self._card(path) if path else None
            card_state = starter_card.classify(found, {doc["name"]: doc["sha256"] for doc in docs})
            card, card_path = self._plan(docs, ordinal, found, path)
            for doc in docs:
                if doc["mode"] == "card":
                    del doc["text"]
            if card:
                docs.insert(0, dict(name=CARD_NAME, path=str(card_path), text=card["text"], sha256=card["sha256"],
                                    size=card["size"], boot_sha256=None, changed_since_boot=False, mode="card"))
            key = chair, generation, session, ordinal
            total_bytes = sum(doc["size"] for doc in docs if "text" in doc)
            served_at = time.time()
            self._record("anchor_served", key, ["room"],
                         f"OC anchor {ordinal} served: {chair} generation {generation} session {session}",
                         turn=turn, doc_count=len(docs), total_bytes=total_bytes, served_at=served_at,
                         docs=[{k: doc[k] for k in ("name", "path", "sha256", "changed_since_boot", "mode")}
                               for doc in docs])
            self._served.add(key)
            state.update(n=ordinal, baseline=None, turn0=turn, checked=turn, session=session, served_at=served_at,
                         served_turn=turn,
                         applied={doc["name"]: doc["sha256"] for doc in docs if doc["name"] != CARD_NAME})
            out = {"chair": chair, "generation": generation, "session": session, "turn": turn,
                   "bucket": ordinal, "doc_count": len(docs), "total_bytes": total_bytes, "docs": docs,
                   "card": {"state": card_state, "review": found["review"] if found else None, "served": card is not None}}
            if pinned:                      # contract section 5: the anchor says which snapshot it served and that freshness is unknown
                out["universal"] = {"id": pinned["id"], "applied_utc": pinned["table"]["applied_utc"],
                                    "freshness": universal_local.freshness(pinned)}
            listed = _manual(chair)
            if listed:                      # beside the canon docs, outside the card, the hashes and the due baseline
                out["manual"] = {"name": "manual tools list", "text": listed}
            gap = _gap(arc)
            return {**out, "missing": gap} if gap else out
