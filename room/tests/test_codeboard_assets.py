"""The Code Map's asset files, under a temporary attachments root."""
import hashlib
import pathlib
import tempfile
import unittest
import unittest.mock

from room import codeboard_assets as assets
from room import codeboard_model as model
from room import config

PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"
OTHERS = {"image/jpeg": b"\xff\xd8\xff\xe0jfif", "image/gif": b"GIF89a....", "image/webp": b"RIFF\x04\0\0\0WEBPVP8 "}


class AssetCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name) / "attachments"
        patch = unittest.mock.patch.object(config, "ATTACHMENTS", self.root)
        patch.start()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(patch.stop)

    def files(self):
        return sorted(p.name for p in self.root.rglob("*") if p.is_file())

    def refused(self, work, word):
        with self.assertRaises(model.CodeboardError) as e:
            work()
        self.assertIn(word, e.exception.detail)
        return e.exception.code

    def test_publishes_under_the_attachments_root_and_reads_back(self):
        for kind, data in dict(OTHERS, **{"image/png": PNG}).items():
            with self.subTest(kind=kind):
                asset = assets.publish(data, kind)
                self.assertEqual((asset["mediaType"], asset["size"], asset["sha256"]),
                                 (kind, len(data), hashlib.sha256(data).hexdigest()))
                self.assertTrue((self.root / "codeboard" / (asset["id"] + assets.EXTENSIONS[kind])).is_file())
                self.assertEqual(assets.read(asset), data)
        self.assertEqual(len(self.files()), 4)

    def test_refusals_name_the_fault_and_write_nothing(self):
        svg = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
        for data, kind, word in ((b"", "image/png", "empty"), (svg, "image/svg+xml", "not one of"),
                                 (PNG, "image/jpeg", "the bytes are image/png")):
            with self.subTest(word=word):
                self.assertEqual(self.refused(lambda: assets.publish(data, kind), word), "invalid")
        with unittest.mock.patch.object(assets, "MAX_BYTES", len(PNG) - 1):
            self.refused(lambda: assets.publish(PNG, "image/png"), "over the")
        self.assertEqual(self.files(), [])

    def test_a_missing_or_altered_file_is_refused(self):
        asset = assets.publish(PNG, "image/png")
        path = self.root / "codeboard" / (asset["id"] + ".png")
        path.write_bytes(PNG + b"!")
        self.assertEqual(self.refused(lambda: assets.read(asset), "no longer matches"), "unavailable")
        path.rename(path.with_suffix(".moved"))
        self.refused(lambda: assets.read(asset), "has no file")


if __name__ == "__main__":
    unittest.main()
