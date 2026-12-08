"""distro.preview.build: the pins Setup.exe fetches against, checked without the network (a fake opener stands in for it)."""
import contextlib
import hashlib
import io
import pathlib
import re
import tempfile
import unittest
import unittest.mock

from distro.preview import build

GOOD = hashlib.sha256(b"good").hexdigest()


def section(name, **keys):
    return f"[{name}]\n" + "".join(f"{key}={value}\n" for key, value in keys.items()) + "\n"


def exe(name):
    return section(name, version="1", file=f"{name}.exe", url=f"https://example.test/{name}.exe", sha256=GOOD)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo = pathlib.Path(self.dir.name)
        self.ini = self.repo / "release_inputs.ini"

    def write(self, wheels="", count=0, drop=None, extra=""):
        text = "".join(exe(name) for name in build.EXES if name != drop) + section("wheels", count=count) + wheels + extra
        self.ini.write_text(text, encoding="utf-8")

    def refused(self, fragment, **kwargs):
        with self.assertRaises(build.Refused) as caught:
            build.check(self.repo, self.ini, **kwargs)
        self.assertIn(fragment, str(caught.exception))

    def test_the_shipped_pins_are_well_formed(self):
        parser = build.check()
        self.assertEqual(int(parser["wheels"]["count"]), len([s for s in parser.sections() if re.fullmatch(r"w\d+", s)]))

    def test_a_clean_file_passes(self):
        self.write(section("w1", file="a.whl", url="https://example.test/a.whl", sha256=GOOD), count=1)
        build.check(self.repo, self.ini)

    def test_each_defect_is_refused_by_name(self):
        self.write(drop="git")
        self.refused("[git] is missing")
        self.write(count=1)
        self.refused("[w1] is missing")
        self.write(extra=section("stray", file="x"))
        self.refused("neither a pinned input")
        self.write(section("w1", file="a.whl", url="http://example.test/a.whl", sha256=GOOD), count=1)
        self.refused("url must be https")
        self.write(section("w1", file="a.whl", url="https://example.test/a.whl", sha256="ABC"), count=1)
        self.refused("sha256")
        self.write(section("w1", file="python.exe", url="https://example.test/a.whl", sha256=GOOD), count=1)
        self.refused("repeated file name")
        self.write(section("w1", file="a.whl", url="https://example.test/a.whl", path="a.whl", sha256=GOOD), count=1)
        self.refused("exactly one of url and path")

    def test_a_wheel_in_the_repo_must_be_the_pinned_bytes(self):
        (self.repo / "a.whl").write_bytes(b"good")
        self.write(section("w1", file="a.whl", path="a.whl", sha256=GOOD), count=1)
        build.check(self.repo, self.ini)
        (self.repo / "a.whl").write_bytes(b"changed")
        self.refused("not the pinned bytes")

    def test_download_compares_every_url_with_its_pin(self):
        self.write()
        build.check(self.repo, self.ini, download=True, open_url=lambda url, timeout: FakeResponse(b"good"))
        self.refused("pinned", download=True, open_url=lambda url, timeout: FakeResponse(b"other"))

    def test_lock_entries_turn_a_file_url_into_a_repo_path(self):
        wheel = self.repo / "wheels" / "p-1-py3-none-any.whl"
        wheel.parent.mkdir()
        wheel.write_bytes(b"good")
        report = {"install": [
            {"download_info": {"url": "https://files.example.test/x/q-2-py3-none-any.whl", "archive_info": {"hashes": {"sha256": GOOD}}}},
            {"download_info": {"url": wheel.as_uri(), "archive_info": {}}}]}
        self.assertEqual(build.lock_entries(report, self.repo), [
            ("p-1-py3-none-any.whl", {"path": "wheels/p-1-py3-none-any.whl", "sha256": GOOD}),
            ("q-2-py3-none-any.whl", {"url": "https://files.example.test/x/q-2-py3-none-any.whl", "sha256": GOOD})])

    def test_the_command_line_names_a_refusal_and_exits_one(self):
        def refuse(**_):
            raise build.Refused("a pin is wrong")
        stderr = io.StringIO()
        with unittest.mock.patch.object(build, "check", refuse), contextlib.redirect_stderr(stderr):
            self.assertEqual(build.main(["check"]), 1)
        self.assertIn("build refused: a pin is wrong", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
