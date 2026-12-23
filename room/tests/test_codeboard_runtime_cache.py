"""The language runtime cache (P52-13) on small stand-in archives; nothing here reaches a network."""
import base64
import contextlib
import copy
import hashlib
import http.client
import io
import json
import pathlib
import shutil
import ssl
import subprocess
import tarfile
import tempfile
import unittest
import urllib.error
import zipfile
from unittest import mock

from room import codeboard_language_catalog as catalog
from room import codeboard_runtime_cache as cache

ROOT = pathlib.Path(__file__).resolve().parents[2]
COMMITTED = catalog.read_manifest(ROOT / "codeboard" / "runtime-manifest.json")


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def tarred(files, link=None):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        if link:
            member = tarfile.TarInfo(link)
            member.type, member.linkname = tarfile.SYMTYPE, "elsewhere"
            archive.addfile(member)
    return out.getvalue()


class Runtime(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = pathlib.Path(folder.name).resolve()
        self.cache, self.out = self.base / "cache", self.base / "runtime"
        self.manifest = copy.deepcopy(COMMITTED)
        node = self.manifest["node"]
        top = node["url"].rsplit("/", 1)[1].removesuffix(".zip")
        self.served = {node["url"]: zipped({f"{top}/node.exe": b"node", f"{top}/LICENSE": b"notices",
                                            f"{top}/npm.cmd": b"not kept"})}
        node["exeSha256"] = hashlib.sha256(b"node").hexdigest()
        node["archiveSha256"] = hashlib.sha256(self.served[node["url"]]).hexdigest()
        node["notices"] = {"LICENSE": hashlib.sha256(b"notices").hexdigest()}
        entries = {"pyright": ("langserver.index.js",), "typescript-language-server": ("lib/cli.mjs",),
                   "typescript": ("lib/tsserver.js",)}
        for package in self.manifest["packages"]:
            files = {"package/package.json": json.dumps({"version": package["version"]}).encode()}
            files.update({f"package/{notice}": b"terms" for notice in package["notices"]})
            files.update({f"package/{entry}": b"" for entry in entries[package["name"]]})
            package["notices"] = dict.fromkeys(package["notices"], hashlib.sha256(b"terms").hexdigest())
            self.pin(package, tarred(files))
        self.asked = []

    def pin(self, package, data):
        self.served[package["url"]] = data
        package["integrity"] = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()

    def fetch(self, request, timeout):
        self.asked.append((request.full_url, request.get_header("User-agent")))
        return io.BytesIO(self.served[request.full_url])

    def prepare(self):
        return cache.prepare(self.manifest, self.cache, open_url=self.fetch)

    def refused(self, words, work, *args):
        with self.assertRaisesRegex(cache.CacheError, words):
            work(self.manifest, self.cache, *args)

    def test_prepare_fills_the_cache_once_under_a_generic_name(self):
        self.assertEqual(set(self.prepare().values()), {"fetched"})
        self.assertEqual({agent for _, agent in self.asked}, {cache.AGENT})
        self.assertEqual(sorted(path.name for path in self.cache.iterdir()),
                         sorted(url.rsplit("/", 1)[1] for url in self.served))
        self.assertEqual(set(self.prepare().values()), {"kept"})
        self.assertEqual(len(self.asked), 4)

    def test_a_download_that_is_not_the_pin_is_not_kept(self):
        url = self.manifest["packages"][0]["url"]
        self.served[url] = tarred({"package/package.json": b"{}"})
        with self.assertRaisesRegex(cache.CacheError, "pyright-.*sha512 is not the pinned one"):
            self.prepare()
        self.assertEqual([path.name for path in self.cache.iterdir() if "pyright" in path.name], [])

    def test_a_missing_or_changed_artifact_is_named(self):
        self.prepare()
        target = self.cache / "typescript-6.0.3.tgz"
        target.write_bytes(b"changed")
        self.refused("typescript-6.0.3.tgz: its sha512", cache.verify)
        target.unlink()
        self.refused("typescript-6.0.3.tgz: missing", cache.stage, self.out)
        self.assertFalse(self.out.exists())

    def test_the_node_inside_the_archive_must_be_the_pin(self):
        self.manifest["node"]["exeSha256"] = "0" * 64
        with self.assertRaisesRegex(cache.CacheError, "node.exe inside is not the pinned one"):
            self.prepare()

    def test_a_staged_runtime_is_one_the_catalog_will_start(self):
        self.prepare()
        cache.stage(self.manifest, self.cache, self.out)
        self.assertEqual(sorted(path.name for path in (self.out / "node").iterdir()), ["LICENSE", "node.exe"])
        self.assertTrue((self.out / "node_modules" / "pyright" / "LICENSE.txt").is_file())
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        for language in catalog.LANGUAGES:
            catalog.Catalog(manifest, self.out).resolve(language)
        self.refused("already exists", cache.stage, self.out)

    def test_a_license_file_that_is_not_the_bound_one_is_refused(self):
        self.prepare()
        bound = self.manifest["packages"][2]["notices"]
        held, bound["ThirdPartyNoticeText.txt"] = bound["ThirdPartyNoticeText.txt"], "0" * 64
        self.refused("node_modules/typescript/ThirdPartyNoticeText.txt: not the file", cache.stage, self.out)
        self.assertEqual(list(self.out.iterdir()), [])      # nothing of the attempt is left to start or to block the next
        bound["ThirdPartyNoticeText.txt"] = held
        cache.stage(self.manifest, self.cache, self.out)

    def test_a_stage_that_cannot_write_is_refused_and_removes_only_its_own(self):
        self.prepare()
        (self.out / "semantic").mkdir(parents=True)
        write = pathlib.Path.write_bytes

        def full(path, data):
            if "typescript" in path.parts:
                raise OSError("no room left")
            return write(path, data)

        with mock.patch.object(pathlib.Path, "write_bytes", full):
            self.refused("staging into .* failed: no room left", cache.stage, self.out)
        self.assertEqual([path.name for path in self.out.iterdir()], ["semantic"])
        cache.stage(self.manifest, self.cache, self.out)

    def test_the_node_that_is_bound_is_the_one_the_manifest_names(self):
        self.prepare()
        self.manifest["node"]["exe"] = "node/other.exe"
        self.refused("node/other.exe: not the file the manifest pins", cache.stage, self.out)

    def staged(self):
        self.prepare()
        cache.stage(self.manifest, self.cache, self.out)

    def unfit(self, words):
        with self.assertRaisesRegex(cache.CacheError, words):
            cache.check_staged(self.manifest, self.out)

    def test_an_installed_runtime_is_checked_again_after_its_cache_is_gone(self):
        self.staged()
        shutil.rmtree(self.cache)
        (self.out / "semantic").mkdir()
        (self.out / "semantic" / "worker.mjs").write_bytes(b"the installer's own")
        cache.check_staged(self.manifest, self.out)
        extra = self.out / "node_modules" / "pyright" / "extra.js"
        extra.write_bytes(b"x")
        self.unfit("not recorded: node_modules/pyright/extra.js")
        extra.unlink()
        (self.out / "node" / "LICENSE").write_bytes(b"other")
        self.unfit("changed: node/LICENSE")
        (self.out / "node" / "LICENSE").unlink()
        self.unfit("missing: node/LICENSE")

    def test_the_record_must_be_this_manifests(self):
        self.staged()
        held = self.manifest["packages"][0]["version"]
        self.manifest["packages"][0]["version"] = "0.0.1"
        self.unfit("a different runtime manifest")
        self.manifest["packages"][0]["version"] = held
        written = (self.out / cache.RECORD).read_text(encoding="utf-8")
        for name in ("../outside", "node/..\\..\\outside"):
            record = json.loads(written)
            record["files"][name] = "0" * 64
            (self.out / cache.RECORD).write_text(json.dumps(record), encoding="utf-8")
            self.unfit("outside the staged folders")
        (self.out / cache.RECORD).unlink()
        self.unfit("staged.json cannot be read")

    def test_an_entry_that_would_leave_its_folder_is_refused(self):
        for index, (data, name) in enumerate(((tarred({"package/../../escape.js": b"x"}), "escape.js"),
                                              (tarred({}, link="package/link"), "package/link"))):
            self.pin(self.manifest["packages"][0], data)
            self.prepare()
            self.refused(f"refuses the entry '.*{name}'", cache.stage, self.base / f"staged{index}")
        self.assertEqual(list(self.base.rglob("escape.js")), [])

    def test_a_fetch_that_does_not_complete_is_a_fetch_error_and_a_bad_download_is_not(self):
        for failure in (OSError("no route"), http.client.IncompleteRead(b"x"), http.client.BadStatusLine("?")):
            def dropped(request, timeout, failure=failure):
                raise failure

            with self.assertRaisesRegex(cache.FetchError, "could not be fetched from https://nodejs.org/"):
                cache.prepare(self.manifest, self.cache, open_url=dropped)
        self.assertEqual(list(self.cache.iterdir()), [])             # no half download left behind
        self.served[self.manifest["packages"][0]["url"]] = b"not the pin"
        with self.assertRaises(cache.CacheError) as caught:
            self.prepare()
        self.assertNotIsInstance(caught.exception, cache.FetchError)

    # P56-3: a certificate refusal from Python's TLS is retried once through the OS's TLS; the pins still decide
    def refusing(self, failure):
        def dropped(request, timeout):
            raise failure
        return dropped

    @staticmethod
    def cert_failure(wrapped=True):
        err = ssl.SSLCertVerificationError(1, "certificate verify failed: unable to get local issuer certificate")
        return urllib.error.URLError(err) if wrapped else err

    def test_a_certificate_refusal_is_fetched_again_through_the_os_and_the_cache_verifies(self):
        for wrapped in (True, False):
            shutil.rmtree(self.cache, ignore_errors=True)
            through = []

            def through_os(url, dest):
                through.append(url)
                pathlib.Path(dest).write_bytes(self.served[url])
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                done = cache.prepare(self.manifest, self.cache, open_url=self.refusing(self.cert_failure(wrapped)), os_fetch=through_os)
            self.assertEqual(set(done.values()), {"fetched"})
            self.assertEqual(said.getvalue().count("Python's TLS refused the certificate"), 4)     # the line a walk captures: one per fetched artifact
            self.assertEqual(sorted(through), sorted(self.served))
            cache.verify(self.manifest, self.cache)

    def test_bytes_from_the_os_fallback_that_are_not_the_pin_are_refused_and_not_kept(self):
        def tampered(url, dest):
            pathlib.Path(dest).write_bytes(b"tampered")
        with self.assertRaises(cache.CacheError) as caught:
            cache.prepare(self.manifest, self.cache, open_url=self.refusing(self.cert_failure()), os_fetch=tampered)
        self.assertNotIsInstance(caught.exception, cache.FetchError)
        self.assertRegex(str(caught.exception), "sha256 is not the pinned one; the download from https://nodejs.org/.* was not kept")
        self.assertEqual(list(self.cache.iterdir()), [])

    def test_a_failed_os_fallback_is_one_fetch_error_naming_both_causes_and_leaves_no_part_file(self):
        for failure in (OSError("PowerShell exited 1: name could not be resolved"), subprocess.TimeoutExpired("powershell.exe", 900)):
            def broken(url, dest, failure=failure):
                pathlib.Path(dest).write_bytes(b"half")
                raise failure
            with self.assertRaises(cache.FetchError) as caught:
                cache.prepare(self.manifest, self.cache, open_url=self.refusing(self.cert_failure()), os_fetch=broken)
            text = str(caught.exception)
            self.assertIn("could not be fetched from https://nodejs.org/", text)
            self.assertIn("certificate verify failed: unable to get local issuer certificate", text)
            self.assertIn(str(failure), text)
            self.assertEqual(list(self.cache.iterdir()), [])

    def test_any_other_failure_is_not_retried_through_the_os(self):
        for failure in (urllib.error.URLError(ConnectionResetError("reset")), urllib.error.URLError(ssl.SSLError("handshake failure")),
                        OSError("no route"), http.client.IncompleteRead(b"x")):
            through = mock.Mock()
            with self.assertRaisesRegex(cache.FetchError, "could not be fetched from https://nodejs.org/"):
                cache.prepare(self.manifest, self.cache, open_url=self.refusing(failure), os_fetch=through)
            through.assert_not_called()

    def test_the_os_fetch_carries_the_url_and_path_in_the_environment_and_names_a_failure(self):
        target = self.base / "x.part"
        with mock.patch.object(cache.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            cache._os_fetch("https://example.test/a b.zip", target)
        command, options = run.call_args[0][0], run.call_args[1]
        self.assertEqual(command[:3], ["powershell.exe", "-NoProfile", "-NonInteractive"])
        self.assertNotIn("example.test", " ".join(command))
        self.assertEqual((options["env"]["TSAR_FETCH_URL"], options["env"]["TSAR_FETCH_OUT"]), ("https://example.test/a b.zip", str(target)))
        failed = subprocess.CompletedProcess([], 1, "", "Invoke-WebRequest : The remote\nname could not be resolved")
        with mock.patch.object(cache.subprocess, "run", return_value=failed), \
                self.assertRaisesRegex(OSError, "PowerShell exited 1: Invoke-WebRequest : The remote name could not be resolved"):
            cache._os_fetch("https://example.test/a.zip", target)

    def run_cli(self, *args):
        manifest = self.base / "manifest.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cache.main([*args, "--manifest", str(manifest)])
        return code, out.getvalue(), err.getvalue()

    def test_the_command_line_exits_0_for_a_good_cache_1_for_a_refused_one_and_2_for_a_fetch_that_failed(self):
        self.assertEqual(self.run_cli("verify", "--cache", str(self.cache))[0], 1)            # the empty cache of the old path
        self.prepare()
        self.assertEqual(self.run_cli("verify", "--cache", str(self.cache)), (0, "verified\n", ""))
        (self.cache / "typescript-6.0.3.tgz").write_bytes(b"changed")
        code, _, err = self.run_cli("verify", "--cache", str(self.cache))
        self.assertEqual(code, 1)
        self.assertIn("refused: typescript-6.0.3.tgz: its sha512 is not the pinned one", err)
        with mock.patch.object(cache, "prepare", side_effect=cache.FetchError("x: could not be fetched")):
            code, _, err = self.run_cli("prepare", "--cache", str(self.cache))
        self.assertEqual((code, err), (2, "refused: x: could not be fetched "
                                          "(not judged against its pin; a later prepare fetches only what is still missing)\n"))
        with mock.patch.object(cache, "prepare", side_effect=cache.CacheError("x: not the pinned one")):
            self.assertEqual(self.run_cli("prepare", "--cache", str(self.cache))[0], 1)


if __name__ == "__main__":
    unittest.main()
