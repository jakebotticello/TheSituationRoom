"""Frozen publications, against the package fixtures: who may publish, what stays frozen, and what a handle opens."""
import base64
import json
import unittest
from unittest import mock

from room import codeboard_model as model
from room import codeboard_share
from room.tests.test_codeboard_transfer import ENGI, PackageCase

OWNER = model.Ctx(ENGI.arc, {"kind": "human", "id": "jake"})
GUEST = model.Ctx(ENGI.arc, {"kind": "guest", "id": "visitor"})


class Shares(PackageCase):
    def setUp(self):
        super().setUp()
        web = self.dir / "web"
        (web / "codeboard" / "assets").mkdir(parents=True)
        (web / "codeboard" / "assets" / "share.js").write_bytes(b"viewer")
        (web / "room.css").write_bytes(b"body{}")
        (web / "index.html").write_bytes(b"cockpit")
        self.shares = codeboard_share.Shares(self.boards, self.transfer, web)

    def share(self, call, ctx=OWNER, **args):
        out = model.dispatch(self.shares.handlers(), ctx, call, args)
        shape = "ErrorBody" if "error" in out else model.CALLS[call]["result"]
        self.assertEqual(model.check(shape, out), [], out)
        return out

    def publish(self, request="pub-1", ctx=OWNER):
        return self.share("share.publish", ctx, requestId=request, boardId="board-a", version=1)

    def test_only_a_person_publishes_or_revokes_and_a_list_never_carries_the_handle(self):
        for ctx in (ENGI, GUEST):
            self.assertEqual(self.publish(f"no-{ctx.actor['kind']}", ctx)["error"], "forbidden")
        made = self.publish()["share"]
        self.assertEqual(self.share("share.revoke", ENGI, requestId="no", shareId=made["id"])["error"], "forbidden")
        listed = self.share("share.list", ENGI, boardId="board-a")["shares"]
        self.assertEqual(listed, [{k: v for k, v in made.items() if k != "url"}])
        again = self.publish()
        self.assertEqual((again["replayed"], "url" in again["share"]), (True, False))

    def test_a_handle_opens_the_frozen_version_until_it_is_revoked(self):
        made = self.publish()["share"]
        url = made["url"]
        self.write("board.mutate", boardId="board-a", expectedVersion=1, ops=[{"op": "set_title", "title": "Private"}])
        status, kind, body, headers = self.shares.serve(url + "/payload")
        payload = json.loads(body)
        self.assertEqual((status, payload["boardVersion"], payload["document"]["title"]), (200, 1, "Read"))
        self.assertEqual(payload["excerpts"][0]["lines"], ["def load(path):", "    return path.read_text()"])
        self.assertEqual(len(payload["assets"]), 1)
        self.assertEqual((headers["Cache-Control"], headers["Referrer-Policy"]), ("no-store", "no-referrer"))
        page = self.shares.serve(url)
        self.assertEqual(page[0], 200)
        self.assertNotIn(b"token", page[2])
        self.assertIn("frame-ancestors 'none'", page[3]["Content-Security-Policy"])
        self.share("share.revoke", requestId="gone", shareId=made["id"])
        for path in (url, url + "/payload", "/share/" + "a" * 43, "/share/" + "a" * 43 + "/payload"):
            self.assertEqual(self.shares.serve(path)[0], 404, path)

    def packed(self, assets, excerpts=(), missing=()):
        """Shares whose transfer hands over exactly these parts."""
        transfer = mock.Mock()
        transfer.collect.return_value = (list(excerpts), list(assets), list(missing))
        self.shares = codeboard_share.Shares(self.boards, transfer, self.shares.web)

    def test_the_payload_is_exactly_the_collected_parts_with_each_image_in_base64(self):
        record = self.boards.get(OWNER, {"boardId": "board-a", "version": 1})["record"]
        excerpts = [{"path": "é.py", "lines": ['# 漢字 "q"\n']}]
        missing = ["image in 'pic': ünknown — gone"]
        images = [({"id": "a1", "name": "détail 漢.png"}, bytes(range(256))), ({"id": "a2", "name": "b.png"}, b"\x00\xff")]
        for count in (0, 2):
            with self.subTest(images=count):
                assets = images[:count]
                self.packed(assets, excerpts, missing)
                body = self.shares.serve(self.publish(f"pack-{count}")["share"]["url"] + "/payload")[2]
                wire = {"boardVersion": record["version"], "savedAt": record["at"], "document": record["document"],
                        "excerpts": excerpts, "missing": missing,
                        "assets": [{"asset": meta, "base64": base64.b64encode(data).decode("ascii")} for meta, data in assets]}
                self.assertEqual(body, json.dumps(wire, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
                self.assertEqual([(a["asset"], base64.b64decode(a["base64"])) for a in json.loads(body)["assets"]], assets)

    def test_an_oversized_board_is_refused_before_any_image_is_encoded(self):
        self.packed([({"id": "a1"}, b"x" * 600), ({"id": "a2"}, b"y" * 600)])
        with mock.patch.object(codeboard_share, "MAX_PAYLOAD", 1000), \
                mock.patch.object(codeboard_share, "base64", wraps=base64) as codec:      # the module's own name: the handle encodes too
            self.assertEqual(self.publish()["error"], "invalid")
        codec.b64encode.assert_not_called()

    def test_the_size_cap_counts_the_whole_payload_not_only_the_images(self):
        self.packed([({"id": "a1"}, b"x" * 600)])                      # exactly 800 characters of base64
        with mock.patch.object(codeboard_share, "MAX_PAYLOAD", 800):
            self.assertEqual(self.publish()["error"], "invalid")

    def test_only_the_named_viewer_assets_are_served(self):
        self.assertEqual(self.shares.serve("/share/_assets/share.js")[2], b"viewer")
        self.assertEqual(self.shares.serve("/share/_assets/room.css")[2], b"body{}")
        for path in ("/share/_assets/index.html", "/share/_assets/../index.html", "/share/_assets/..%2findex.html",
                     "/share/_assets/absent.js", "/share/", "/api/codeboard"):
            self.assertEqual(self.shares.serve(path)[0], 404, path)


if __name__ == "__main__":
    unittest.main()
