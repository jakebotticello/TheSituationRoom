"""python tools/codeboard_build.py: build the Code Map's page bundle and semantic worker from codeboard/ and stamp each
built folder with the tree it was built from and the blob id of every file in it. The one writer of web/codeboard/assets,
codeboard-runtime/semantic and their stamps (orch note 1310568); room.install leaves out a folder its stamp does not
prove. codeboard/ must be committed first, because the stamps name HEAD's tree."""
import pathlib
import shutil
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from room import install  # noqa: E402


def git(*args, feed=None):
    return subprocess.run(["git", "-C", str(REPO), *args], input=feed, capture_output=True, text=True,
                          encoding="utf-8", check=True).stdout.strip()


def stamp(folder, tree):
    top = REPO / folder
    names = [path.relative_to(top).as_posix() for path in top.rglob("*") if path.is_file()]
    names = sorted(name for name in names if name != install.STAMP_NAME)
    ids = git("hash-object", "--no-filters", "--stdin-paths", feed="".join(f"{folder}/{name}\n" for name in names)).split()
    text = install.stamp_text(tree, dict(zip(names, ids, strict=True)))
    (top / install.STAMP_NAME).write_text(text, encoding="utf-8", newline="\n")
    return len(names)


def main():
    changed = git("status", "--porcelain", "--untracked-files=all", "--", "codeboard")
    if changed:
        print(f"codeboard_build: codeboard/ has uncommitted changes; nothing built:\n{changed}", file=sys.stderr)
        return 1
    tree = git("rev-parse", "HEAD:codeboard")
    npm = shutil.which("npm")
    if not npm:
        print("codeboard_build: npm is not on PATH; nothing built", file=sys.stderr)
        return 1
    built = subprocess.run([npm, "--prefix", str(REPO / "codeboard"), "run", "build"], check=False)
    if built.returncode:
        print(f"codeboard_build: the build exited {built.returncode}; no stamp written", file=sys.stderr)
        return built.returncode
    for folder in install.BUILT:
        print(f"codeboard_build: {folder}: {stamp(folder, tree)} files built from codeboard tree {tree}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
