"""Portable review packages, against a temporary repository, database and attachment folder."""
import base64
import io
import json
import unittest
import unittest.mock
import zipfile

from room import codeboard_model as model
from room import codeboard_transfer, config
from room.tests.test_codeboard_source import ENGI, RepoCase

PNG = b"\x89PNG\r\n\x1a\n" + b"dot"
ELSEWHERE = model.Ctx("HARNESS_other", ENGI.actor)


class PackageCase(RepoCase):
    """RepoCase with the transfer service and one saved board holding a source reference, an image and a trace quote."""

    def setUp(self):
        super().setUp()
        patch = unittest.mock.patch.object(config, "ATTACHMENTS", self.dir / "attachments")
        patch.start()
        self.addCleanup(patch.stop)
        self.transfer = codeboard_transfer.Transfer(self.boards, self.source)
        self.asset = self.write("asset.put", name="dot.png", mediaType="image/png",
                                base64=base64.b64encode(PNG).decode())["asset"]
        self.said = self.log.append(frm="engi1", to=["room"], kind="say", body="the loader is done", arc=ENGI.arc)["id"]
        self.document = self.board(self.at(self.first), [
            self.peek(),
            {"id": "pic", "kind": "image", "assetId": self.asset["id"], "alt": "a dot"},
            {"id": "said", "kind": "trace_quote", "event": self.said, "from": "engi1", "quote": "done"},
        ])
        self.assertNotIn("error", self.write("board.create", document=self.document))

    def call(self, call, args, ctx=ENGI):
        handlers = {**self.boards.handlers(), **self.source.handlers(), **self.transfer.handlers()}
        out = model.dispatch(handlers, ctx, call, args)
        shape = "ErrorBody" if "error" in out else model.CALLS[call]["result"]
        self.assertEqual(model.check(shape, out), [], out)
        return out

    def export(self):
        return self.call("transfer.export", {"boardId": "board-a", "version": 1})

    def bring(self, data, ctx=ENGI, request="import-1"):
        return self.call("transfer.import", {"requestId": request, "base64": base64.b64encode(data).decode()}, ctx)

    def unpacked(self):
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(self.export()["package"]["base64"]))) as packed:
            return {name: packed.read(name) for name in packed.namelist()}

    @staticmethod
    def packed(entries):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        return out.getvalue()


class RoundTrip(PackageCase):
    def test_an_import_is_a_new_board_with_the_same_pins_images_and_quotes(self):
        out = self.export()
        self.assertEqual(out["missing"], [])
        got = self.bring(base64.b64decode(out["package"]["base64"]))
        self.assertEqual(got["missing"],
                         [f"trace event {self.said} in 'said': an imported quote is not checked against this room's log"])
        receipt = got["receipt"]
        document = receipt["stored"]["document"]
        self.assertNotEqual(receipt["boardId"], "board-a")
        self.assertEqual((document["pins"], document["blocks"][0]), (self.document["pins"], self.document["blocks"][0]))
        self.assertEqual([(q["first"], q["last"]) for q in receipt["quotes"]],
                         [("def load(path):", "    return path.read_text()")])
        image = document["blocks"][1]["assetId"]
        self.assertNotEqual(image, self.asset["id"])
        self.assertEqual(base64.b64decode(self.call("asset.get", {"assetId": image})["base64"]), PNG)
        again = self.bring(base64.b64decode(out["package"]["base64"]))
        self.assertEqual((again["receipt"]["boardId"], again["receipt"]["replayed"]), (receipt["boardId"], True))
        onward = self.call("transfer.export", {"boardId": receipt["boardId"], "version": 1})
        third = self.bring(base64.b64decode(onward["package"]["base64"]), request="import-2")
        self.assertEqual([d["origin"] for d in (document, third["receipt"]["stored"]["document"])], ["imported"] * 2)

    def test_what_cannot_be_read_here_is_named_and_never_quoted_from_the_package(self):
        entries = self.unpacked()
        manifest = json.loads(entries["manifest.json"])
        manifest["document"]["pins"]["head"]["commit"] = "f" * 40
        manifest["assets"] = []
        manifest["document"]["blocks"][0]["ref"]["quote"] = {"first": "claimed", "last": "claimed"}
        got = self.bring(self.packed({"manifest.json": json.dumps(manifest)}), ELSEWHERE)
        self.assertNotIn("quote", got["receipt"]["stored"]["document"]["blocks"][0]["ref"])
        said = "\n".join(got["missing"])
        for part in ("source src/loader.py:3-4", "head revision", "image in 'pic'",
                     f"trace event {self.said} in 'said': it belongs to {ENGI.arc}"):
            self.assertIn(part, said)
        self.assertEqual(got["receipt"]["quotes"], [])
        image = got["receipt"]["stored"]["document"]["blocks"][1]["assetId"]
        self.assertEqual(self.call("asset.get", {"assetId": image}, ELSEWHERE)["error"], "unavailable")


class Refusals(PackageCase):
    def test_a_package_that_is_not_exactly_its_manifest_is_refused_by_name(self):
        entries = self.unpacked()
        manifest = json.loads(entries["manifest.json"])
        asset = f"assets/{self.asset['sha256']}"
        bzipped = io.BytesIO()
        with zipfile.ZipFile(bzipped, "w", zipfile.ZIP_BZIP2) as archive:
            archive.writestr("manifest.json", entries["manifest.json"])

        def claiming(**changed):
            return self.packed({**entries, "manifest.json": json.dumps(dict(manifest, **changed))})
        cases = (
            (b"not a zip", "not a readable package"),
            (bzipped.getvalue(), "manifest.json: compression method 12"),
            (self.packed({**entries, "é": b"x"}).replace("é".encode(), b"\xff\xfe"), "UnicodeDecodeError"),
            (claiming(missing=["\ud800"]), "unpaired surrogate"),
            (claiming(origin={"arc": "a" * 201, "repo": "demo"}), "at most 200 characters"),
            (claiming(origin={"arc": ENGI.arc, "repo": 7}), "at most 200 characters"),
            (self.packed({**entries, "../evil": b"x"}), "extra ['../evil']"),
            (self.packed({"manifest.json": entries["manifest.json"]}), "lacking"),
            (self.packed({**entries, asset: PNG + b"!"}), "does not match its sha256"),
            (self.packed({**entries, "manifest.json": json.dumps(dict(manifest, token="x"))}), "unknown keys ['token']"),
            (self.packed({**entries, "manifest.json": json.dumps(dict(manifest, version=2))}), "version 2"),
        )
        for number, (data, words) in enumerate(cases):
            out = self.bring(data, request=f"bad-{number}")
            self.assertEqual(out.get("error"), "invalid", out)
            self.assertIn(words, out["detail"])
        self.assertEqual(len(self.call("board.list", {})["boards"]), 1)


if __name__ == "__main__":
    unittest.main()
