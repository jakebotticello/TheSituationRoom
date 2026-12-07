"""P52-12: portable review packages. A package is one board version with what it refers to, as a zip that is read in
memory and never extracted:

    manifest.json     format, version, origin, boardVersion, document, excerpts, assets, missing
    assets/<sha256>   the bytes of each image

    transfer = codeboard_transfer.Transfer(boards, source)
    transfer.handlers()                      # transfer.export, transfer.import
    transfer.collect(ctx, document)          # -> (excerpts, [(AssetMeta, bytes)], missing): also what a share freezes

Excerpts are the referenced lines only. What cannot be read is named in `missing`. An import is always a new board of
the importer's project with its pins as written; its source quotes come from this repository, never from the package."""
import base64
import binascii
import copy
import hashlib
import io
import json
import re
import secrets
import zipfile
import zlib

from . import codeboard_assets, codeboard_model as model

FORMAT, PACKAGE_VERSION = "tsar-codeboard", 1
MAX_PACKAGE = 20 * 1024 * 1024
MAX_UNPACKED = 64 * 1024 * 1024
MANIFEST = "manifest.json"
METHODS = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)    # what export writes; zipfile inflates the rest without a bound
CHUNK = 64 * 1024
MAX_ORIGIN = 200
KEYS =("format", "version", "origin", "boardVersion", "document", "excerpts", "assets", "missing")
EXCERPT_KEYS = ("pin", "path", "startLine", "endLine", "lines")


def _refuse(detail):
    raise model.CodeboardError("invalid", detail)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _blocks(blocks):
    for block in blocks:
        yield block
        yield from _blocks(block.get("children", []))


def _key(pin, ref):
    return _json(pin), ref["path"], ref["startLine"], ref["endLine"]


def _source(found):
    ref = found["ref"]
    return f"source {ref['path']}:{ref['startLine']}-{ref['endLine']} in '{found['owner']}'"


def _exact(value, keys, what):
    if not isinstance(value, dict):
        _refuse(f"{what} is not an object")
    unknown, lacking = sorted(set(value) - set(keys)), sorted(set(keys) - set(value))
    if unknown or lacking:
        _refuse(f"{what}: unknown keys {unknown}, missing keys {lacking}")


def _manifest(raw):
    try:
        manifest = json.loads(raw.decode("utf-8"))
        _json(manifest).encode("utf-8")                 # an escape such as \ud800 loads as a lone surrogate
    except UnicodeEncodeError:
        _refuse(f"{MANIFEST} holds an unpaired surrogate")
    except (ValueError, RecursionError):
        _refuse(f"{MANIFEST} is not JSON text")
    _exact(manifest, KEYS, MANIFEST)
    if manifest["format"] != FORMAT or manifest["version"] != PACKAGE_VERSION:
        _refuse(f"this room reads {FORMAT} version {PACKAGE_VERSION}, not "
                f"{str(manifest['format'])[:40]} version {str(manifest['version'])[:10]}")
    _exact(manifest["origin"], ("arc", "repo"), "origin")
    if not all(isinstance(s, str) and len(s) <= MAX_ORIGIN for s in manifest["origin"].values()):
        _refuse(f"origin.arc and origin.repo are text of at most {MAX_ORIGIN} characters")
    for name in ("excerpts", "assets", "missing"):
        if not isinstance(manifest[name], list):
            _refuse(f"{name} is not a list")
    model.read_board(manifest["document"])
    for asset in manifest["assets"]:
        problems = model.check("AssetMeta", asset, "asset")
        if problems:
            _refuse(problems[0])
    for excerpt in manifest["excerpts"]:
        _exact(excerpt, EXCERPT_KEYS, "excerpt")
        ref = {"path": excerpt["path"], "side": "head", "startLine": excerpt["startLine"], "endLine": excerpt["endLine"]}
        problems = model.check("SourceRef", dict(ref, pin=excerpt["pin"]), "excerpt")
        if problems or not isinstance(excerpt["lines"], list) or not all(isinstance(s, str) for s in excerpt["lines"]):
            _refuse(problems[0] if problems else "excerpt.lines is not a list of text")
    if not all(isinstance(s, str) for s in manifest["missing"]):
        _refuse("missing is not a list of text")
    return manifest


def _entry(packed, name):
    """One entry's bytes, inflated a chunk at a time so that no read runs far past its stated size."""
    method = packed.getinfo(name).compress_type
    if method not in METHODS:
        _refuse(f"{name}: compression method {method} is not read")
    with packed.open(name) as entry:
        return b"".join(iter(lambda: entry.read(CHUNK), b""))


def unpack(data):
    """-> (manifest, {sha256: bytes}). Anything but the entries the manifest names, within the caps and matching their
    sha256, is refused by name."""
    if len(data) > MAX_PACKAGE:
        _refuse(f"the package is over {MAX_PACKAGE // (1024 * 1024)} MB")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as packed:
            entries = packed.infolist()
            names = [entry.filename for entry in entries]
            if len(set(names)) != len(names):
                _refuse("the package names an entry twice")
            if sum(entry.file_size for entry in entries) > MAX_UNPACKED:          # _entry stops at the stated size
                _refuse(f"the package unpacks to over {MAX_UNPACKED // (1024 * 1024)} MB")
            if MANIFEST not in names:
                _refuse(f"the package has no {MANIFEST}")
            manifest = _manifest(_entry(packed, MANIFEST))
            wanted = {f"assets/{asset['sha256']}": asset["sha256"] for asset in manifest["assets"]}
            extra, lacking = sorted(set(names) - set(wanted) - {MANIFEST}), sorted(set(wanted) - set(names))
            if extra or lacking:
                _refuse(f"the package's entries are not its manifest's: extra {extra[:3]}, lacking {lacking[:3]}")
            blobs = {}
            for name, sha256 in wanted.items():
                blobs[sha256] = _entry(packed, name)
                if hashlib.sha256(blobs[sha256]).hexdigest() != sha256:
                    _refuse(f"{name} does not match its sha256")
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, RuntimeError, UnicodeDecodeError) as e:
        _refuse(f"not a readable package: {type(e).__name__}")
    return manifest, blobs


class Transfer:
    def __init__(self, boards, source):
        self.boards, self.source = boards, source

    def handlers(self):
        return {"transfer.export": self.export, "transfer.import": self.import_package}

    def _read(self, ctx, found):
        """-> (the lines a reference names in this repository, None), or (None, why not)."""
        if found["pin"] is None:
            return None, "it names no revision"
        try:
            return self.source.span(self.source.view(ctx, found["pin"]), found["ref"])
        except model.CodeboardError as err:
            return None, err.detail

    def collect(self, ctx, document):
        excerpts, assets, missing = {}, {}, []
        for found in model.source_refs(document):
            lines, why = self._read(ctx, found)
            if lines is None:
                missing.append(f"{_source(found)}: {why}")
                continue
            ref = found["ref"]
            excerpts[_key(found["pin"], ref)] = {"pin": found["pin"], "path": ref["path"], "startLine": ref["startLine"],
                                                 "endLine": ref["endLine"], "lines": lines}
        for block in _blocks(document["blocks"]):
            if block["kind"] != "image" or block["assetId"] in assets:
                continue
            try:
                held = self.boards.get_asset(ctx, {"assetId": block["assetId"]})
            except model.CodeboardError as err:
                missing.append(f"image in '{block['id']}': {err.detail}")
                continue
            assets[block["assetId"]] = (held["asset"], base64.b64decode(held["base64"]))
        return list(excerpts.values()), list(assets.values()), missing

    def export(self, ctx, args):
        record = self.boards.get(ctx, args)["record"]
        document = record["document"]
        excerpts, assets, missing = self.collect(ctx, document)
        manifest = _json({"format": FORMAT, "version": PACKAGE_VERSION,
                          "origin": {"arc": ctx.arc, "repo": document["project"]["repo"]},
                          "boardVersion": record["version"], "document": document, "excerpts": excerpts,
                          "assets": [meta for meta, _ in assets], "missing": missing}).encode("utf-8")
        blobs = {meta["sha256"]: data for meta, data in assets}
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as packed:
            packed.writestr(MANIFEST, manifest)
            for sha256, data in blobs.items():
                packed.writestr(f"assets/{sha256}", data)
        data = out.getvalue()
        if len(data) > MAX_PACKAGE or len(manifest) + sum(map(len, blobs.values())) > MAX_UNPACKED:
            _refuse("this board is too large for a package")                     # never one this room would not read
        stem = re.sub(r"[^A-Za-z0-9]+", "-", document["title"]).strip("-")[:60] or "board"
        return {"package": {"name": f"{stem}-v{record['version']}.codeboard.zip", "mediaType": "application/zip",
                            "base64": base64.b64encode(data).decode("ascii")}, "missing": missing}

    def _images(self, document, manifest, blobs, missing):
        """Publish the package's images under new ids and point the blocks at them -> the asset rows to file. An image
        the package lacks gets a row with no file, so reading it names it."""
        held = {asset["id"]: asset for asset in manifest["assets"]}
        rows = {}
        for block in _blocks(document["blocks"]):
            if block["kind"] != "image":
                continue
            old = block["assetId"]
            if old not in rows:
                if old in held:
                    asset = held[old]
                    rows[old] = dict(codeboard_assets.publish(blobs[asset["sha256"]], asset["mediaType"]),
                                     name=asset["name"])
                else:
                    rows[old] = {"id": secrets.token_hex(16), "sha256": "0" * 64, "size": 0, "mediaType": "image/png",
                                 "name": f"not in the package: {old}"}
                    missing.append(f"image in '{block['id']}': not in the package")
            block["assetId"] = rows[old]["id"]
        return list(rows.values())

    def _compare(self, ctx, document, excerpts, missing):
        """-> the ReceiptQuotes this repository can give for the board's references. A quote a reference carries is the
        package's claim: it is taken off the document."""
        packed = {_key(excerpt["pin"], excerpt): excerpt["lines"] for excerpt in excerpts}
        quotes = []
        for found in model.source_refs(document):
            found["ref"].pop("quote", None)
            lines, why = self._read(ctx, found)
            if lines is None:
                missing.append(f"{_source(found)}: {why}")
                continue
            if packed.get(_key(found["pin"], found["ref"]), lines) != lines:
                missing.append(f"{_source(found)}: reads differently here than in the package")
            quotes.append({"owner": found["owner"], "ref": found["ref"], "pin": found["pin"],
                           "first": lines[0], "last": lines[-1]})
        return quotes

    def import_package(self, ctx, args):
        board_id = secrets.token_hex(16)

        def prepare():
            try:
                data = base64.b64decode(args["base64"], validate=True)
            except (binascii.Error, ValueError):
                _refuse("base64 does not decode")
            manifest, blobs = unpack(data)
            repo, _ = self.source.project(ctx)
            document = dict(copy.deepcopy(manifest["document"]), id=board_id, project={"arc": ctx.arc, "repo": repo})
            missing = [f"when exported: {line}" for line in manifest["missing"]]
            rows = self._images(document, manifest, blobs, missing)
            for side, rev in document["pins"].items():
                try:
                    self.source.view(ctx, rev)
                except model.CodeboardError as err:
                    missing.append(f"{side} revision: {err.detail}")
            quotes = self._compare(ctx, document, manifest["excerpts"], missing)
            origin = manifest["origin"]["arc"]                    # a package's trace quote is its claim, never checked
            why = (f"it belongs to {origin}" if origin != ctx.arc
                   else "an imported quote is not checked against this room's log")
            missing += [f"trace event {block['event']} in '{block['id']}': {why}"
                        for block in _blocks(document["blocks"]) if block["kind"] == "trace_quote"]

            def work(tx, event):
                stored = self.boards.create_imported(tx, ctx, event, document, rows)
                receipt = {"requestId": args["requestId"], "boardId": board_id, "version": 1, "previousVersion": 0,
                           "event": event["id"], "replayed": False, "changed": [board_id], "quotes": quotes,
                           "stored": stored}
                return {"receipt": receipt, "missing": missing}
            return work
        return self.boards.write(ctx, "transfer.import", args, prepare, about=(board_id, 1))
