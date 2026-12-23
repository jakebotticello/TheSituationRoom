"""Own-user bundle producer for a broker push. No network, GitHub key or service impersonation.

`produce` is the Desk's producer (tools/push_bundle.py wraps it for a hand run); `build` is what the push tool calls so a
chair's one push call makes its own bundle, with a failure that names a reason and never a path or an exception's text."""
import os
import pathlib
import secrets
import shutil
import stat
import tempfile
import time

from pushbroker import git, policy


BUNDLES_KEPT = 3
BUNDLE_AGE_S = 24 * 60 * 60


def _plain_directory(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _bundles(folder):
    rows = []
    for path in folder.iterdir():
        if path.suffix != ".bundle" or not policy.OID.fullmatch(path.stem):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            rows.append((path, info))
    return sorted(rows, key=lambda row: (row[1].st_mtime_ns, row[0].name), reverse=True)


def _signature(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_size, getattr(info, "st_file_attributes", 0)


def prune(workspace, *, now=time.time):
    """Own-user cache cleanup: keep the newest three and everything younger than a day. Re-enumerate sizes for the receipt.

    A replacement after the final lstat can still lose a fresh cache file; a later push rebuilds it from Git."""
    workspace = pathlib.Path(workspace)
    if not workspace.is_absolute() or ".." in workspace.parts:
        raise policy.Refused("bundle retention needs an absolute workspace")
    root = workspace / "_scratch" / "push-bundles"
    directories = (workspace, root.parent, root)
    if not all(_plain_directory(path) for path in directories):
        return []
    cutoff = int((now() - BUNDLE_AGE_S) * 1_000_000_000)
    reports = []
    for folder in sorted(root.iterdir()):
        try:
            repo = policy.destination("x", folder.name)[1]
        except policy.Refused:
            continue
        if repo != folder.name:
            continue
        report = dict(repo=repo, before_count=None, before_bytes=None, after_count=None, after_bytes=None,
                      removed=0, failed=0, changed=0, bytes_change=None, error=None)
        try:
            if not _plain_directory(folder):
                continue
            before = _bundles(folder)
            report.update(before_count=len(before), before_bytes=sum(info.st_size for _, info in before))
            for path, info in before[BUNDLES_KEPT:]:
                if info.st_mtime_ns >= cutoff:
                    continue
                if not all(_plain_directory(directory) for directory in (*directories, folder)):
                    raise OSError("bundle folder changed")
                try:
                    current = path.lstat()
                    if _signature(current) != _signature(info):
                        report["changed"] += 1
                        continue
                    path.unlink()
                    report["removed"] += 1
                except FileNotFoundError:
                    report["changed"] += 1
                except OSError:
                    report["failed"] += 1
            if not all(_plain_directory(directory) for directory in (*directories, folder)):
                raise OSError("bundle folder changed")
            after = _bundles(folder)
            report.update(after_count=len(after), after_bytes=sum(info.st_size for _, info in after))
            report["bytes_change"] = report["before_bytes"] - report["after_bytes"]
        except OSError:
            report["error"] = "bundle measurement unavailable; cleanup unverified"
        reports.append(report)
    return reports


def object_directory(workspace):
    dot = workspace / ".git"
    if dot.is_file():
        text = dot.read_text(encoding="utf-8").strip()
        if not text.startswith("gitdir: "):
            raise policy.Refused("worktree gitdir malformed")
        dot = (workspace / text[8:]).resolve()
    common = dot / "commondir"
    if common.is_file():
        dot = (dot / common.read_text(encoding="utf-8").strip()).resolve()
    objects = dot / "objects"
    if not objects.is_dir():
        raise policy.Refused("source object directory unavailable")
    if (objects / "info" / "alternates").exists() or (dot / "shallow").exists() or (dot / "info" / "grafts").exists():
        raise policy.Refused("source alternates, shallow or grafts unsupported")
    return objects


def produce(workspace, repo, commit_oid, executable, *, run=git.run):
    """The bundle folder is the repo name the broker derives from the claimed owner/repo (one destination per room)."""
    workspace, executable = pathlib.Path(workspace), pathlib.Path(executable)
    repo = policy.destination("x", repo)[1]
    policy.oid(commit_oid)
    if not workspace.is_absolute() or not executable.is_absolute():
        raise policy.Refused("producer needs absolute workspace and Git executable")
    objects = object_directory(workspace)
    inbox = workspace / "_scratch" / "push-bundles" / repo
    inbox.mkdir(parents=True, exist_ok=True)
    partial = inbox / (secrets.token_hex(16) + ".partial")
    target = inbox / (commit_oid + ".bundle")
    with tempfile.TemporaryDirectory(prefix="tsar-push-producer-") as tmp:
        home = pathlib.Path(tmp)
        stage, hooks, template = home / "repo.git", home / "hooks", home / "template"
        hooks.mkdir()
        template.mkdir()
        env = git.environment(home)
        env["GIT_OBJECT_DIRECTORY"] = str(objects)
        deadline = time.monotonic() + git.ATTEMPT_S
        def command(args):
            left = deadline - time.monotonic()
            if left <= 0:
                raise policy.Refused("bundle producer timeout")
            return run([str(executable), "--git-dir=" + str(stage), "-c", "core.hooksPath=" + str(hooks),
                        "-c", "credential.helper=", "-c", "protocol.allow=never", "-c", "gc.auto=0"] + args,
                       cwd=home, env=env, timeout=min(git.GIT_S, left))
        try:
            command(["init", "--bare", "--template=" + str(template), str(stage)])
            if command(["cat-file", "-t", commit_oid]).strip() != "commit":
                raise policy.Refused("producer OID is not a commit")
            command(["update-ref", "refs/heads/broker-export", commit_oid])
            command(["bundle", "create", "--version=2", str(partial), "refs/heads/broker-export"])
            git.header(partial, commit_oid)
            command(["bundle", "verify", str(partial)])
            if partial.stat().st_size > git.MAX_BUNDLE:
                raise policy.Refused("bundle size limit exceeded")
            os.replace(partial, target)
        finally:
            partial.unlink(missing_ok=True)
    return target


def build(workspace, repo, commit_oid, *, produce=produce):
    """The push tool's call: Git from PATH as an absolute path. A producer refusal passes its own fixed text; any other
    failure is the fixed 'producer failed', so no path or exception message reaches a chair or the log."""
    executable = shutil.which("git")
    if executable is None:
        raise policy.Refused("push bundle not produced: git unavailable")
    try:
        return produce(workspace, repo, commit_oid, pathlib.Path(executable).resolve())
    except policy.Refused as error:
        raise policy.Refused("push bundle not produced: " + str(error)) from None
    except Exception:
        raise policy.Refused("push bundle not produced: producer failed") from None
