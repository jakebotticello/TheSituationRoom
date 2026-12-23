"""The language runtime's local cache (P52-13): the pinned downloads, and the staging the install does from them.

    python -m room.codeboard_runtime_cache prepare --cache DIR              the one step that uses the network
    python -m room.codeboard_runtime_cache verify  --cache DIR
    python -m room.codeboard_runtime_cache stage   --cache DIR --out DIR

A cache is a folder holding the manifest's downloads under the names their URLs end in. The committed manifest is its
index, so copying the folder to an offline box carries the whole of it.

    prepare(manifest, cache)         download what is absent or different; a download is kept only if it matches its pin
    verify(manifest, cache)          every artifact present and matching
    stage(manifest, cache, dest)     verify, extract into dest\\node and dest\\node_modules, then write dest\\staged.json
    check_staged(manifest, dest)     the files staged.json records are unchanged and the walk of those two folders finds
                                     no other. No cache is needed.

prepare() leaves a file that does not match where it is when no good download replaces it (verify() refuses it), and
removes nothing an earlier manifest left.

staged.json holds the sha256 of every staged file, taken from the bytes stage() extracted from the archives it had
verified (it opens each again by name), and of the manifest it was staged for, so an installed version stays checkable
after its cache is gone. The manifest binds node.exe and each artifact's license files by path and sha256; a staged tree
without exactly those is refused. Every other file is held only to staged.json, so check_staged() finds accidental change,
not one that rewrites the record too. Its walk lists files only, so an added folder link can go unreported, and it skips a
folder it cannot list; a recorded file is read through whatever links lead to it.

Staging is plain extraction: no npm, no package script, and no package here depends on another. A stage that fails removes
what it created. One that is killed, or whose removal Windows refuses, leaves a partial tree: stage() will not write over
it, but the catalog reads no record and may still start it. A dangling link at an output name counts as absent, and archive
names Windows treats as one file or as a device are not refused.

Refusals are CacheError naming the artifact or file. A fetch that fails (no connection, a timeout, an HTTP error or protocol
error) is a FetchError, a CacheError that says the pinned bytes were never seen. A later prepare fetches only what is still
absent or different, so the caller can resume; whether and how often to retry is the caller's to decide, and prepare never
retries. The command line exits 2 for a FetchError and 1 for any other refusal, 0 for success. A malformed pin in the
manifest raises as itself.

One fetch failure has a second route (P56-3): when Python's own TLS refuses a server's certificate (ssl.SSLCertVerificationError,
as in a fresh Windows box that has not yet loaded that issuer's root), that one URL is fetched again through the OS's TLS
(PowerShell Invoke-WebRequest, normal verification). The bytes it writes meet the same archive and exe pins as any download,
and a failure of that route is one FetchError that names both causes. Every other error is as before.
"""
import argparse
import base64
import contextlib
import hashlib
import http.client
import json
import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from . import os_tls
from .codeboard_language_catalog import Unavailable, read_manifest

MANIFEST = Path(__file__).resolve().parents[1] / "codeboard" / "runtime-manifest.json"
OWNED = ("node", "node_modules")                      # stage()'s folders under dest; anything else there is not ours
RECORD = "staged.json"
AGENT = "codeboard-runtime-prepare"
TIMEOUT_S = 120
OS_FETCH_LIMIT_S = 900                                 # the whole PowerShell download, a large archive on a slow line included
OS_FETCH = ("$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; "
            f"Invoke-WebRequest -Uri $env:TSAR_FETCH_URL -OutFile $env:TSAR_FETCH_OUT -UseBasicParsing -TimeoutSec {TIMEOUT_S}")


class CacheError(Exception):
    pass


class FetchError(CacheError):
    """A download did not complete; nothing was judged against its pin."""


class Artifact(NamedTuple):
    name: str                       # the file in the cache
    url: str
    algorithm: str
    digest: bytes
    package: str                    # "" for the node archive


def artifacts(manifest):
    node = manifest["node"]
    out = [Artifact(node["url"].rsplit("/", 1)[1], node["url"], "sha256", bytes.fromhex(node["archiveSha256"]), "")]
    for package in manifest["packages"]:
        algorithm, _, encoded = package["integrity"].partition("-")
        if algorithm != "sha512":
            raise CacheError(f"{package['name']}: integrity is not sha512")
        out.append(Artifact(package["url"].rsplit("/", 1)[1], package["url"], algorithm, base64.b64decode(encoded),
                            package["name"]))
    return out


def _node_member(artifact, name):
    return f"{artifact.name.removesuffix('.zip')}/{name}"


def _check(manifest, artifact, path):
    """-> None, or why the file at `path` is not the pinned artifact."""
    try:
        with open(path, "rb") as handle:
            if hashlib.file_digest(handle, artifact.algorithm).digest() != artifact.digest:
                return f"{artifact.name}: its {artifact.algorithm} is not the pinned one"
        if not artifact.package:
            with zipfile.ZipFile(path) as archive:
                inner = hashlib.sha256(archive.read(_node_member(artifact, "node.exe"))).hexdigest()
            if inner != manifest["node"]["exeSha256"]:
                return f"{artifact.name}: the node.exe inside is not the pinned one"
    except FileNotFoundError:
        return f"{artifact.name}: missing from the cache"
    except (OSError, KeyError, zipfile.BadZipFile) as err:
        return f"{artifact.name}: cannot be read ({err})"
    return None


def verify(manifest, cache):
    for artifact in artifacts(manifest):
        if why := _check(manifest, artifact, Path(cache, artifact.name)):
            raise CacheError(why)


def _cert_failure(err):
    """Is this fetch error Python's TLS refusing the server's certificate (raised bare, or as a URLError's reason)?"""
    return isinstance(getattr(err, "reason", err), ssl.SSLCertVerificationError)


def _os_fetch(url, dest):
    """Download `url` to `dest` through the OS's TLS (PowerShell Invoke-WebRequest, normal verification). The url and path travel in the
    environment, never in the command text. OSError (also when PowerShell cannot start) or SubprocessError when it did not complete."""
    done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", OS_FETCH], capture_output=True, text=True,
                          timeout=OS_FETCH_LIMIT_S, env={**os.environ, "TSAR_FETCH_URL": url, "TSAR_FETCH_OUT": str(dest)})
    if done.returncode:
        raise OSError(f"PowerShell exited {done.returncode}: {' '.join(done.stderr.split())[:300]}")


def prepare(manifest, cache, open_url=os_tls.urlopen, os_fetch=_os_fetch):
    """-> {artifact name: "kept" | "fetched"}. A certificate refusal from Python's TLS is retried once through `os_fetch` (see the module note)."""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    done = {}
    for artifact in artifacts(manifest):
        target = cache / artifact.name
        if _check(manifest, artifact, target) is None:
            done[artifact.name] = "kept"
            continue
        part = cache / (artifact.name + ".part")
        try:
            request = urllib.request.Request(artifact.url, headers={"User-Agent": AGENT})
            try:
                with open_url(request, timeout=TIMEOUT_S) as response, open(part, "wb") as handle:
                    shutil.copyfileobj(response, handle)
            except OSError as err:
                if not _cert_failure(err):
                    raise
                print(f"{AGENT}: {artifact.name}: Python's TLS refused the certificate ({err}); fetching it through the OS TLS", file=sys.stderr)
                try:
                    os_fetch(artifact.url, part)
                except (OSError, subprocess.SubprocessError) as os_err:
                    raise FetchError(f"{artifact.name}: could not be fetched from {artifact.url} "
                                     f"(Python TLS refused the certificate: {err}; the OS TLS fallback failed: {os_err})") from None
            if why := _check(manifest, artifact, part):
                raise CacheError(f"{why}; the download from {artifact.url} was not kept")
            os.replace(part, target)
        except (OSError, http.client.HTTPException) as err:
            raise FetchError(f"{artifact.name}: could not be fetched from {artifact.url} ({err})") from None
        finally:
            part.unlink(missing_ok=True)
        done[artifact.name] = "fetched"
    return done


def _escapes(parts):
    """Could these '/'-split parts, joined on Windows, land anywhere but under their folder?"""
    return any(part == ".." or "\\" in part or ":" in part for part in parts)


def _packed(manifest, cache):
    """(path under dest, bytes) for every file stage() owns, read from verified artifacts."""
    for artifact in artifacts(manifest):
        path = Path(cache, artifact.name)
        if not artifact.package:
            with zipfile.ZipFile(path) as archive:
                # Only node.exe and the license files: LICENSE carries the notices of what node.exe bundles.
                for name in ("node.exe", *manifest["node"]["notices"]):
                    try:
                        yield f"node/{name}", archive.read(_node_member(artifact, name))
                    except KeyError:
                        raise CacheError(f"{artifact.name}: holds no {name}") from None
            continue
        with tarfile.open(path, "r:gz") as archive:
            for member in archive:
                if member.isdir():
                    continue
                parts = PurePosixPath(member.name).parts[1:]          # the tarball's own top folder is dropped
                if member.name.startswith("/") or not parts or _escapes(parts) or not member.isfile():
                    raise CacheError(f"{artifact.name}: refuses the entry '{member.name}'")
                yield "/".join(("node_modules", artifact.package, *parts)), archive.extractfile(member).read()


def _manifest_digest(manifest):
    """Of the manifest's content, so a checkout's line endings do not change it."""
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _bound(manifest, files):
    """Refuse unless `files` ({staged path: sha256}) holds the pinned node.exe and every license file as bound."""
    pinned = {manifest["node"]["exe"]: manifest["node"]["exeSha256"]}
    pinned.update({f"node/{path}": digest for path, digest in manifest["node"]["notices"].items()})
    for package in manifest["packages"]:
        pinned.update({f"node_modules/{package['name']}/{path}": digest for path, digest in package["notices"].items()})
    for path, digest in pinned.items():
        if files.get(path) != digest:
            raise CacheError(f"{path}: not the file the manifest pins")


def stage(manifest, cache, dest):
    """-> the number of files extracted."""
    dest = Path(dest)
    for name in (*OWNED, RECORD):
        if (dest / name).exists():
            raise CacheError(f"{dest / name} already exists; stage() writes only a fresh tree")
    verify(manifest, cache)
    # What this attempt creates, and so removes if it fails. A dangling link passes exists() above but was there before.
    ours = [dest / name for name in (*OWNED, RECORD) if not os.path.lexists(dest / name)]
    files = {}
    try:
        for relative, data in _packed(manifest, cache):
            path = dest / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            files[relative] = hashlib.sha256(data).hexdigest()
        _bound(manifest, files)
        # Written last: a stage that stopped part-way has no record, so check_staged() refuses it.
        record = {"manifestSha256": _manifest_digest(manifest), "files": files}
        (dest / RECORD).write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    except BaseException as err:
        _discard(ours)
        if isinstance(err, OSError):
            raise CacheError(f"staging into {dest} failed: {err}") from None
        raise
    return len(files)


def _discard(paths):
    """Removes each file or folder as far as Windows lets it, following no link."""
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)
        with contextlib.suppress(OSError):
            path.unlink()


def check_staged(manifest, dest):
    dest = Path(dest)
    try:
        record = json.loads((dest / RECORD).read_text(encoding="utf-8"))
        staged_for, files = record["manifestSha256"], dict(record["files"])
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise CacheError(f"{RECORD} cannot be read ({err!r})") from None
    if staged_for != _manifest_digest(manifest):
        raise CacheError(f"{RECORD}: staged for a different runtime manifest")
    _bound(manifest, files)
    expected = set()
    for relative, digest in files.items():
        parts = PurePosixPath(relative).parts
        if not parts or parts[0] not in OWNED or _escapes(parts):
            raise CacheError(f"{RECORD}: names '{relative}', outside the staged folders")
        try:
            with open(dest / relative, "rb") as handle:
                held = hashlib.file_digest(handle, "sha256").hexdigest()
        except OSError:
            raise CacheError(f"staged file missing: {relative}") from None
        if held != digest:
            raise CacheError(f"staged file changed: {relative}")
        expected.add(os.path.normcase(dest / relative))
    for name in OWNED:
        for folder, _, found in os.walk(dest / name):
            for file in found:
                if os.path.normcase(os.path.join(folder, file)) not in expected:
                    raise CacheError(f"staged file not recorded: {Path(folder, file).relative_to(dest).as_posix()}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="codeboard_runtime_cache", allow_abbrev=False)
    parser.add_argument("command", choices=("prepare", "verify", "stage"))
    parser.add_argument("--cache", required=True)
    parser.add_argument("--out")
    parser.add_argument("--manifest", default=str(MANIFEST))
    args = parser.parse_args(argv)
    if (args.command == "stage") != bool(args.out):
        parser.error("--out goes with stage, and stage needs it")
    try:
        manifest = read_manifest(args.manifest)
        if args.command == "prepare":
            for name, what in prepare(manifest, args.cache).items():
                print(f"{what}: {name}")
        elif args.command == "verify":
            verify(manifest, args.cache)
            print("verified")
        else:
            print(f"staged {stage(manifest, args.cache, args.out)} files into {args.out}")
    except (CacheError, Unavailable) as err:
        fetch = isinstance(err, FetchError)
        print(f"refused: {err}" + (" (not judged against its pin; a later prepare fetches only what is still missing)"
                                   if fetch else ""), file=sys.stderr)
        return 2 if fetch else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
