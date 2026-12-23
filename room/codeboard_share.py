"""P52-12: frozen publications. share.publish packs one board version, its excerpts and its images into one payload
that never changes; a random handle opens exactly that, read-only, with no room or device token. Only a person
publishes or revokes. Advancing a share is publishing again.

    shares = codeboard_share.Shares(boards, transfer, web)     # web: the room's web directory
    shares.handlers()                                          # share.publish, share.list, share.revoke
    shares.serve(path) -> (status, content type, bytes, headers)    # GET and HEAD of /share/..., the query removed

    /share/<handle>            the viewer page
    /share/<handle>/payload    the frozen board
    /share/_assets/<name>      any built script or style of the web build, whose chunks the viewer imports, and
                               room.css"""
import base64
import hashlib
import json
import re
import secrets

from . import codeboard_model as model
from .store import utc_now

PREFIX = "/share/"
MAX_PAYLOAD = 40 * 1024 * 1024
_PAGE = re.compile(r"/share/([A-Za-z0-9_-]{43})(/payload)?")
_ASSET = re.compile(r"/share/_assets/([A-Za-z0-9][A-Za-z0-9._-]*\.(js|css))")
TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}
# Inline script is for the drawing frames (codeboard/src/blocks/interactive/stage.ts): their srcdoc inherits this.
# Nothing is loaded from or sent to another origin, though no policy here stops a navigation; no site may frame the page.
POLICY = ("default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src data:; "
          "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}
SHELL = (b'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
         b'<meta name="viewport" content="width=device-width, initial-scale=1"><title>Shared board</title>'
         b'<link rel="stylesheet" href="/share/_assets/room.css">'
         b'<link rel="stylesheet" href="/share/_assets/codeboard.css">'
         b'</head><body><div id="share"></div><script type="module" src="/share/_assets/share.js"></script></body></html>\n')


def _person(ctx, what):
    if ctx.actor["kind"] != "human":
        raise model.CodeboardError("forbidden", f"only a person {what} a share")


def _fits(size):
    if size > MAX_PAYLOAD:
        raise model.CodeboardError("invalid", "this board is too large to share")


def _json(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _answer(status, kind, body, **more):
    return status, kind, body, {**HEADERS, **more}


def _absent():
    return _answer(404, "text/plain; charset=utf-8", b"not found\n")


class Shares:
    def __init__(self, boards, transfer, web):
        self.boards, self.transfer, self.web = boards, transfer, web

    def handlers(self):
        return {"share.publish": self.publish, "share.list": self.list, "share.revoke": self.revoke}

    def publish(self, ctx, args):
        _person(ctx, "publishes")
        handle = secrets.token_urlsafe(32)

        def prepare():
            record = self.boards.get(ctx, {"boardId": args["boardId"], "version": args["version"]})["record"]
            excerpts, assets, missing = self.transfer.collect(ctx, record["document"])
            _fits(sum(4 * ((len(data) + 2) // 3) for _, data in assets))       # the base64 alone, before any is made
            # The images go into the one buffer as base64 bytes; "assets" is last, so its "]}" is cut off and written again.
            payload = bytearray(_json({"boardVersion": record["version"], "savedAt": record["at"],
                                       "document": record["document"], "excerpts": excerpts, "missing": missing,
                                       "assets": []}))
            del payload[-2:]
            for index, (meta, data) in enumerate(assets):
                payload += (b',{"asset":' if index else b'{"asset":') + _json(meta) + b',"base64":"'
                payload += base64.b64encode(data)
                payload += b'"}'
            payload += b"]}"
            _fits(len(payload))
            share = {"id": secrets.token_hex(16), "boardId": args["boardId"], "version": args["version"],
                     "at": utc_now()}

            def work(tx, event):
                stored = self.boards.save_share(tx, ctx, share, hashlib.sha256(handle.encode()).hexdigest(), payload)
                # The url is answered once: the room keeps only the handle's sha256.
                return {"requestId": args["requestId"], "event": event["id"], "replayed": False,
                        "share": dict(stored, url=PREFIX + handle)}
            return work
        return self.boards.write(ctx, "share.publish", args, prepare, about=(args["boardId"], None))

    def list(self, ctx, args):
        return {"shares": self.boards.shares(ctx, args["boardId"])}

    def revoke(self, ctx, args):
        _person(ctx, "revokes")

        def work(tx, event):
            return {"requestId": args["requestId"], "event": event["id"], "replayed": False,
                    "share": self.boards.revoke_share(tx, ctx, args["shareId"])}
        return self.boards.write(ctx, "share.revoke", args, lambda: work)

    def serve(self, path):
        asset = _ASSET.fullmatch(path)
        if asset:
            name, kind = asset.groups()
            file = self.web / name if name == "room.css" else self.web / "codeboard" / "assets" / name
            try:
                return _answer(200, TYPES[kind], file.read_bytes())
            except OSError:                                 # not there, or a rebuild is emptying the directory
                return _absent()
        page = _PAGE.fullmatch(path)
        if not page:
            return _absent()
        try:
            payload, revoked = self.boards.share_by_handle(hashlib.sha256(page[1].encode()).hexdigest(), bool(page[2]))
        except model.CodeboardError:
            return _absent()
        if revoked:
            return _absent()
        if page[2]:
            return _answer(200, "application/json; charset=utf-8", payload)
        return _answer(200, "text/html; charset=utf-8", SHELL, **{"Content-Security-Policy": POLICY})
