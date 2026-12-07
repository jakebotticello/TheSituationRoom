"""Run Git only on captured bundles in broker-owned clean bare staging."""
import os
import pathlib
import re
import secrets
import shutil
import stat
import subprocess
import tempfile
import time

from .policy import ABSENT, MAIN, Refused, oid, ref as policy_ref


MAX_BUNDLE = 512 * 1024 * 1024
CAPTURE_S = 60
GIT_S = 120
ATTEMPT_S = 300
MAX_OUTPUT = 64 * 1024
NONCE = re.compile(r"[0-9a-f]{32}")      # an attempt id, and so the name of its stage folder under staging


def _writable(function, path, error):
    """rmtree's onexc: Git writes its objects and packs read-only, which Windows will not unlink. Any other failure stands."""
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    function(path)


class CommandFailed(Refused):
    """Nonzero Git exit retains bounded stdout only for a scrubbed receipt parser."""
    def __init__(self, code, stdout):
        super().__init__("Git command exited nonzero; stderr withheld")
        self.code = code
        self.stdout = stdout[:MAX_OUTPUT]


def header(path, commit):
    with pathlib.Path(path).open("rb") as source:
        first = source.readline(64)
        advertised = source.readline(256)
        end = source.readline(256)
    if first != b"# v2 git bundle\n" or end != b"\n":
        raise Refused("bundle must be self-contained v2 with one export ref")
    if advertised != (oid(commit) + " refs/heads/broker-export\n").encode("ascii"):
        raise Refused("bundle export ref/OID mismatch or prerequisites present")


def environment(home):
    # Git/SSH variables from a chair or service launcher never reach the child.
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "PROGRAMDATA", "COMSPEC", "TEMP", "TMP") if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_SYSTEM=os.devnull, GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
    return env


def run(argv, *, cwd, env, timeout):
    # Temporary output files avoid an unbounded communicate() allocation.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        job = None
        try:
            if os.name == "nt":
                from .ipc import spawn
                import pywintypes
                try:
                    process, job = spawn(argv, cwd, env, stdout, stderr)
                except pywintypes.error:
                    raise Refused("Git process unavailable") from None
            else:
                process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                           stdout=stdout, stderr=stderr)
        except (OSError, ImportError):
            raise Refused("Git process unavailable") from None
        try:
            end = time.monotonic() + timeout
            while process.poll() is None:
                if stdout.tell() > MAX_OUTPUT or stderr.tell() > MAX_OUTPUT:
                    raise Refused("Git output limit exceeded")
                if time.monotonic() >= end:
                    raise Refused("Git bounded timeout; remote outcome may be unknown")
                time.sleep(0.02)
            if stdout.tell() > MAX_OUTPUT or stderr.tell() > MAX_OUTPUT:
                raise Refused("Git output limit exceeded")
            stdout.seek(0)
            output = stdout.read(MAX_OUTPUT).decode("utf-8", "replace")
            if process.returncode:
                raise CommandFailed(process.returncode, output)
            return output
        finally:
            if job is not None:
                job.Close()  # KILL_ON_JOB_CLOSE also reaps timed-out SSH grandchildren.
            elif process.poll() is None:
                process.kill()
            process.wait()
            if hasattr(process, "close"):
                process.close()


class Engine:
    def __init__(self, root, git, ssh, known_hosts, accounts, run=run, now=time.monotonic):
        self.root, self.git, self.ssh, self.known_hosts = map(pathlib.Path, (root, git, ssh, known_hosts))
        self.accounts, self.run, self.now = accounts, run, now
        for executable in (self.git, self.ssh):
            if not executable.is_absolute():
                raise Refused("Git/SSH executables must be absolute installed paths")

    def command(self, stage, args, deadline, account=None):
        left = deadline - self.now()
        if left <= 0:
            raise Refused("attempt bounded timeout")
        env = environment(self.root)
        hooks = self.root / "empty-hooks"
        hooks.mkdir(exist_ok=True)
        argv = [str(self.git), "--git-dir=" + str(stage), "-c", "core.hooksPath=" + str(hooks),
                "-c", "credential.helper=", "-c", "protocol.allow=never", "-c", "protocol.ssh.allow=always",
                "-c", "protocol.file.allow=never", "-c", "gc.auto=0"]
        if account is not None:
            key = self.accounts.get(account)
            if key is None:
                raise Refused("account credential not enrolled")
            # Quote only trusted broker-owned installation paths, not request content.
            ssh_args = [str(self.ssh), "-F", os.devnull, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                        "-o", "IdentityAgent=none", "-o", "StrictHostKeyChecking=yes",
                        "-o", "UserKnownHostsFile=" + str(self.known_hosts), "-i", str(key)]
            import shlex
            argv += ["-c", "core.sshCommand=" + " ".join(shlex.quote(a.replace("\\", "/")) for a in ssh_args)]
        return self.run(argv + args, cwd=self.root, env=env, timeout=min(GIT_S, left))

    def stage(self, captured, commit, attempt, deadline):
        stage = self.root / attempt / "repo.git"
        stage.mkdir()
        template = self.root / "empty-template"
        template.mkdir(exist_ok=True)
        self.command(stage, ["init", "--bare", "--template=" + str(template), str(stage)], deadline)
        header(captured, commit)
        self.command(stage, ["bundle", "verify", str(captured)], deadline)
        self.command(stage, ["bundle", "unbundle", str(captured)], deadline)
        if self.command(stage, ["cat-file", "-t", commit], deadline).strip() != "commit":
            raise Refused("commit_oid is not a commit")
        self.command(stage, ["fsck", "--strict", "--no-reflogs", "--no-dangling", commit], deadline)
        return stage

    def push(self, repo, commit, stage, check_session, dispatch, deadline=None, ref=MAIN, expect=None):
        """Fast-forward one captured commit to `ref`. Main with no expectation is the original observed-head push; anything with an
        expectation (and every other ref, which must carry one) is a compare-and-swap lease, never a bare or forced update."""
        ref = policy_ref(ref)
        if expect is not None and expect != ABSENT:
            oid(expect)
        if ref != MAIN and expect is None:
            raise Refused("a branch other than main needs an explicit expected head or absence")
        deadline = deadline or self.now() + ATTEMPT_S
        if expect is None:
            return self._push_main(repo, commit, stage, check_session, dispatch, deadline)
        return self._push_leased(repo, commit, stage, check_session, dispatch, deadline, ref, expect)

    def head(self, stage, remote, account, deadline, ref):
        """The remote's OID for exactly `ref`, or None when ls-remote answers and has no such ref (authoritative absence).
        A transport failure or a refusal raises, so it can never read as absent."""
        lines = self.command(stage, ["ls-remote", remote, ref], deadline, account).splitlines()
        found = [fields for fields in map(str.split, lines) if len(fields) == 2 and fields[1] == ref]
        if len(found) > 1:
            raise Refused("remote head answer ambiguous")
        return oid(found[0][0]) if found else None

    def remote_head(self, remote, account, ref, deadline):
        """head() for one ref with no attempt: a broker-owned bare stage made for this read alone and removed after it."""
        folder = self.root / "reads" / secrets.token_hex(8)
        stage = folder / "repo.git"
        try:
            stage.mkdir(parents=True)
            template = self.root / "empty-template"
            template.mkdir(exist_ok=True)
            self.command(stage, ["init", "--bare", "--template=" + str(template), str(stage)], deadline)
            return self.head(stage, remote, account, deadline, ref)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def sweep_reads(self):
        """Clear the read stages a crash left behind; nothing in reads/ outlives its read."""
        shutil.rmtree(self.root / "reads", ignore_errors=True)

    def stages(self):
        """The nonce-named children of staging. The shared folders and anything else there are not listed."""
        return [name for name in os.listdir(self.root) if NONCE.fullmatch(name)]

    def prune(self, attempt):
        """Remove one attempt's own stage, a plain directory named by its nonce directly under staging. Absent is done; any
        other name, or a file, link or reparse point at that name, is refused and left in place."""
        if not NONCE.fullmatch(attempt):
            raise Refused("stage name is not an attempt nonce")
        folder = self.root / attempt
        try:
            found = os.lstat(folder)
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(found.st_mode) or getattr(found, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise Refused("stage is not a plain directory")
        shutil.rmtree(folder, onexc=_writable)      # a junction inside is unlinked, never walked into

    def _push_leased(self, repo, commit, stage, check_session, dispatch, deadline, ref, expect):
        check_session()
        wanted = None if expect == ABSENT else expect
        before = self.head(stage, repo.remote, repo.account, deadline, ref)
        bound = dict(ref=ref, expect=expect)
        if before != wanted:
            return self._receipt(repo, stage, deadline, before, "rejected", "remote ref differs from the expected state before dispatch", **bound)
        if wanted is not None:
            # The bundle is self-contained, so an ancestor of the commit is present in the stage; a missing one cannot be an ancestor.
            try:
                self.command(stage, ["rev-parse", "--verify", "--quiet", wanted + "^{commit}"], deadline)
                self.command(stage, ["merge-base", "--is-ancestor", wanted, commit], deadline)
            except CommandFailed as error:
                if error.code != 1:
                    raise
                return self._receipt(repo, stage, deadline, before, "rejected", "non-fast-forward before dispatch", **bound)
        check_session()
        dispatch()
        # The remote rejects the update unless the ref is exactly `wanted` (empty: not yet existing), so a writer that moved it after the
        # read above loses; with the ancestry check the accepted update is a fast-forward or a creation.
        lease = f"--force-with-lease={ref}:{wanted or ''}"
        code, output = 0, ""
        try:
            output = self.command(stage, ["push", "--porcelain", "--no-follow-tags", lease, repo.remote, f"{commit}:{ref}"],
                                  deadline, repo.account)
        except CommandFailed as error:
            code, output = error.code, error.stdout
        except Refused:
            return self._receipt(repo, stage, deadline, before, "unknown", "push transport/timeout; no authoritative receipt", **bound)
        lines = [line.split("\t", 2) for line in output.splitlines() if "\t" in line]
        parsed, status, reason = None, "unknown", "push lacks one authoritative receipt for the ref"
        if len(lines) == 1 and len(lines[0]) == 3 and lines[0][1] == f"{commit}:{ref}":
            flag, _, summary = lines[0]
            if flag == "!" and summary.startswith(("[rejected]", "[remote rejected]")):
                status, reason, kind = "rejected", "GitHub ref update rejected", "rejected"
            elif code == 0 and flag == "*" and wanted is None:
                status, reason, kind = "accepted", "GitHub branch created", "created"
            elif code == 0 and flag == " " and wanted is not None:
                status, reason, kind = "accepted", "GitHub nonforce fast-forward receipt", "accepted"
            elif code == 0 and flag == "=" and wanted is not None:
                status, reason, kind = "up-to-date", "GitHub nonforce receipt", "up-to-date"
            if status != "unknown":
                parsed = {"flag": flag, "source": commit, "ref": ref, "classification": kind}
        return self._receipt(repo, stage, deadline, before, status, reason, porcelain=parsed, **bound)

    def _push_main(self, repo, commit, stage, check_session, dispatch, deadline):
        check_session()
        try:
            self.command(stage, ["fetch", "--no-tags", repo.remote, "refs/heads/main:refs/heads/observed"], deadline, repo.account)
        except CommandFailed:
            # A fresh empty remote has no main to fetch. Only an authoritative ls-remote absence makes this a creation under the empty
            # lease; a head that exists, or a read that fails, keeps the refusal (the original error, or the read's own).
            if self.head(stage, repo.remote, repo.account, deadline, MAIN) is not None:
                raise
            return self._push_leased(repo, commit, stage, check_session, dispatch, deadline, MAIN, ABSENT)
        before = self.command(stage, ["rev-parse", "refs/heads/observed"], deadline).strip()
        oid(before)
        try:
            self.command(stage, ["merge-base", "--is-ancestor", before, commit], deadline)
        except CommandFailed as error:
            if error.code != 1:
                raise
            return self._receipt(repo, stage, deadline, before, "rejected", "non-fast-forward before dispatch")
        check_session()
        dispatch()
        code, output = 0, ""
        try:
            output = self.command(stage, ["push", "--porcelain", "--no-follow-tags", repo.remote,
                                          commit + ":refs/heads/main"], deadline, repo.account)
        except CommandFailed as error:
            code, output = error.code, error.stdout
        except Refused:
            return self._receipt(repo, stage, deadline, before, "unknown", "push transport/timeout; no authoritative receipt")
        lines = [line.split("\t", 2) for line in output.splitlines() if "\t" in line]
        parsed = None
        status, reason = "unknown", "push lacks one authoritative main receipt"
        if len(lines) == 1 and len(lines[0]) == 3 and lines[0][1] == commit + ":refs/heads/main":
            flag, _, summary = lines[0]
            if flag == "!" and summary.startswith(("[rejected]", "[remote rejected]")):
                status, reason = "rejected", "GitHub main update rejected"
            elif code == 0 and flag in (" ", "="):
                status = "accepted" if flag == " " else "up-to-date"
                reason = "GitHub nonforce main receipt"
            if status != "unknown":
                parsed = {"flag": flag, "source": commit, "ref": "refs/heads/main", "classification": status}
        return self._receipt(repo, stage, deadline, before, status, reason, porcelain=parsed)

    def _receipt(self, repo, stage, deadline, before, status, reason, ref=MAIN, **metadata):
        try:
            after = self.head(stage, repo.remote, repo.account, deadline, ref)
            readback = "observed" if after else "absent"
        except Refused:
            after, readback = None, "unavailable"
        return {"status": status, "reason": reason, "ref": ref, "before_oid": before, "after_oid": after,
                "readback": readback, **metadata}
