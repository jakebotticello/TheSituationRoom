"""P52-2: the Code Map's one writer of boards: versions, relations, edit leases, viewed marks, assets, shares and
captured snapshots, in the room's own log database.

    boards = codeboard_store.Boards(log, stream, quote)
    codeboard_model.dispatch(boards.handlers(), ctx, call, args)

Every request-keyed write is one Log transaction (its event, its rows and its result), published after the commit. A
retried requestId gets the first result back, an edit names the version it was made from, and a refusal raises
CodeboardError and changes nothing. `quote(ctx, sources) -> [ReceiptQuote]` reads new or moved source references
back from their pins (P52-3; sources are model.source_refs entries plus `repinned`). It runs before the transaction,
so no repository read holds the log's lock."""
import base64
import binascii
import hashlib
import json
import re
import time
from datetime import datetime, timezone

from . import codeboard_assets, codeboard_model as model, codeboard_store_schema, db
from .store import utc_now

LEASE_SECONDS = 30
HISTORY, HISTORY_MAX = 50, 200


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _refuse(code, detail, **extra):
    raise model.CodeboardError(code, detail, **extra)


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _blocks(blocks):
    for block in blocks:
        yield block
        yield from _blocks(block.get("children", []))


def _own_fields(document):
    """{block id: that block's own content}: a section's own fields, not its children's."""
    return {b["id"]: _json({k: v for k, v in b.items() if k != "children"}) for b in _blocks(document["blocks"])}


def _traces(document):
    return [b for b in _blocks(document["blocks"]) if b["kind"] == "trace_quote"]


def _claim(block):
    """What a trace quote says happened: the event, who it is from and the words quoted."""
    return block["event"], block["from"], block["quote"]


def _done(args, event):
    return {"requestId": args["requestId"], "event": event["id"], "replayed": False}


def _receipt(args, event, stored, previous, changed, quotes):
    return {**_done(args, event), "boardId": stored["boardId"], "version": stored["version"],
            "previousVersion": previous, "changed": changed, "quotes": quotes, "stored": stored}


def _kept(result):
    """A result as the request table holds it: no document its version row already holds, and no share url, which
    carries the handle only its sha256 may be stored of. A receipt may be nested under "receipt"."""
    if "receipt" in result:
        return dict(result, receipt=_kept(result["receipt"]))
    if "share" in result:
        return dict(result, share={k: v for k, v in result["share"].items() if k != "url"})
    return dict(result, stored=None) if "stored" in result else result


class Boards:
    def __init__(self, log, stream, quote, clock=time.time):
        codeboard_store_schema.apply(log)
        self.log, self.stream, self.quote, self.clock = log, stream, quote, clock

    def handlers(self):
        return {"board.list": self.catalog, "board.get": self.get, "board.create": self.create,
                "board.mutate": self.mutate, "board.history": self.history, "board.restore": self.restore,
                "board.trash": self.trash, "board.untrash": self.untrash, "board.relate": self.relate,
                "lease.acquire": self.acquire, "lease.release": self.release,
                "viewed.get": self.viewed, "viewed.set": self.set_viewed,
                "asset.put": self.put_asset, "asset.get": self.get_asset}

    # ---- the one request-keyed write path ---------------------------------------------------
    def write(self, ctx, call, args, prepare, about=None):
        """-> the result of one write. prepare() runs outside the log's lock and returns work(tx, event), whose rows
        commit with the event and the result or not at all. A request already accepted is answered from its record.
        about = (board id, version) puts on the event the board it concerns and that board's version after the write;
        a version of None is the one the board is at, for a write that leaves the document alone."""
        key = (_json(ctx.actor), args["requestId"])
        try:
            digest = hashlib.sha256(_json([ctx.arc, call, args]).encode("utf-8")).hexdigest()
        except UnicodeEncodeError:
            _refuse("invalid", "text holds an unpaired surrogate")

        def accepted():
            return self.log.transact(lambda tx: self._held(tx, key, digest))
        held = accepted()
        if held is not None:
            return held
        try:
            work = prepare()
        except model.CodeboardError:
            held = accepted()           # the first attempt may have committed while this retry was preparing
            if held is None:
                raise
            return held

        def run(tx):
            raced = self._held(tx, key, digest)
            if raced is not None:
                return raced, None
            meta = {"event": "codeboard_" + call.replace(".", "_"), "actor": ctx.actor, "requestId": args["requestId"]}
            if about:
                board_id, version = about
                meta.update(boardId=board_id,
                            version=self._board(tx, ctx, board_id)["version"] if version is None else version)
            event = tx.event(frm="room", to=["room"], kind="system", arc=ctx.arc,
                             body=f"codeboard {call} by {ctx.actor['id']}", meta=meta)
            result = work(tx, event)
            tx.run("INSERT INTO codeboard_requests(actor, request_id, payload_sha256, result_json) VALUES (?,?,?,?)",
                   (*key, digest, _json(_kept(result))))
            return result, event

        result, event = self.log.transact(run)
        if event:
            db.publish(self.log, self.stream, event)
        return result

    def _held(self, tx, key, digest):
        rows = tx.query("SELECT payload_sha256, result_json FROM codeboard_requests"
                        " WHERE actor = ? AND request_id = ?", key)
        if not rows:
            return None
        if rows[0][0] != digest:
            _refuse("conflict", f"requestId '{key[1]}' already carried another request")
        return self._replay(tx, json.loads(rows[0][1]))

    def _replay(self, tx, kept):
        """A kept result as a retry gets it: marked replayed, its stored document read back."""
        if "receipt" in kept:
            return dict(kept, receipt=self._replay(tx, kept["receipt"]))
        if "replayed" in kept:
            kept["replayed"] = True
        if "stored" in kept:
            kept["stored"] = self._record(tx, kept["boardId"], kept["version"])
        return kept

    # ---- reads inside a transaction ---------------------------------------------------------
    def _board(self, tx, ctx, board_id):
        rows = tx.query("SELECT repo, version, trashed, relations_version FROM codeboard_boards"
                        " WHERE board_id = ? AND arc = ?", (board_id, ctx.arc))
        if not rows:
            _refuse("not_found", f"no board '{board_id}' in {ctx.arc}")
        repo, version, trashed, relations_version = rows[0]
        return {"repo": repo, "version": version, "trashed": bool(trashed), "relationsVersion": relations_version}

    def _at(self, tx, ctx, board_id, expected, trashed=False):
        """The board, only at the version the writer saw and on the side of the Trash the write needs."""
        board = self._board(tx, ctx, board_id)
        if board["version"] != expected:
            _refuse("conflict", f"board '{board_id}' is at version {board['version']}, not {expected}",
                    current_version=board["version"])
        if board["trashed"] != trashed:
            _refuse("conflict", f"board '{board_id}' is {'in' if board['trashed'] else 'not in'} Trash",
                    current_version=board["version"])
        return board

    def _record(self, tx, board_id, version):
        rows = tx.query("SELECT doc_json, actor, created_at, event_rowid FROM codeboard_versions"
                        " WHERE board_id = ? AND version = ?", (board_id, version))
        if not rows:
            _refuse("not_found", f"board '{board_id}' has no version {version}")
        document, actor, at, rowid = rows[0]
        return {"boardId": board_id, "version": version, "previousVersion": version - 1, "actor": json.loads(actor),
                "at": at, "event": f"room:{rowid}", "document": json.loads(document)}

    def _relations(self, tx, board_id):
        version = tx.query("SELECT relations_version FROM codeboard_boards WHERE board_id = ?", (board_id,))[0][0]
        rows = tx.query("SELECT relation, other_id FROM codeboard_relations WHERE board_id = ? ORDER BY other_id",
                        (board_id,))
        children = tx.query("SELECT board_id FROM codeboard_relations WHERE relation = 'parent' AND other_id = ?"
                            " ORDER BY board_id", (board_id,))
        out = {"version": version, "dependsOn": [other for kind, other in rows if kind == "depends"],
               "children": [r[0] for r in children]}
        out.update({"parent": other for kind, other in rows if kind == "parent"})
        return out

    def _leases(self, tx, board_id):
        """{block id: (holder, expiresAt epoch)} for the leases still running."""
        rows = tx.query("SELECT block_id, holder, expires_at FROM codeboard_leases"
                        " WHERE board_id = ? AND expires_at > ? ORDER BY block_id", (board_id, self.clock()))
        return {block: (json.loads(holder), expires) for block, holder, expires in rows}

    def _guard(self, tx, ctx, board_id, blocks=None):
        """Refuse when someone else holds one of `blocks` (any block when None)."""
        for block, (holder, _) in self._leases(tx, board_id).items():
            if holder != ctx.actor and (blocks is None or block in blocks):
                _refuse("leased", f"'{holder['id']}' is editing block '{block}'", holder=holder)

    # ---- boards -----------------------------------------------------------------------------
    def _quotes(self, ctx, old, new):
        """The server's readback of the source references this edit introduces: a new one, or one whose lines or
        resolved pin changed. `repinned` marks one whose author left it alone and only an inherited pin moved."""
        before = [(s["owner"], _json(s["ref"]), _json(s["pin"])) for s in model.source_refs(old)] if old else []
        unchanged, authored = set(before), {(owner, ref) for owner, ref, _ in before}
        added = [dict(s, repinned=(s["owner"], _json(s["ref"])) in authored) for s in model.source_refs(new)
                 if (s["owner"], _json(s["ref"]), _json(s["pin"])) not in unchanged]
        return self.quote(ctx, added) if added else []

    def _check_traces(self, ctx, old, new):
        """Refuse a trace quote this edit introduces that the room's log doesn't bear out: the event is one of this
        arc's, it is from the one the block names, and the quote is in its body. A claim the old version already held
        is left alone, and `explanation` is the author's own reading."""
        held = {_claim(b) for b in _traces(old)} if old else set()
        for block in _traces(new):
            if _claim(block) in held:
                continue
            cited = block["event"]
            written = re.fullmatch(r"room:([1-9][0-9]{0,18})", cited)             # the only ids the log writes
            rowid = int(written[1]) if written else 0
            event = self.log.get(rowid) if 0 < rowid < 2 ** 63 else None          # past it, sqlite takes no such id
            if event is None or event["arc"] != ctx.arc:
                why = f"there is no event {cited} in {ctx.arc}"
            elif event["from"] != block["from"]:
                why = f"{cited} is from '{event['from']}', not '{block['from']}'"
            elif block["quote"] not in event["body"]:
                why = f"the quote is not in the body of {cited}"
            else:
                continue
            _refuse("invalid", f"block '{block['id']}': {why}")

    def _save(self, tx, ctx, event, document, version, changed):
        """Add one immutable version and point the board's row at it. -> its VersionRecord."""
        board_id = document["id"]
        for block in _blocks(document["blocks"]):
            if block["kind"] == "image" and not tx.query(
                    "SELECT 1 FROM codeboard_assets WHERE asset_id = ? AND arc = ?", (block["assetId"], ctx.arc)):
                _refuse("invalid", f"block '{block['id']}': no asset '{block['assetId']}' in {ctx.arc}")
        tx.run("INSERT INTO codeboard_versions(board_id, version, doc_json, changed_json, actor, event_rowid,"
               " created_at) VALUES (?,?,?,?,?,?,?)",
               (board_id, version, _json(document), _json(changed), _json(ctx.actor), event["source"]["rowid"],
                utc_now()))
        row = (version, document["title"], document["target"]["kind"], board_id)
        if version == 1:
            tx.run("INSERT INTO codeboard_boards(version, title, target, board_id, arc, repo) VALUES (?,?,?,?,?,?)",
                   (*row, ctx.arc, document["project"]["repo"]))
        else:
            tx.run("UPDATE codeboard_boards SET version = ?, title = ?, target = ? WHERE board_id = ?", row)
        return self._record(tx, board_id, version)

    def _own_arc(self, ctx, document):
        if document["project"]["arc"] != ctx.arc:
            _refuse("forbidden", f"the board names arc '{document['project']['arc']}'; the caller is in {ctx.arc}")

    def _first(self, tx, ctx, event, document):
        """Version 1 of a board whose id nothing else has. -> its VersionRecord."""
        if tx.query("SELECT 1 FROM codeboard_boards WHERE board_id = ?", (document["id"],)):
            _refuse("conflict", f"a board '{document['id']}' already exists")
        return self._save(tx, ctx, event, document, 1, [document["id"]])

    def create(self, ctx, args):
        document = args["document"]

        def prepare():
            self._own_arc(ctx, document)
            self._check_traces(ctx, None, document)
            quotes = self._quotes(ctx, None, document)

            def work(tx, event):
                stored = self._first(tx, ctx, event, document)
                return _receipt(args, event, stored, 0, [document["id"]], quotes)
            return work
        return self.write(ctx, "board.create", args, prepare, about=(document["id"], 1))

    def create_imported(self, tx, ctx, event, document, asset_rows):
        """Inside P52-12's write: a board from a package. Its assets (as asset.get answers them) are filed whether or
        not their files were published; reading one without a file names it. Version 1 is saved without quoting, since
        the repository here may not hold the package's pins. -> its VersionRecord."""
        self._own_arc(ctx, document)
        for asset in asset_rows:
            self._file_asset(tx, ctx, asset)
        return self._first(tx, ctx, event, dict(document, origin="imported"))     # whatever the package says

    def _edit(self, ctx, call, args, edit, quoted):
        """A new version made from the expected one: edit(tx, old document) -> (new document, changed ids)."""
        board_id, expected = args["boardId"], args["expectedVersion"]

        def prepare():
            def read(tx):
                self._at(tx, ctx, board_id, expected)
                old = self._record(tx, board_id, expected)["document"]
                return (old, *edit(tx, old))
            old, new, changed = self.log.transact(read)
            if quoted:                                      # not a restore: its claims were this board's already
                self._check_traces(ctx, old, new)
            quotes = self._quotes(ctx, old, new) if quoted else []

            def work(tx, event):
                self._at(tx, ctx, board_id, expected)       # versions are immutable: still current means still `old`
                before, after = _own_fields(old), _own_fields(new)
                self._guard(tx, ctx, board_id, {i for i in before if after.get(i) != before[i]})
                stored = self._save(tx, ctx, event, new, expected + 1, changed)
                return _receipt(args, event, stored, expected, changed, quotes)
            return work
        return self.write(ctx, call, args, prepare, about=(board_id, expected + 1))

    def mutate(self, ctx, args):
        return self._edit(ctx, "board.mutate", args, lambda tx, old: model.apply(old, args["ops"]), quoted=True)

    def restore(self, ctx, args):
        """An old version's content as a new current one. Relations are catalog state and stay as they are."""
        def edit(tx, old):
            return self._record(tx, args["boardId"], args["version"])["document"], [args["boardId"]]
        return self._edit(ctx, "board.restore", args, edit, quoted=False)

    def _shelve(self, ctx, call, args, trashed):
        board_id, expected = args["boardId"], args["expectedVersion"]

        def work(tx, event):
            self._at(tx, ctx, board_id, expected, trashed=not trashed)
            if trashed:
                self._guard(tx, ctx, board_id)
            tx.run("UPDATE codeboard_boards SET trashed = ? WHERE board_id = ?", (int(trashed), board_id))
            return _receipt(args, event, self._record(tx, board_id, expected), expected, [], [])
        return self.write(ctx, call, args, lambda: work, about=(board_id, expected))

    def trash(self, ctx, args):
        return self._shelve(ctx, "board.trash", args, True)

    def untrash(self, ctx, args):
        return self._shelve(ctx, "board.untrash", args, False)

    def relate(self, ctx, args):
        """Replace one board's parent and dependencies, from the relations version the writer saw. Plans nest one
        level, dependencies never loop, and both stay inside the board's project. Relations are catalog state and
        survive Trash by design."""
        board_id, parent, depends = args["boardId"], args["parent"], args["dependsOn"]
        expected = args["expectedRelationsVersion"]

        def work(tx, event):
            def named(ident):                       # a board already found in this arc, as a person knows it
                return tx.query("SELECT title FROM codeboard_boards WHERE board_id = ? AND arc = ?",
                                (ident, ctx.arc))[0][0] or ident

            board = self._board(tx, ctx, board_id)
            if board["relationsVersion"] != expected:
                _refuse("conflict", f"relations of '{board_id}' are at version {board['relationsVersion']}",
                        current_version=board["relationsVersion"])
            others = depends + ([parent] if parent else [])
            if board_id in others:
                _refuse("invalid", "a board cannot relate to itself")
            if len(set(depends)) != len(depends):
                _refuse("invalid", "dependsOn names a board twice")
            for other in others:
                if self._board(tx, ctx, other)["repo"] != board["repo"]:
                    _refuse("invalid", f"board '{named(other)}' belongs to another project")
            if parent and "parent" in self._relations(tx, parent):
                _refuse("invalid", f"'{named(parent)}' already has a parent: plans nest one level")
            if parent and self._relations(tx, board_id)["children"]:
                _refuse("invalid", f"'{named(board_id)}' has children: plans nest one level")
            seen, queue = set(), list(depends)
            while queue:
                at = queue.pop()
                if at == board_id:
                    _refuse("invalid", f"'{named(board_id)}' would depend on itself through a cycle")
                if at not in seen:
                    seen.add(at)
                    queue += self._relations(tx, at)["dependsOn"]
            tx.run("DELETE FROM codeboard_relations WHERE board_id = ?", (board_id,))
            for kind, other in [("depends", o) for o in depends] + ([("parent", parent)] if parent else []):
                tx.run("INSERT INTO codeboard_relations(board_id, relation, other_id) VALUES (?,?,?)",
                       (board_id, kind, other))
            tx.run("UPDATE codeboard_boards SET relations_version = ? WHERE board_id = ?", (expected + 1, board_id))
            return {**_done(args, event), "boardId": board_id, "relations": self._relations(tx, board_id)}
        return self.write(ctx, "board.relate", args, lambda: work, about=(board_id, None))

    def get(self, ctx, args):
        """One version of a board. Reading the current one marks it seen by this reader."""
        board_id = args["boardId"]

        def run(tx):
            board = self._board(tx, ctx, board_id)
            version = args.get("version", board["version"])
            record = self._record(tx, board_id, version)
            if version == board["version"]:
                tx.run("INSERT OR REPLACE INTO codeboard_seen(board_id, viewer, version) VALUES (?,?,?)",
                       (board_id, _json(ctx.actor), version))
            leases = [{"boardId": board_id, "blockId": block, "holder": holder, "expiresAt": _iso(expires)}
                      for block, (holder, expires) in self._leases(tx, board_id).items()]
            return {"record": record, "latest": board["version"], "relations": self._relations(tx, board_id),
                    "leases": leases, "trashed": board["trashed"]}
        return self.log.transact(run)

    def catalog(self, ctx, args):
        wanted = args.get("query", "").casefold()

        def run(tx):
            rows = tx.query(
                "SELECT b.board_id, b.title, b.target, b.version, v.created_at, v.actor, b.trashed,"
                " COALESCE(s.version, 0) FROM codeboard_boards b"
                " JOIN codeboard_versions v ON v.board_id = b.board_id AND v.version = b.version"
                " LEFT JOIN codeboard_seen s ON s.board_id = b.board_id AND s.viewer = ?"
                " WHERE b.arc = ? AND b.trashed <= ? ORDER BY v.event_rowid DESC",
                (_json(ctx.actor), ctx.arc, int(args.get("includeTrashed", False))))
            boards = []
            for board_id, title, target, version, at, actor, trashed, seen in rows:
                if wanted not in title.casefold():
                    continue
                actor = json.loads(actor)
                boards.append({"id": board_id, "title": title, "targetKind": target, "version": version,
                               "updatedAt": at, "updatedBy": actor, "unread": actor != ctx.actor and seen < version,
                               "trashed": bool(trashed), "relations": self._relations(tx, board_id)})
            return {"boards": boards}
        return self.log.transact(run)

    def record(self, ctx, board_id, version=None):
        """-> the VersionRecord of one version, the current one when None. For the room's own services: unlike get,
        nothing is marked seen."""
        def run(tx):
            current = self._board(tx, ctx, board_id)["version"]
            return self._record(tx, board_id, current if version is None else version)
        return self.log.transact(run)

    def history(self, ctx, args):
        board_id = args["boardId"]

        def run(tx):
            board = self._board(tx, ctx, board_id)
            rows = tx.query(
                "SELECT version, actor, created_at, event_rowid, changed_json FROM codeboard_versions"
                " WHERE board_id = ? AND version < ? ORDER BY version DESC LIMIT ?",
                (board_id, args.get("before", board["version"] + 1), min(args.get("limit", HISTORY), HISTORY_MAX)))
            return {"versions": [{"version": version, "previousVersion": version - 1, "actor": json.loads(actor),
                                  "at": at, "event": f"room:{rowid}", "changed": json.loads(changed)}
                                 for version, actor, at, rowid, changed in rows]}
        return self.log.transact(run)

    # ---- edit leases ------------------------------------------------------------------------
    def acquire(self, ctx, args):
        """A person's short hold on the block they are typing in; asking again extends it."""
        board_id, block_id = args["boardId"], args["blockId"]
        if ctx.actor["kind"] != "human":
            _refuse("forbidden", "only a person editing a board holds a block")

        def run(tx):
            board = self._board(tx, ctx, board_id)
            if board["trashed"]:
                _refuse("conflict", f"board '{board_id}' is in Trash", current_version=board["version"])
            if block_id not in _own_fields(self._record(tx, board_id, board["version"])["document"]):
                _refuse("not_found", f"board '{board_id}' has no block '{block_id}'")
            self._guard(tx, ctx, board_id, {block_id})
            expires = self.clock() + LEASE_SECONDS
            tx.run("INSERT OR REPLACE INTO codeboard_leases(board_id, block_id, holder, expires_at) VALUES (?,?,?,?)",
                   (board_id, block_id, _json(ctx.actor), expires))
            return {"lease": {"boardId": board_id, "blockId": block_id, "holder": ctx.actor,
                              "expiresAt": _iso(expires)}}
        return self.log.transact(run)

    def release(self, ctx, args):
        board_id, block_id = args["boardId"], args["blockId"]

        def run(tx):
            self._board(tx, ctx, board_id)
            mine = self._leases(tx, board_id).get(block_id, (None,))[0] == ctx.actor
            if mine:
                tx.run("DELETE FROM codeboard_leases WHERE board_id = ? AND block_id = ?", (board_id, block_id))
            return {"released": mine}
        return self.log.transact(run)

    # ---- viewed marks -----------------------------------------------------------------------
    # A mark belongs to the comparison, whose pins fix the bytes that were read, so it holds across board versions.
    def _marks(self, tx, key):
        rows = tx.query("SELECT DISTINCT path, hunk FROM codeboard_viewed WHERE board_id = ? AND viewer = ?"
                        " AND comparison = ? ORDER BY path, hunk", key)
        return [{"path": path, "hunk": hunk} if hunk else {"path": path} for path, hunk in rows]

    def _viewed_key(self, tx, ctx, args):
        """-> (board, viewer, comparison). The version named must exist; a new mark records it."""
        self._board(tx, ctx, args["boardId"])
        self._record(tx, args["boardId"], args["version"])
        return (args["boardId"], _json(ctx.actor), _json(args["comparison"]))

    def viewed(self, ctx, args):
        return self.log.transact(lambda tx: {"marks": self._marks(tx, self._viewed_key(tx, ctx, args))})

    def set_viewed(self, ctx, args):
        def work(tx, event):
            key = self._viewed_key(tx, ctx, args)
            for mark in args["marks"]:
                row = (*key, mark["path"], mark.get("hunk", ""))
                if args["viewed"]:
                    tx.run("INSERT OR IGNORE INTO codeboard_viewed(board_id, viewer, comparison, path, hunk, version)"
                           " VALUES (?,?,?,?,?,?)", (*row, args["version"]))
                else:
                    tx.run("DELETE FROM codeboard_viewed WHERE board_id = ? AND viewer = ? AND comparison = ?"
                           " AND path = ? AND hunk = ?", row)
            return {**_done(args, event), "marks": self._marks(tx, key)}
        return self.write(ctx, "viewed.set", args, lambda: work, about=(args["boardId"], args["version"]))

    # ---- assets -----------------------------------------------------------------------------
    def _file_asset(self, tx, ctx, asset):
        tx.run("INSERT INTO codeboard_assets(asset_id, arc, name, sha256, media_type, size, actor, created_at)"
               " VALUES (?,?,?,?,?,?,?,?)", (asset["id"], ctx.arc, asset["name"], asset["sha256"], asset["mediaType"],
                                             asset["size"], _json(ctx.actor), utc_now()))

    def put_asset(self, ctx, args):
        def prepare():
            try:
                data = base64.b64decode(args["base64"], validate=True)
            except (binascii.Error, ValueError):
                _refuse("invalid", "base64 does not decode")
            asset = dict(codeboard_assets.publish(data, args["mediaType"]), name=args["name"])

            def work(tx, event):
                self._file_asset(tx, ctx, asset)
                return {**_done(args, event), "asset": asset}
            return work
        return self.write(ctx, "asset.put", args, prepare)

    def get_asset(self, ctx, args):
        rows = self.log.transact(lambda tx: tx.query(
            "SELECT asset_id, sha256, size, media_type, name FROM codeboard_assets WHERE asset_id = ? AND arc = ?",
            (args["assetId"], ctx.arc)))
        if not rows:
            _refuse("not_found", f"no asset '{args['assetId']}' in {ctx.arc}")
        asset = dict(zip(("id", "sha256", "size", "mediaType", "name"), rows[0]))
        return {"asset": asset, "base64": base64.b64encode(codeboard_assets.read(asset)).decode("ascii")}

    # ---- shares (P52-12) --------------------------------------------------------------------
    def _shares(self, tx, ctx, column, value):
        rows = tx.query(f"SELECT share_id, board_id, version, created_at, revoked FROM codeboard_shares"
                        f" WHERE arc = ? AND {column} = ? ORDER BY rowid DESC", (ctx.arc, value))
        return [{"id": ident, "boardId": board_id, "version": version, "at": at, "revoked": bool(revoked)}
                for ident, board_id, version, at, revoked in rows]

    def save_share(self, tx, ctx, share, handle_sha, payload):
        """Inside P52-12's write: one frozen publication of a board version, its payload bytes found by the sha256 of
        its handle. The handle and the url that carries it are not kept. -> the Share as stored."""
        self._board(tx, ctx, share["boardId"])
        self._record(tx, share["boardId"], share["version"])
        tx.run("INSERT INTO codeboard_shares(share_id, arc, board_id, version, handle_sha256, payload, actor,"
               " created_at) VALUES (?,?,?,?,?,?,?,?)", (share["id"], ctx.arc, share["boardId"], share["version"],
                                                         handle_sha, payload, _json(ctx.actor), share["at"]))
        return self._shares(tx, ctx, "share_id", share["id"])[0]

    def revoke_share(self, tx, ctx, share_id):
        """Inside P52-12's write. -> the Share, revoked for good."""
        tx.run("UPDATE codeboard_shares SET revoked = 1 WHERE share_id = ? AND arc = ?", (share_id, ctx.arc))
        found = self._shares(tx, ctx, "share_id", share_id)
        if not found:
            _refuse("not_found", f"no share '{share_id}' in {ctx.arc}")
        return found[0]

    def shares(self, ctx, board_id):
        """-> a board's Shares, newest first, revoked ones included."""
        def run(tx):
            self._board(tx, ctx, board_id)
            return self._shares(tx, ctx, "board_id", board_id)
        return self.log.transact(run)

    def share_by_handle(self, handle_sha, with_payload):
        """-> (payload, revoked). The payload is read only when asked for and the share is live; else it is None. The
        handle is the whole authority, so no caller arc narrows it."""
        rows = self.log.transact(lambda tx: tx.query(
            "SELECT CASE WHEN ? AND revoked = 0 THEN payload END, revoked FROM codeboard_shares"
            " WHERE handle_sha256 = ?", (with_payload, handle_sha)))
        if not rows:
            _refuse("not_found", "no such share")
        return rows[0][0], bool(rows[0][1])

    # ---- discussions (P52-10) ---------------------------------------------------------------
    def save_discussion(self, tx, ctx, discussion):
        """Inside P52-10's write: one question about a board version, beside the room event that carried it."""
        self._board(tx, ctx, discussion["boardId"])
        tx.run("INSERT INTO codeboard_discussions(discussion_id, arc, board_id, version, destination, context_json,"
               " text, event_rowid, actor, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (discussion["id"], ctx.arc, discussion["boardId"], discussion["version"], discussion["to"],
                _json(discussion["context"]), discussion["text"], int(discussion["event"].removeprefix("room:")),
                _json(ctx.actor), discussion["at"]))

    def discussions(self, ctx, board_id):
        """-> a board's questions as asked, oldest first, without their replies."""
        def run(tx):
            self._board(tx, ctx, board_id)
            rows = tx.query("SELECT discussion_id, version, destination, context_json, text, event_rowid, created_at"
                            " FROM codeboard_discussions WHERE arc = ? AND board_id = ? ORDER BY event_rowid",
                            (ctx.arc, board_id))
            return [{"id": ident, "boardId": board_id, "version": version, "to": to, "context": json.loads(context),
                     "text": text, "event": f"room:{rowid}", "at": at}
                    for ident, version, to, context, text, rowid, at in rows]
        return self.log.transact(run)

    # ---- captured snapshots (P52-3) ---------------------------------------------------------
    def save_snapshot(self, tx, ctx, snapshot_id, repo, manifest, contents):
        """Inside P52-3's write: one working snapshot's manifest, and the bytes the repository may not keep, filed
        under their sha256."""
        for content in contents:
            tx.run("INSERT OR IGNORE INTO codeboard_blobs(sha256, content) VALUES (?,?)",
                   (hashlib.sha256(content).hexdigest(), content))
        tx.run("INSERT INTO codeboard_snapshots(snapshot_id, arc, repo, manifest_json, actor, created_at)"
               " VALUES (?,?,?,?,?,?)", (snapshot_id, ctx.arc, repo, _json(manifest), _json(ctx.actor), utc_now()))

    def snapshot(self, ctx, snapshot_id):
        """-> {repo, manifest} of a captured snapshot."""
        rows = self.log.transact(lambda tx: tx.query(
            "SELECT repo, manifest_json FROM codeboard_snapshots WHERE snapshot_id = ? AND arc = ?",
            (snapshot_id, ctx.arc)))
        if not rows:
            _refuse("not_found", f"no snapshot '{snapshot_id}' in {ctx.arc}")
        return {"repo": rows[0][0], "manifest": json.loads(rows[0][1])}

    def blob(self, sha256):
        rows = self.log.transact(lambda tx: tx.query("SELECT content FROM codeboard_blobs WHERE sha256 = ?", (sha256,)))
        if not rows:
            _refuse("not_found", f"no stored content {sha256}")
        return rows[0][0]
