"""Bounded, typed broker fetch frames; no request can select a file or credential."""
import base64
import binascii
import hashlib
import json
import re
import time
import secrets
import shutil
from contextlib import contextmanager

from . import policy

TIMEOUT_S = 120
CHUNK = 32 * 1024
MAX_BUNDLE = 512 * 1024 * 1024
MAX_HEADS = 1024
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def head(value):
    value = policy.ref(value)
    if value.casefold() == "refs/heads/head":
        raise policy.Refused("fetch refuses reserved origin/HEAD destination")
    return value


def heads(rows):
    if not isinstance(rows, list) or len(rows) > MAX_HEADS:
        raise policy.Refused("fetch advertised head count exceeded")
    found, folded = {}, set()
    for row in rows:
        policy.fields(row, ("ref", "oid"))
        ref, oid = head(row["ref"]), policy.oid(row["oid"])
        if ref in found or ref.casefold() in folded:
            raise policy.Refused("fetch advertised heads duplicate")
        found[ref] = oid
        folded.add(ref.casefold())
    return found


def identity(value):
    if not isinstance(value, list) or not value or len(value) > 4 or any(type(n) is not int or n < 0 for n in value):
        raise policy.Refused("fetch workspace identity invalid")
    return value


def digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise policy.Refused("fetch digest invalid")
    return value


def destination(value):
    parts = value.split("/") if isinstance(value, str) else []
    if len(parts) != 2 or "/".join(policy.destination(*parts)) != value:
        raise policy.Refused("fetch destination invalid")
    return value


def start(frame, workspace_id):
    policy.fields(frame, ("kind", "destination", "workspace_id", "scope", "ref_count", "bytes", "sha256"))
    if frame["kind"] != "start" or identity(frame["workspace_id"]) != list(workspace_id):
        raise policy.Refused("fetch workspace identity mismatch")
    destination(frame["destination"])
    digest(frame["scope"])
    digest(frame["sha256"])
    if type(frame["ref_count"]) is not int or not 0 <= frame["ref_count"] <= MAX_HEADS:
        raise policy.Refused("fetch advertised head count exceeded")
    if type(frame["bytes"]) is not int or not 0 <= frame["bytes"] <= MAX_BUNDLE:
        raise policy.Refused("fetch bundle size exceeded")
    if bool(frame["ref_count"]) != bool(frame["bytes"]):
        raise policy.Refused("fetch empty manifest/bundle mismatch")
    return frame


def manifest_sha(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def summary(value):
    policy.fields(value, ("destination", "ref_count", "import_status", "exit"))
    destination(value["destination"])
    if type(value["ref_count"]) is not int or not 0 <= value["ref_count"] <= MAX_HEADS:
        raise policy.Refused("fetch summary count invalid")
    if not ((value["import_status"] == "verified" and type(value["exit"]) is int and value["exit"] == 0)
            or (value["import_status"] == "unconfirmed" and value["exit"] is None)):
        raise policy.Refused("fetch summary import result invalid")
    return value


def frames(info, rows, source):
    yield info
    for row in rows:
        yield {"kind": "ref", **row}
    total, seq, hashed = 0, 0, hashlib.sha256()
    if source is not None:
        with source.open("rb") as stream:
            while data := stream.read(CHUNK):
                total += len(data)
                if total > MAX_BUNDLE:
                    raise policy.Refused("fetch bundle size exceeded")
                hashed.update(data)
                yield {"kind": "chunk", "seq": seq, "data": base64.b64encode(data).decode("ascii")}
                seq += 1
    if total != info["bytes"] or hashed.hexdigest() != info["sha256"]:
        raise policy.Refused("fetch bundle changed during export")
    yield {"kind": "end", "chunks": seq, "bytes": total, "sha256": hashed.hexdigest(), "manifest": manifest_sha(rows)}


def receive(read, output, workspace_id):
    """Read into a fresh local file; only a fully checked end frame releases its manifest."""
    info = start(read(), workspace_id)
    rows = []
    for _ in range(info["ref_count"]):
        row = read()
        policy.fields(row, ("kind", "ref", "oid"))
        if row["kind"] != "ref":
            raise policy.Refused("fetch manifest order invalid")
        rows.append({"ref": row["ref"], "oid": row["oid"]})
    heads(rows)
    total, seq, hashed = 0, 0, hashlib.sha256()
    with output.open("xb") as stream:
        while True:
            row = read()
            if isinstance(row, dict) and row.get("kind") == "end":
                policy.fields(row, ("kind", "chunks", "bytes", "sha256", "manifest"))
                if (type(row["chunks"]) is not int or row["chunks"] != seq or type(row["bytes"]) is not int
                        or row["bytes"] != total or total != info["bytes"] or row["sha256"] != hashed.hexdigest()
                        or row["sha256"] != info["sha256"] or row["manifest"] != manifest_sha(rows)):
                    raise policy.Refused("fetch stream length/digest mismatch")
                return info, rows
            policy.fields(row, ("kind", "seq", "data"))
            if row["kind"] != "chunk" or type(row["seq"]) is not int or row["seq"] != seq or not isinstance(row["data"], str):
                raise policy.Refused("fetch chunk order invalid")
            if len(row["data"]) > ((CHUNK + 2) // 3) * 4:
                raise policy.Refused("fetch chunk size exceeded")
            try:
                data = base64.b64decode(row["data"], validate=True)
            except (binascii.Error, ValueError):
                raise policy.Refused("fetch chunk encoding invalid") from None
            if not data or len(data) > CHUNK:
                raise policy.Refused("fetch chunk size invalid")
            total += len(data)
            if total > info["bytes"]:
                raise policy.Refused("fetch bundle size exceeded")
            stream.write(data)
            hashed.update(data)
            seq += 1


def remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise policy.Refused("fetch total deadline expired")
    return left


def advertised(text, separator=" "):
    rows = []
    if not text:
        return rows
    for line in text.removesuffix("\n").split("\n"):
        parts = line.split(separator)
        if len(parts) != 2:
            raise policy.Refused("fetch advertised head answer invalid")
        rows.append({"oid": parts[0], "ref": parts[1]})
    heads(rows)
    return sorted(rows, key=lambda row: row["ref"])


def scope_hash(scope):
    return hashlib.sha256(json.dumps(scope, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@contextmanager
def export(engine, scope, deadline):
    """Network Git stays in a fresh broker-owned bare stage; cleanup is best effort."""
    folder = engine.root / "reads" / secrets.token_hex(16)
    stage, bundle = folder / "repo.git", folder / "export.bundle"
    try:
        stage.mkdir(parents=True)
        template = engine.root / "empty-template"
        template.mkdir(exist_ok=True)
        run = lambda args, account=None: engine.command(stage, args, deadline, account)
        run(["init", "--bare", "--template=" + str(template), str(stage)])
        remote = "git@github.com:" + scope["owner"] + "/" + scope["repo"] + ".git"
        rows = advertised(run(["ls-remote", "--heads", remote], scope["account"]), separator="\t")
        hashed, size = hashlib.sha256(), 0
        if rows:
            run(["fetch", "--atomic", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head",
                 remote, "+refs/heads/*:refs/heads/*"], scope["account"])
            actual = advertised(run(["for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/"]))
            if actual != rows:
                raise policy.Refused("fetch advertised heads changed during transfer")
            for commit in {row["oid"] for row in rows}:
                if run(["cat-file", "-t", commit]).strip() != "commit":
                    raise policy.Refused("fetch advertised head is not a commit")
            run(["bundle", "create", "--version=2", str(bundle), *[row["ref"] for row in rows]])
            size = bundle.stat().st_size
            if not 0 < size <= MAX_BUNDLE:
                raise policy.Refused("fetch bundle size exceeded")
            with bundle.open("rb") as stream:
                while data := stream.read(CHUNK):
                    remaining(deadline)
                    hashed.update(data)
        info = {"kind": "start", "destination": scope["owner"] + "/" + scope["repo"],
                "workspace_id": scope["workspace_id"], "scope": scope_hash(scope), "ref_count": len(rows),
                "bytes": size, "sha256": hashed.hexdigest()}
        remaining(deadline)
        yield info, rows, bundle if rows else None
    finally:
        from .git import _writable
        try:
            if folder.exists():
                shutil.rmtree(folder, onexc=_writable)
        except OSError:
            pass  # A leftover stage must not replace the operation's recorded outcome.
