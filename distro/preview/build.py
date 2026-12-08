"""distro.preview.build: the recipe that turns this clone into the root `Setup.exe`, and the checks on what Setup fetches.

    python -m distro.preview.build check [--download]
    python -m distro.preview.build lock
    python -m distro.preview.build build --iscc <ISCC.exe> [--out <folder, default the repo root>] [--record <file>]

check     release_inputs.ini is well formed; every pinned wheel that lives in the repo is there with its digest. --download also fetches every
          pinned URL and compares the bytes with the pin (the release gate: the one step that uses the network).
lock      rewrites the [wheels] block of release_inputs.ini: the closure of requirements.txt and frame/requirements.txt for Windows x64 /
          Python 3.13, each wheel with the URL and sha256 pip resolved. A package that publishes no wheel gets one built once into
          distro/preview/wheels/ and pinned by path. The other sections are kept as they are.
build     check, then compile launcher/TSaR.cs and installer.iss with the pinned Inno Setup into <out>\\Setup.exe, which carries only the setup
          envelope: the launcher, its icon and the uninstall script. Python, Git, WebView2, the wheels and the Code Map runtime are fetched by
          Setup on the friend's machine against the pins, and the source is the clone Setup.exe sits in. Setup.exe must stay strictly below
          104,857,600 bytes (GitHub's limit). It refuses by name at the first thing that is not what is pinned.
It signs and publishes nothing: signing and pushing are the Desk's and the owner's.
"""
import argparse
import configparser
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[1]
INI = HERE / "release_inputs.ini"
WHEELS = HERE / "wheels"
ICON = HERE / "tsar.ico"
CSC = pathlib.Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
INSTALLER = "Setup.exe"
LIMIT = 104_857_600
EXES = ("python", "git", "webview2", "inno")
SDIST_ONLY = {"proxy_tools": "0.1.0"}                 # published without a wheel; built once, tracked, pinned by path
TARGET = ["--platform", "win_amd64", "--python-version", "3.13", "--implementation", "cp", "--abi", "cp313"]
HEADER = ("; Every external byte Setup.exe fetches, pinned. Setup reads this file from the friend's clone at run time; build.py `check` validates it\n"
          "; and `lock` rewrites the [wheels] and w<N> sections from the requirements files (the other sections are kept as they are).\n"
          "; sha256 is of the downloaded bytes, never a page's claim. A pull that changes a pin is a release: Setup.exe is rebuilt and committed with it.\n"
          "; Python 3.13.14 is the patch frame/requirements.txt was proven on; newer 3.13 patches are not claimed as tested (orch 1374861).\n\n")
SHA = re.compile(r"[0-9a-f]{64}")


class Refused(Exception):
    pass


def sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(argv, **kwargs):
    done = subprocess.run([str(part) for part in argv], capture_output=True, text=True, check=False, **kwargs)
    if done.returncode:
        raise Refused(f"{pathlib.Path(str(argv[0])).name} failed (exit {done.returncode}): {(done.stdout + done.stderr).strip()[-600:]}")
    return done.stdout


def read_inputs(path=INI):
    parser = configparser.ConfigParser(interpolation=None)
    if not parser.read(path, encoding="utf-8"):
        raise Refused(f"{path} is missing")
    return parser


def collect_pins(parser, ini_name):
    """-> [(section, {key: value})]: the four tools, then w1..wN as [wheels] count says; Refused when a section is missing or stray."""
    pins = []
    for name in EXES:
        if not parser.has_section(name):
            raise Refused(f"[{name}] is missing from {ini_name}")
        pins.append((name, dict(parser[name])))
    count = parser.get("wheels", "count", fallback=None)
    if count is None or not count.isdigit():
        raise Refused("[wheels] count is missing or not a number")
    for number in range(1, int(count) + 1):
        if not parser.has_section(f"w{number}"):
            raise Refused(f"[w{number}] is missing though [wheels] count is {count}")
        pins.append((f"w{number}", dict(parser[f"w{number}"])))
    if len(parser.sections()) != len(pins) + 1:
        raise Refused(f"{ini_name} has a section that is neither a pinned input nor w1..w{count}")
    return pins


def check_pin(name, pin, files, repo, download, open_url):
    """Refused naming the section when one pin is malformed; `files` collects file names so a repeat is caught."""
    for key in ("file", "sha256"):
        if not pin.get(key):
            raise Refused(f"[{name}] has no {key}")
    if not SHA.fullmatch(pin["sha256"]) or pathlib.PureWindowsPath(pin["file"]).name != pin["file"] or pin["file"] in files:
        raise Refused(f"[{name}] has a bad or repeated file name, or a sha256 that is not 64 lowercase hex digits")
    files.add(pin["file"])
    if name.startswith("w") and (("url" in pin) == ("path" in pin)):
        raise Refused(f"[{name}] needs exactly one of url and path")
    if "path" in pin:
        path = repo / pin["path"]
        if not path.is_file() or sha256(path) != pin["sha256"]:
            raise Refused(f"[{name}] path {pin['path']} is missing or is not the pinned bytes")
    elif not pin.get("url", "").startswith("https://"):
        raise Refused(f"[{name}] url must be https")
    elif download:
        with open_url(pin["url"], timeout=120) as stream:
            actual = hashlib.sha256(stream.read()).hexdigest()
        if actual != pin["sha256"]:
            raise Refused(f"[{name}] {pin['url']} is {actual}, pinned {pin['sha256']}")


def check(repo=REPO, ini=INI, download=False, open_url=urllib.request.urlopen):
    """-> the parsed inputs, or Refused naming the section and key that is wrong. Wheels with a path are read from the repo and digested."""
    parser = read_inputs(ini)
    files = set()
    for name, pin in collect_pins(parser, ini.name):
        check_pin(name, pin, files, repo, download, open_url)
    return parser


def lock_entries(report, repo=REPO):
    """-> [(file, {url|path, sha256})] from a pip --report: a file: URL becomes a repo-relative path."""
    out = []
    for item in report["install"]:
        info = item["download_info"]
        url = info["url"]
        parsed = urllib.parse.urlparse(url)
        name = pathlib.PurePosixPath(urllib.parse.unquote(parsed.path)).name
        if parsed.scheme == "file":
            path = pathlib.Path(urllib.request.url2pathname(parsed.path))
            out.append((name, {"path": path.resolve().relative_to(repo.resolve()).as_posix(), "sha256": sha256(path)}))
        else:
            out.append((name, {"url": url, "sha256": info["archive_info"]["hashes"]["sha256"]}))
    return sorted(out)


def lock(repo=REPO, ini=INI):
    parser = read_inputs(ini)
    WHEELS.mkdir(exist_ok=True)
    for package, version in SDIST_ONLY.items():
        if not list(WHEELS.glob(f"{package}-{version}-*.whl")):
            run([sys.executable, "-m", "pip", "wheel", "--quiet", "--disable-pip-version-check", "--no-deps", "-w", WHEELS, f"{package}=={version}"])
    with tempfile.TemporaryDirectory() as work:
        report_path = pathlib.Path(work) / "report.json"
        args = [part for path in (repo / "requirements.txt", repo / "frame" / "requirements.txt") for part in ("-r", path)]
        run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--dry-run", "--ignore-installed",
             "--only-binary=:all:", "--target", pathlib.Path(work) / "t", "--find-links", WHEELS, "--report", report_path, *TARGET, *args])
        entries = lock_entries(json.loads(report_path.read_text(encoding="utf-8")), repo)
    for section in [name for name in parser.sections() if name == "wheels" or re.fullmatch(r"w\d+", name)]:
        parser.remove_section(section)
    parser.add_section("wheels")
    parser.set("wheels", "count", str(len(entries)))
    for number, (name, pin) in enumerate(entries, 1):
        parser.add_section(f"w{number}")
        parser.set(f"w{number}", "file", name)
        for key, value in pin.items():
            parser.set(f"w{number}", key, value)
    with open(ini, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(HEADER)
        parser.write(stream, space_around_delimiters=False)
    check(repo, ini)
    return len(entries)


def build(iscc, out, repo=REPO, record=None):
    check(repo)
    out = pathlib.Path(out)
    if not ICON.is_file():
        raise Refused(f"{ICON} is missing")
    head = run(["git", "-C", repo, "rev-parse", "--short=12", "HEAD"]).strip()
    with tempfile.TemporaryDirectory() as work:
        stage = pathlib.Path(work)
        exe = stage / "TSaR.exe"
        run([CSC, "/nologo", "/target:winexe", f"/out:{exe}", f"/win32icon:{ICON}", "/reference:System.Web.Extensions.dll",
             "/reference:System.Windows.Forms.dll", repo / "launcher" / "TSaR.cs"])
        run([iscc, f"/DStage={stage}", f"/DVersion={head}", f"/DOutDir={out}", f"/DIcon={ICON}", f"/DUninstall={HERE / 'uninstall_tasks.ps1'}",
             HERE / "installer.iss"])
        built = out / INSTALLER
        size = built.stat().st_size
        if size >= LIMIT:
            raise Refused(f"{built} is {size} bytes; the limit is strictly below {LIMIT}")
        info = {"installer": INSTALLER, "bytes": size, "sha256": sha256(built), "repo_head": head, "launcher_sha256": sha256(exe),
                "icon_sha256": sha256(ICON), "iscc_sha256": sha256(iscc), "installer_iss_sha256": sha256(HERE / "installer.iss"),
                "uninstall_tasks_ps1_sha256": sha256(HERE / "uninstall_tasks.ps1"), "release_inputs_sha256": sha256(INI)}
    if record:
        pathlib.Path(record).write_text(json.dumps(info, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return info


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check").add_argument("--download", action="store_true")
    sub.add_parser("lock")
    build_cmd = sub.add_parser("build")
    build_cmd.add_argument("--iscc", required=True)
    build_cmd.add_argument("--out", default=str(REPO))
    build_cmd.add_argument("--record")
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            check(download=args.download)
            print("release_inputs.ini ok" + (" (every pinned URL matched its digest)" if args.download else ""))
        elif args.command == "lock":
            print(f"locked {lock()} wheels")
        else:
            print(json.dumps(build(args.iscc, args.out, record=args.record), indent=2, sort_keys=True))
    except Refused as exc:
        print(f"build refused: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
