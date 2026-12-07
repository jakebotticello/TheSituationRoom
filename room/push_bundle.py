"""Own-user bundle producer for a broker push. No network, GitHub key or service impersonation.

`produce` is the Desk's producer (tools/push_bundle.py wraps it for a hand run); `build` is what the push tool calls so a
chair's one push call makes its own bundle, with a failure that names a reason and never a path or an exception's text."""
import os
import pathlib
import secrets
import shutil
import tempfile
import time

from pushbroker import git, policy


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
