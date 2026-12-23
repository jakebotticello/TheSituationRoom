"""Import a broker fetch bundle locally; no network command or remote configuration."""
import os
import pathlib
import shutil
import subprocess
import tempfile

from pushbroker import fetch, git, ipc, policy


class Ambiguous(policy.Refused):
    """Tracking refs may have moved; never replay the operation."""

    def __init__(self, reason, summary):
        super().__init__(reason)
        self.summary = {**summary, "import_status": "unconfirmed", "exit": None}


def command(repo, home, args, deadline, feed=None, missing=False):
    executable = shutil.which("git")
    if not executable:
        raise policy.Refused("fetch import Git unavailable")
    env = git.environment(home)
    env["GIT_NO_LAZY_FETCH"] = "1"
    argv = [executable, "-C", str(repo), "-c", "core.hooksPath=" + str(home / "no-hooks"),
            "-c", "core.fsmonitor=false", "-c", "protocol.allow=never", "-c", "gc.auto=0", *args]
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr, tempfile.TemporaryFile() as stdin:
        if feed is not None:
            stdin.write(feed.encode("utf-8"))
            stdin.seek(0)
        try:
            done = subprocess.run(argv, env=env, stdin=stdin, stdout=stdout, stderr=stderr,
                                  timeout=fetch.remaining(deadline), check=False)
        except subprocess.TimeoutExpired:
            raise policy.Refused("fetch import total deadline expired") from None
        except OSError:
            raise policy.Refused("fetch import Git unavailable") from None
        if done.returncode:
            if missing and done.returncode == 1:
                return None
            raise policy.Refused("fetch local Git command refused; output withheld")
        if stdout.tell() > 1024 * 1024:
            raise policy.Refused("fetch local Git output exceeded")
        stdout.seek(0)
        try:
            return stdout.read().decode("utf-8", "strict").strip()
        except UnicodeError:
            raise policy.Refused("fetch local Git output invalid") from None


def tracking(ref):
    return "refs/remotes/origin/" + fetch.head(ref)[len("refs/heads/"):]


def import_bundle(client, repo, receipt_id, deadline):
    repo = pathlib.Path(repo)
    workspace_id = list(ipc.directory_identity(repo))
    scratch = repo / "_scratch"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="steward-fetch-", dir=scratch, ignore_cleanup_errors=True) as temporary:
        home = pathlib.Path(temporary)
        bundle = home / "remote.bundle"
        info, rows = client.fetch(bundle, workspace_id, receipt_id, deadline)
        client.fetch_check(info, receipt_id, deadline)
        if list(ipc.directory_identity(repo)) != workspace_id:
            raise policy.Refused("fetch import workspace identity changed")
        run = lambda args, **kw: command(repo, home, args, deadline, **kw)
        top = run(["rev-parse", "--show-toplevel"])
        if os.path.normcase(os.path.realpath(top)) != os.path.normcase(os.path.realpath(repo)):
            raise policy.Refused("fetch import repo does not match registered workspace")
        expected = fetch.heads(rows)
        summary = {"destination": info["destination"], "ref_count": len(rows), "import_status": "verified", "exit": 0}
        before = {}
        for row in rows:
            ref = tracking(row["ref"])
            if run(["symbolic-ref", "--quiet", ref], missing=True) is not None:
                raise policy.Refused("fetch refuses symbolic tracking destination " + ref)
            old = run(["rev-parse", "--verify", "--quiet", ref], missing=True)
            before[ref] = policy.oid(old) if old is not None else "0" * 40
        if rows:
            run(["bundle", "verify", str(bundle)])
            actual = fetch.advertised(run(["bundle", "unbundle", str(bundle)]))
            if fetch.heads(actual) != expected:
                raise policy.Refused("fetch bundle manifest mismatch; no tracking refs updated")
            for oid in set(expected.values()):
                if run(["cat-file", "-t", oid]) != "commit":
                    raise policy.Refused("fetch head is not a commit; no tracking refs updated")
            # The argv flag covers every update, including symrefs installed after preflight.
            feed = "start\n"
            for row in rows:
                ref = tracking(row["ref"])
                feed += "update " + ref + " " + row["oid"] + " " + before[ref] + "\n"
            feed += "prepare\ncommit\n"
            try:
                run(["update-ref", "--no-deref", "--stdin"], feed=feed)
            except policy.Refused:
                raise Ambiguous("fetch tracking update not confirmed; refs may have moved; never replay", summary) from None
            try:
                for row in rows:
                    ref = tracking(row["ref"])
                    if run(["symbolic-ref", "--quiet", ref], missing=True) is not None or run(["rev-parse", "--verify", "--quiet", ref]) != row["oid"]:
                        raise policy.Refused("readback")
                fetch.remaining(deadline)
            except policy.Refused:
                raise Ambiguous("fetch tracking ref readback unconfirmed; never replay", summary) from None
        else:
            fetch.remaining(deadline)
        return summary
