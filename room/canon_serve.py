"""The product's canon server, read half (orch#53, P21-35 S1): the legacy librarian's canon-serving tools as product code.

    fetch, tree, allow, canon, spec, handoff, universal, now, version

The target is the legacy librarian's OUTPUT, byte for byte (the parity harness, tests/test_canon_serve.py, runs both on one fixture
tree); the code is not its code. Seams: the group config is the product's own, %LOCALAPPDATA%\\TSaR\\machine\\
canon_sources.json, same schema, so canon CONTENT stays in its source folders and nothing here reads any other tool's config.
`boot`, `anchor`, `declare`, `undeclare` and `pairs` need the session store (S2/S5) and are not here; every tool calls
`_stamp`, a no-op until S2 installs the session stamp through STAMP.
"""
import difflib
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import machine_config, registry, tzcheck

MACHINE = registry.machine_path().parent
CONFIG, LOG, FLOOR = MACHINE / "canon_sources.json", MACHINE / "canon_serve.log", MACHINE / "canon_floor.json"
FILER_HEARTBEAT = None        # P49-13: the old Filer's liveness file. No default: unset, _heartbeat() answers (None, None)
STAMP = [lambda tool: None]                 # the session store's stamp (canon_sessions); fails the call loudly
DECL_STAMP = [lambda tool: None]            # the declaration store's stamp (canon_decls), run after STAMP; boot catches its errors
__version__ = "S1"

UNIVERSAL = "universal"
MANIFEST_NAME = ".canon-manifest.json"
MANIFEST_EXTS = [".md", ".py", ".ps1", ".ahk", ".json", ".yaml", ".bat", ".txt", ".js", ".mjs", ".jsx",
                 ".astro", ".ts", ".tsx", ".css", ".pdf"]
HARD_SKIP = {"node_modules", "__pycache__", ".git", ".hg", ".svn", "dist", "_scratch", "trash"}
TIER2 = ("unmanifested", "archived")
TREE_COLLAPSE = {"history", "prior-art", "astrosynapses", "inspect-later", "reviews", "scripts", "tasks", "client", "server",
                 "docs", "jc-reports", "code-audit_S15", "build-specs"}
PART_DEFAULT, PART_FLOOR = 40000, 2000
CAP_BYTES = 20480
FRONT_TYPES = {"canon", "spec", "handoff", "changelog", "measurement", "contract", "reference", "relay", "code", "boot",
               "index", "review"}
PICKUP_TYPES, PICKUP_NAMES, PICKUP_DIRS = {"boot", "contract", "handoff", "index"}, {"BOOT.md", "CONTEXT.md", "CLAUDE.md", "AGENTS.md"}, {"foundation", "handoffs"}
# key material by extension, the .env family, extensionless private keys, and secret/credential(s)/backup|recovery codes as a token
SECRET = re.compile(r"(?:^|/)([^/]*\.env(?:\.[^/]*)?|[^/]*\.envrc|[^/]*\.(?:pem|key|p12|pfx|pkcs12|asc|ppk)|id_(?:rsa|dsa|ecdsa|ed25519)(?:_[^/]*)?"
                    r"|.*(?:^|[^a-z0-9])(?:secret|secrets|backup[_-]codes?|recovery[_-]codes?|credential|credentials)(?:[^a-z0-9]|$).*)$", re.I)
ATX = re.compile(r"^(#{1,6})\s+(.*)$")
_cache = {"mtime": None, "data": None}
_part1 = {}
_warned = []


def _stamp(tool):
    STAMP[0](tool)
    DECL_STAMP[0](tool)


def _log(msg):
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()}  {msg}\n")
    except OSError:
        pass


def _sources():
    """The group config, re-read when the file's mtime moves; a bad file fails the next call loud."""
    try:
        mtime = CONFIG.stat().st_mtime
    except OSError as e:
        raise FileNotFoundError(f"canon_sources.json not readable at {CONFIG}: {e}")
    if _cache["mtime"] != mtime:
        _cache.update(mtime=mtime, data=json.loads(CONFIG.read_text(encoding="utf-8")))
        _log(f"config (re)loaded — {len(_cache['data'])} groups: {', '.join(_cache['data'])}")
    return _cache["data"]


def _group(name):
    return _sources().get(name)


def _groups():
    return {k: v for k, v in _sources().items() if isinstance(v, dict) and "root" in v}


def _bases(name):
    g = _group(name)
    return None if g is None else [Path(g["root"]) if d == "." else Path(g["root"]) / d for d in g.get("serve_dirs", [])]


def _ignored(name):
    return [Path(_group(name)["root"]) / d for d in _group(name).get("ignore_dirs", [])]


def _within(child, parent):
    try:
        return child.resolve().is_relative_to(parent.resolve())
    except (OSError, ValueError):
        return False


def _is_secret(rel):
    return bool(SECRET.search(rel.replace("\\", "/")))


def _secret_listed(p, base):
    """Whether a file found by listing `base` is secret-class by its name OR by where it resolves (a planted link or alias): the same
    check a direct read gets. A target inside `base` is judged by its path under it; one that leaves `base` by its whole resolved path.
    Unresolvable fails closed."""
    try:
        resolved, root = p.resolve(), base.resolve()
    except (OSError, ValueError):
        return True
    rel = resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else resolved.as_posix()
    return _is_secret(p.name) or _is_secret(rel)


def _ignore_files(g):
    return {f.replace("\\", "/").strip() for f in (g.get("ignore_files") or [])}


def _refusal(name, path):
    """Why `path` is not served, or None when it is. Secret first, then scope, then the prune rules."""
    g = _group(name)
    if g is None:
        return "unknown group"
    try:
        resolved = path.resolve()
    except (OSError, ValueError):
        return "unreadable path"
    if not any(_within(path, b) for b in _bases(name) or []):
        return "outside served roots"
    try:
        rel = resolved.relative_to(Path(g["root"]).resolve()).as_posix()
    except (OSError, ValueError, KeyError):
        rel = path.name
    if _is_secret(rel):
        return "secret-class (guard §2.1)"
    if any(_within(path, i) for i in _ignored(name)):
        return "ignored folder (ignore_dirs)"
    bare = {d for d in (g.get("ignore_dirs") or []) if "/" not in d and "\\" not in d}
    if set(Path(rel).parts[:-1]) & bare:
        return "ignored folder (ignore_dirs, nested)"
    if set(Path(rel).parts) & HARD_SKIP:
        return "machine dir (node_modules/.git/…)"
    if path.name in _ignore_files(g) or rel in _ignore_files(g):
        return "ignore_files (literal)"
    return None


def _is_served(name, path):
    return _refusal(name, path) is None


def _prune(name):
    """(directory names never walked, resolved ignored roots): bare ignore_dirs prune at any depth."""
    bare = {d for d in (_group(name).get("ignore_dirs") or []) if "/" not in d and "\\" not in d}
    roots = []
    for i in _ignored(name):
        try:
            roots.append(i.resolve())
        except (OSError, ValueError):
            pass
    return HARD_SKIP | bare, roots


def _keep_dir(dirname, parent, skip, ignored):
    if dirname in skip:
        return False
    if ignored:
        try:
            sub = (parent / dirname).resolve()
        except (OSError, ValueError):
            return False
        return not any(sub.is_relative_to(i) for i in ignored)
    return True


def _walk(name):
    """[(posix path relative to the root, Path)] of every served file, sorted: the one definition of "served" for walks."""
    g = _group(name)
    if g is None:
        return []
    root, ignore = Path(g["root"]), _ignore_files(g)
    served = []
    for b in _bases(name):
        try:
            served.append(b.resolve())
        except (OSError, ValueError):
            pass
    skip, ignored = _prune(name)
    found = {}
    for base in _bases(name):
        if not base.is_dir() or base.name in HARD_SKIP:
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            here = Path(dirpath)
            dirnames[:] = [d for d in dirnames if _keep_dir(d, here, skip, ignored)]
            for fn in filenames:
                if fn == MANIFEST_NAME or fn in ignore:
                    continue
                p = here / fn
                try:
                    real = p.resolve()
                except (OSError, ValueError):
                    continue
                rel = p.relative_to(root).as_posix()
                if (any(real.is_relative_to(s) for s in served) and not any(real.is_relative_to(i) for i in ignored)
                        and rel not in ignore and not _is_secret(rel)):
                    found.setdefault(rel, p)
    return sorted(found.items())


def _exts(g):
    return {e.lower() for e in (g.get("manifest_exts") or MANIFEST_EXTS)}


def _hash(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _archive_dirs(g):
    return [d + "/" for d in (str(d).replace("\\", "/").strip().strip("/") for d in (g.get("archive_dirs") or [])) if d]


def _manifest(name):
    """The parsed manifest, or None when absent, unreadable or corrupt (a derived cache; the tree renders from disk)."""
    try:
        return json.loads((Path(_group(name)["root"]) / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None


def _minutes_since(stamp):
    if not stamp or stamp == "unknown":
        return None
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - (t if t.tzinfo else t.replace(tzinfo=timezone.utc))).total_seconds() / 60.0
    except (ValueError, TypeError):
        return None


def _heartbeat():
    """(age in minutes, pid) of the Filer's liveness file, or (None, None)."""
    if FILER_HEARTBEAT is None:
        return None, None
    try:
        d = json.loads(FILER_HEARTBEAT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    return (_minutes_since(d.get("utc")), d.get("pid")) if isinstance(d, dict) else (None, None)


def _status(disk_hash, rec, pending, manifestable):
    """(status, description) for one served file: match, changed, new, pending or unmanifested."""
    if not manifestable:
        return "unmanifested", ""
    if rec is None:
        return ("pending", "(described pending — queued)") if pending else ("new", "(not yet described)")
    if disk_hash is None or rec.get("hash") != disk_hash:
        return "changed", f"{rec.get('desc') or '(no desc)'}  [⚠ changed since described]"
    return "match", rec.get("desc") or "(no desc)"


# ---- frontmatter: the description, lifecycle and trust a document carries about itself ----

def _scalar(v):
    """Unquote one scalar; a block-scalar indicator (`>-`, `|`) means the value is not on this line: None."""
    if v is None:
        return ""
    v = _drop_comment(v).strip()
    if re.match(r"^[>|][-+0-9]*$", v):
        return None
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1].replace('\\"', '"').replace("\\\\", "\\") if v[0] == '"' else v[1:-1].replace("''", "'")
    return v


def _drop_comment(s):
    """Cut a ` #…` comment that sits outside quotes; a `#` glued to a token (`C#`) is content."""
    q = None
    for i, ch in enumerate(s):
        if q:
            q = None if ch == q else q
        elif ch in "\"'":
            q = ch
        elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


def _pairs(parts, into):
    for part in parts:
        k, sep, v = part.partition(":")
        if sep and k.strip() and (sc := _scalar(v)) is not None:
            into[k.strip()] = sc
    return into


def _flow(v):
    """`{ k: v }` -> dict, `[a, b]` -> list, anything else -> the scalar (or None)."""
    s = v.strip()
    if s.startswith("{") and s.endswith("}"):
        return _pairs(s[1:-1].split(","), {})
    if s.startswith("[") and s.endswith("]"):
        return [sc for sc in (_scalar(i) for i in s[1:-1].split(",")) if sc]
    return _scalar(v)


def _block(body, i):
    """(the indented lines that follow body[i-1], next index)."""
    block = []
    while i < len(body) and (not body[i].strip() or body[i][0] in " \t"):
        if body[i].strip():
            block.append(body[i])
        i += 1
    return block, i


def _front_parse(text):
    """The block as a dict; {} when there is none; None when it opens on line 1 and never closes in 60 lines."""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    end = next((i for i in range(1, min(len(lines), 60)) if lines[i].strip() == "---"), None)
    if end is None:
        return None
    out, body, i = {}, lines[1:end], 0
    while i < len(body):
        ln, i = body[i], i + 1
        m = None if not ln.strip() or ln.lstrip().startswith("#") or ln[0] in " \t" else \
            re.match(r"^([A-Za-z_][\w.\-]*)\s*:(?:[ \t]+(.*))?$", _drop_comment(ln))
        if not m:
            continue
        key, val = m.groups()
        if val is not None and val.strip():
            if (fv := _flow(val)) is not None:
                out[key] = fv
            continue
        block, i = _block(body, i)
        if not block:
            out[key] = ""
        elif block[0].lstrip().startswith("- "):
            items, cur = [], None
            for b in block:
                s = b.strip()
                if s.startswith("- "):
                    if cur is not None:
                        items.append(cur)
                    cur = _flow(s[2:])
                    cur = "" if cur is None else cur
                elif isinstance(cur, dict):
                    _pairs([s], cur)
            out[key] = items + ([cur] if cur is not None else [])
        else:
            out[key] = _pairs([b.strip() for b in block], {})
    return out


def _front(path):
    """The frontmatter of one markdown file as a dict, or {}; reads only the head, never raises."""
    try:
        p = Path(path)
        if p.suffix.lower() not in (".md", ".markdown"):
            return {}
        with p.open("rb") as f:
            head = f.read(65536)
        if not head.startswith((b"---", b"\xef\xbb\xbf---")):
            return {}
        return _front_parse(head.decode("utf-8", errors="replace")) or {}
    except Exception:
        return {}


def _ours(fm):
    t = fm.get("type") if fm else None
    return isinstance(t, str) and t.strip().lower() in FRONT_TYPES


def _desc(fm):
    d = fm.get("description") if fm else None
    return " ".join(str(d).split()) if isinstance(d, str) and d.strip() else ""


def _lifecycle(fm):
    """(deprecated, days past stale_after or None); a foreign block has no lifecycle here."""
    if not fm or not _ours(fm):
        return False, None
    stale, s = None, fm.get("stale_after")
    if s and isinstance(s, str):
        try:
            t = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            t = None
        now = datetime.now(timezone.utc)
        if t is not None and (t if t.tzinfo else t.replace(tzinfo=timezone.utc)) < now:
            stale = (now - (t if t.tzinfo else t.replace(tzinfo=timezone.utc))).days
    return str(fm.get("status") or "stable").strip().lower() == "deprecated", stale


def _cap_line(path, fm):
    try:
        p = Path(path)
        size = p.stat().st_size
    except (OSError, TypeError):
        return ""
    if size <= CAP_BYTES:
        return ""
    ours_type = _ours(fm) and str(fm.get("type", "")).strip().lower() in PICKUP_TYPES
    if not (p.name in PICKUP_NAMES or set(p.parts[:-1]) & PICKUP_DIRS or ours_type):
        return ""
    return (f"⚠ OVER CAP {size:,} / {CAP_BYTES:,} — pickup-class file; a session that lands it over "
            f"the cap has not finished (Repo Standard §3; split per §6).\n")


def _banner(path):
    """The serve-time banner for one document (deprecated, stale, trust, over-cap), or ''; ends in a newline when set."""
    fm = _front(path)
    ours = bool(fm) and _ours(fm)
    dep, stale = _lifecycle(fm) if ours else (False, None)
    lines = []
    if dep:
        lines.append(f"⚠ DEPRECATED — superseded by {fm.get('superseded_by') or '(nothing named)'}. Served for the record.")
    if stale is not None:
        lines.append(f"⚠ STALE since {fm.get('stale_after')} — {stale} days. Re-verify against live before acting on it.")
    ver = fm.get("verified") if ours else None
    ver = [ver] if isinstance(ver, dict) else ver
    if isinstance(ver, list):
        entries = [v for v in ver if isinstance(v, dict) and v.get("by")]
        humans = [v for v in entries if str(v["by"]).startswith("human:")]
        if humans or entries:
            v = max(humans or entries, key=lambda e: str(e.get("at") or ""))
            actor = re.sub(r"\s*\[[^\]]*\]\s*$", "", str(v["by"]))
            when = str(v.get("at") or "(no date)")
            lines.append(f"[human-reviewed · {actor[len('human:'):]} · {when}]" if humans else f"[machine-confirmed · {actor} · {when}]")
    return ("\n".join(lines) + "\n" if lines else "") + _cap_line(path, fm)


# ---- the tree ----

def _plural(n):
    return f"{n} file{'' if n == 1 else 's'}"


def _collapse_note(items, statuses):
    drift = sum(1 for i in items if statuses[i][0] in ("changed", "new"))
    pend = sum(1 for i in items if statuses[i][0] == "pending")
    bits = ([f"⚠ {drift} changed/new"] if drift else []) + ([f"{pend} pending"] if pend else [])
    return f"  [{', '.join(bits)}]" if bits else ""


def _collapsed(group, folder, items, statuses):
    return f"  {folder}/  ({_plural(len(items))}){_collapse_note(items, statuses)}  → tree('{group}', '{folder}')"


def _omissions(group, absdir, keys, indent="  "):
    """Sentinel lines for what one directory omits: pruned subdirs, manifest-extension files absent from the index, secrets."""
    g = _group(group)
    if g is None or not Path(absdir).is_dir():
        return []
    skip, ignored = _prune(group)
    exts, ignore, root = _exts(g), _ignore_files(g), Path(g["root"]).resolve()
    pruned, missing, n_secret = [], [], 0
    try:
        entries = list(os.scandir(absdir))
    except OSError:
        return []
    for e in entries:
        try:
            is_dir = e.is_dir()
        except OSError:
            continue
        if is_dir:
            if not _keep_dir(e.name, Path(absdir), skip, ignored):
                pruned.append((e.name, "machine dir" if e.name in HARD_SKIP else "ignore_dirs"))
        elif e.name != MANIFEST_NAME:
            try:
                rel = Path(e.path).resolve().relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
            if _is_secret(rel):
                n_secret += 1
            elif e.name in ignore or rel in ignore:
                pass
            elif os.path.splitext(e.name)[1].lower() in exts and rel not in keys:
                missing.append(e.name)
    lines = []
    if pruned:
        shown = ", ".join(f"{n} ({r})" for n, r in sorted(pruned)[:8]) + (" …" if len(pruned) > 8 else "")
        lines.append(f"{indent}[+{len(pruned)} unserved subdir(s), pruned: {shown}]")
    if missing:
        shown = ", ".join(sorted(missing)[:8]) + (" …" if len(missing) > 8 else "")
        lines.append(f"{indent}[+{len(missing)} ON DISK, NOT IN MANIFEST "
                     f"(manifested ext, absent from the index — walk/scan drift): {shown}]")
    if n_secret:
        lines.append(f"{indent}[+{n_secret} excluded: secret-class (§2.1), not listed]")
    return lines


def _render_focused(group, statuses, subpath, line, tiered):
    root = Path(_group(group)["root"])
    req = subpath.strip("/")
    absdir = root / req
    try:                                  # recover the true casing from the filesystem, validated back through the boundary
        if absdir.exists() and _is_served(group, absdir):
            true_rel = absdir.resolve().relative_to(root.resolve()).as_posix()
            if true_rel and true_rel != ".":
                req, absdir = true_rel, root / true_rel
    except (OSError, ValueError):
        pass
    pref = req + "/"
    inside = {rel: st for rel, st in statuses.items() if rel.startswith(pref)}
    if not inside:
        if not absdir.is_dir():
            body = [f"  (no such directory: '{subpath}' does not exist under "
                    f"{group}'s root — this is a PATH problem, not an empty folder)"]
            for sd in (_group(group).get("serve_dirs") or []):
                if sd == ".":
                    continue
                cand_rel = f"{sd.strip('/')}/{req}"
                try:
                    if (root / cand_rel).is_dir() and _is_served(group, root / cand_rel):
                        n = sum(1 for r in statuses if r.startswith(cand_rel + "/"))
                        body.append(f"  → DID YOU MEAN: tree('{group}', '{cand_rel}')  ({n} served file{'' if n == 1 else 's'})")
                except (OSError, ValueError):
                    continue
            body.append(f"  (subpath is relative to the GROUP ROOT and must include its "
                        f"served parent folder — copy the → tree(...) hint from "
                        f"tree('{group}') verbatim rather than shortening it)")
            return body
        note = _omissions(group, absdir, set(statuses))
        body = [f"  (no DESCRIBED files directly under '{subpath}' in {group})"]
        if note:
            body += ["  — but present on disk, not in manifest:", *note,
                     f"  (drill deeper: tree('{group}', '{subpath}/<subdir>'))"]
        else:
            body.append(f"  (and nothing on disk here — check tree('{group}'))")
        return body
    direct, subs = [], {}
    for rel in sorted(inside):
        rest = rel[len(pref):]
        (subs.setdefault(rest.split("/", 1)[0], []) if "/" in rest else direct).append(rel)
    out = [f"  ===== {group} / {subpath} (expanded one level) ====="]
    n2 = sum(1 for r in inside if statuses[r][0] in TIER2)
    if n2:
        out.append(f"  ({n2} of these carry no description — shown path-only, fetchable by exact path)")
    out += [line(r) for r in tiered(direct)]
    out += [_collapsed(group, f"{pref}{sub}", subs[sub], statuses) for sub in sorted(subs)]
    skip, ignored = _prune(group)
    try:
        on_disk = {e.name for e in os.scandir(absdir) if e.is_dir() and _keep_dir(e.name, absdir, skip, ignored)}
    except OSError:
        on_disk = set()
    bare = sorted(on_disk - set(subs))
    if bare:
        shown = ", ".join(bare[:10]) + (" …" if len(bare) > 10 else "")
        out.append(f"  [+{len(bare)} subdir(s) present but NO described "
                   f"files: {shown}] — drill: tree('{group}', '{subpath}/<name>')")
    return out + _omissions(group, absdir, set(statuses))


def _render_body(group, statuses, subpath="", disk=None):
    """The statuses as an annotated tree: top-level (bulky folders collapse to a count) or one level under subpath."""
    def size(rel):
        try:
            n = disk[rel].stat().st_size
        except (OSError, KeyError, TypeError):
            return ""
        return f"  ({n/1_000_000:.1f} MB)" if n >= 1_000_000 else f"  ({n/1000:.0f} KB)" if n >= 1000 else f"  ({n} B)"

    def line(rel):
        return f"  {rel}{size(rel)}" if statuses[rel][0] in TIER2 else f"  {rel} — {statuses[rel][1]}"

    def tiered(rels):
        return sorted(r for r in rels if statuses[r][0] not in TIER2) + sorted(r for r in rels if statuses[r][0] in TIER2)

    if subpath:
        return _render_focused(group, statuses, subpath, line, tiered)
    top, buckets = [], {}
    for rel in sorted(statuses):
        head, sep, _ = rel.partition("/")
        (buckets.setdefault(head, []) if sep else top).append(rel)
    n2 = sum(1 for s, _ in statuses.values() if s in TIER2)
    out = [f"  ({n2} served files across this group carry no description — shown path-only, fetchable by exact path)"] if n2 else []
    out += [line(r) for r in tiered(top)]
    collapse = _group(group).get("tree_collapse")
    collapse = set(TREE_COLLAPSE if collapse is None else collapse) | {d.rstrip("/") for d in _archive_dirs(_group(group)) if "/" not in d.rstrip("/")}
    for folder in sorted(buckets):
        items = buckets[folder]
        if folder == "canon":
            subs = {}
            for i in items:
                if i.count("/") > 1:
                    subs.setdefault(i.split("/")[1], []).append(i)
            out += [line(i) for i in tiered([i for i in items if i.count("/") == 1])]
            out += [_collapsed(group, f"canon/{sub}", subs[sub], statuses) for sub in sorted(subs)]
        elif folder in collapse:
            out.append(_collapsed(group, folder, items, statuses))
        else:
            out += [line(i) for i in tiered(items)]
    om = []
    for base in _bases(group) or []:
        if base.name not in HARD_SKIP:
            om += _omissions(group, base, set(statuses))
    return out + (["  ── omitted from the above (present on disk, not in manifest) ──", *om] if om else [])


def _statuses(group, disk, manifest):
    """{rel: (status, description)}: a markdown file's own description wins; only manifest-extension files are hashed."""
    g = _group(group)
    mfiles = (manifest.get("files") if manifest else {}) or {}
    pending = {e.get("name") for e in ((manifest.get("pending") if manifest else None) or [])}
    exts, archive = _exts(g), _archive_dirs(g)
    out = {}
    for rel, p in disk.items():
        if archive and any(rel.replace("\\", "/").startswith(a) for a in archive):
            out[rel] = ("archived", "")
            continue
        manifestable = os.path.splitext(rel)[1].lower() in exts
        h = None
        if manifestable:
            try:
                h = _hash(p)
            except OSError:
                pass
        fm = _front(p) if rel.lower().endswith((".md", ".markdown")) else {}
        if desc := _desc(fm):
            rec = mfiles.get(rel)
            dep, stale = _lifecycle(fm)
            prefix = ("⚠DEP " if dep else "") + ("⚠STALE " if stale is not None else "")
            out[rel] = ("self" if rec is None or rec.get("hash") == h else "self-changed", prefix + desc)
        else:
            out[rel] = _status(h, mfiles.get(rel), rel in pending, manifestable)
    return out


def _freshness(group, g, disk, manifest, statuses, subpath):
    """The header lines: the Filer's liveness and the manifest's drift, loud on drift and never describing."""
    count = lambda *kinds: sum(1 for s, _ in statuses.values() if s in kinds)
    n_new, n_changed, n_pending, n_tier2 = count("new"), count("changed"), count("pending"), count(*TIER2)
    n_tier1 = len(statuses) - n_tier2
    mfiles = (manifest.get("files") if manifest else {}) or {}
    deleted = sorted(rel for rel in mfiles if rel not in disk)
    unwatched = not g.get("watch", True)
    behind = not unwatched and (manifest is None or bool(n_new or n_changed or deleted))
    lines = [f"===== TREE — {group}" + (f" / {subpath} =====" if subpath else " =====")]
    if unwatched:
        lines.append(f"ℹ UNWATCHED GROUP — '{group}' is configured watch:false, so the Filer never "
                     f"walks it and no manifest is expected. This is the configured state, NOT drift "
                     f"and NOT evidence the Filer is down. All {len(disk)} served files are listed by "
                     f"path only, un-described.")
    elif manifest is None:
        lines.append(f"⚠ MANIFEST BEHIND DISK — no manifest on disk for '{group}' (the Filer has "
                     f"not written one yet, or it was deleted). All {len(disk)} served files are "
                     f"listed by path only, un-described. Filer may be down — check §9.")
    elif behind:
        parts = ([f"{n_changed} changed"] if n_changed else []) + ([f"{n_new} new"] if n_new else []) \
            + ([f"{len(deleted)} removed from disk"] if deleted else [])
        detail = ", ".join(parts) or "some"
        n_await = n_changed + n_new
        head_count = f"{n_await} files awaiting description" if n_await else f"{len(deleted)} manifest entries to prune"
        avail = ("Every served file here is FETCHABLE RIGHT NOW by exact path, described or "
                 "not — fetch() checks the serve boundary, never the manifest. What is behind "
                 "is DESCRIPTION-WRITING (metadata), not availability.")
        age, pid = _heartbeat()
        if age is None:
            since = _minutes_since(manifest.get("last_write_utc", "unknown"))
            lines += [f"ℹ FILER LIVENESS UNKNOWN — no heartbeat file (this Filer predates "
                      f"the heartbeat, or it was removed). Last manifest write "
                      f"{f'{since:.0f}m' if since is not None else 'unknown'} ago.",
                      f"   {avail}",
                      f"   {head_count} ({detail}). Whether anything is draining them "
                      f"cannot be determined without a heartbeat — verify liveness (§9)."]
        elif age <= 5:
            lines += [f"✓ FILER ALIVE (heartbeat {age:.0f}m ago) — {head_count}. NO ACTION NEEDED.",
                      f"   {avail}",
                      f"   Awaiting description: {detail}. The Filer drains deliberately "
                      f"slowly, so a description backlog alongside a live heartbeat is the "
                      f"NORMAL working state — however old the last manifest write is.",
                      f"   WHAT WOULD BE ABNORMAL: a heartbeat older than 5m. That is a "
                      f"real incident, and this line would read FILER MAY BE DOWN instead. "
                      f"It does not."]
        else:
            lines += [f"⚠ FILER MAY BE DOWN — last heartbeat {age:.0f}m ago "
                      f"(pid {pid}). THIS IS THE ABNORMAL STATE — act on it.",
                      f"   {avail}",
                      f"   {head_count} ({detail}) and nothing appears to be draining "
                      f"them. Verify liveness (§9) — the daemon may be dead, or livelocked "
                      f"in place while still showing as Running."]
        if deleted:
            shown = ", ".join(deleted[:10]) + (" …" if len(deleted) > 10 else "")
            lines.append(f"  (manifest entries whose files are gone from disk — the Filer "
                         f"prunes these on its next sweep, no action needed: {shown})")
        lines.append("  (changed/new files are flagged inline below)")
    else:
        lines.append(f"✓ verified fresh — {n_tier1 - n_pending} of {n_tier1} files described, manifest "
                     f"current (last Filer write: {manifest.get('last_write_utc', 'unknown')}).")
    if manifest is not None:
        age = _minutes_since(manifest.get("last_write_utc"))
        lines.append(f"  (manifest last written {f'{age:.0f}m ago' if age is not None else 'unknown'})")
    if n_pending:
        lines.append(f"  (described pending — {n_pending} queued for the Filer's brain; a known backlog, not a fault)")
    return lines


def _render_group_tree(group, subpath=""):
    g = _group(group)
    if g is None:
        return f"ERROR: unknown project '{group}'. Use 'allow' to see groups."
    disk = dict(_walk(group))
    manifest = _manifest(group)
    statuses = _statuses(group, disk, manifest)
    return "\n".join(_freshness(group, g, disk, manifest, statuses, subpath) + _render_body(group, statuses, subpath, disk))


# ---- reading, sections, paging ----

def _read(group, relname):
    g = _group(group)
    if g is None:
        return f"ERROR: unknown group '{group}'. Use 'allow' to see groups."
    target = Path(g["root"]) / relname
    reason, exists = _refusal(group, target), target.is_file()
    if reason is not None:
        return (f"ERROR: '{relname}' is not served for group '{group}' — "
                f"refused: {reason} ({'it IS on disk' if exists else 'and it is not on disk'}). It will not be served.")
    if not exists:
        return (f"ERROR: '{relname}' is within a served folder for group '{group}' but "
                f"NOT FOUND ON DISK at {target} (served-but-absent, not a serving refusal).")
    return target.read_text(encoding="utf-8", errors="replace")


def _list_subdir(group, which):
    """Names of the .md files in a group's canon_dir / spec_dir, or an ERROR string. Lists past the served boundary on
    purpose (a pointer to another group's folder); callers pair it with _fetch_hint, which tells the truth about reach.
    Secret-class names are never listed, here or by handoff: a deliberate difference from the legacy librarian (orch 506963)."""
    g = _group(group)
    if g is None:
        return f"ERROR: unknown group '{group}'."
    if not g.get(which):
        return f"ERROR: group '{group}' has no {which} configured."
    base = Path(g["root"]) / g[which]
    if not base.is_dir():
        return f"ERROR: {which} for '{group}' not found on disk at {base}."
    return sorted(p.name for p in base.glob("*.md") if p.is_file() and not _secret_listed(p, base))


def _norm(text):
    return re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")


def _section_key(heading):
    """The heading's leading number where there is one (a leading § is stripped), else its normalised text."""
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*)", re.sub(r"^[§#]+\s*", "", heading.strip()))
    return m.group(1) if m else _norm(heading)


def _sections(text):
    """[(key, heading, depth, body)]: a section runs from its heading to the next of equal or shallower depth."""
    lines = text.splitlines(keepends=True)
    heads = [(i, len(m.group(1)), m.group(2).strip()) for i, line in enumerate(lines) if (m := ATX.match(line))]
    out = []
    for n, (i, depth, heading) in enumerate(heads):
        end = next((j for j, d, _ in heads[n + 1:] if d <= depth), len(lines))
        out.append((_section_key(heading), heading, depth, "".join(lines[i:end])))
    return out


def _fetch_section(group, relname, section):
    if not str(relname).lower().endswith((".md", ".markdown")):
        return (f"ERROR: section='{section}' was requested for '{relname}', which is not "
                f"markdown. Non-markdown files are NOT sectioned — they serve whole. "
                f"Re-call fetch('{group}', '{relname}') with no section argument.")
    text = _read(group, relname)
    if text.startswith("ERROR:"):
        return text
    secs = _sections(text)
    if not secs:
        return (f"ERROR: '{relname}' in group '{group}' contains no ATX headings, so it has "
                f"no addressable sections. Fetch it whole (omit the section argument).")
    keys, headings = [s[0] for s in secs], {s[0]: s[1] for s in secs}
    want = section.strip().lstrip("#").strip()
    hit = [s for s in secs if s[0].lower() == want.lower()] or [s for s in secs if _norm(s[1]) == _norm(want)]
    if not hit:
        w = want.strip().lower()
        pref = [k for k in keys if k.lower().startswith(w) or w.startswith(k.lower())]
        rest = sorted((k for k in keys if k not in pref), key=lambda k: difflib.SequenceMatcher(None, w, k.lower()).ratio(), reverse=True)
        misses = [f"{k}  ({headings.get(k, '')[:60]})" for k in (pref + rest)[:5]]
        return (f"ERROR: no section '{section}' in '{relname}' (group '{group}'). "
                f"{len(keys)} sections exist. Did you mean:\n  " + "\n  ".join(misses))
    k, _, d, b = hit[0]
    return (f"[{group}/{relname}#{k} · depth {d} · {len(b):,} chars · "
            f"hash {hashlib.sha256(b.encode('utf-8')).hexdigest()[:16]}]\n{_banner(Path(_group(group)['root']) / relname)}{b}")


def _max_part_chars():
    """The part ceiling from canon_floor.json, read hot; a missing or bad file degrades to the default, loud once."""
    try:
        return max(PART_FLOOR, int(json.loads(FLOOR.read_text(encoding="utf-8")).get("max_part_chars", PART_DEFAULT)))
    except FileNotFoundError:
        return PART_DEFAULT
    except Exception as e:
        if not _warned:
            _warned.append(1)
            _log(f"delivery: max_part_chars unreadable ({type(e).__name__}: {e}) — using default {PART_DEFAULT}")
        return PART_DEFAULT


def _split_parts(text, limit):
    """[(start, end)] spans covering `text`, each at most `limit`, cut at line boundaries and preferably just before a
    heading in the last 20% of a part; one line longer than the limit is the one case that cuts mid-line."""
    if len(text) <= limit:
        return [(0, len(text))]
    spans, lines = [], text.splitlines(keepends=True)
    pos, cur_start, cur_len, cur_lines, i = 0, 0, 0, [], 0
    while i < len(lines):
        ln = lines[i]
        if cur_len + len(ln) <= limit:
            cur_lines.append((pos, len(ln), bool(ATX.match(ln))))
            cur_len, pos, i = cur_len + len(ln), pos + len(ln), i + 1
            continue
        if not cur_lines:
            spans.append((pos, pos + limit))
            lines[i], pos = ln[limit:], pos + limit
            cur_start = pos
            continue
        cut, tail = None, 0
        for off, length, is_heading in reversed(cur_lines[1:]):
            tail += length
            if tail > limit * 0.2:
                break
            if is_heading:
                cut = off
                break
        spans.append((cur_start, cut if cut is not None else pos))
        if cut is not None:
            i -= sum(1 for off, _l, _h in cur_lines if off >= cut)
            pos = cut
        cur_start, cur_len, cur_lines = pos, 0, []
    return spans + ([(cur_start, len(text))] if cur_start < len(text) else [])


def _deliver(text, tool, args, part=1):
    """The one paginator: a result that fits is returned unchanged; else the requested part with its header, a pasteable
    Next: line and the read-every-part obligation. A part outside 1..N is a hard error naming N."""
    try:
        part = int(part)
    except (TypeError, ValueError):
        return f"ERROR: part must be an integer (got {part!r})."
    spans = _split_parts(text, _max_part_chars())
    n, sep = len(spans), ", " if args else ""
    if n == 1 and part == 1:
        return text
    if part < 1 or part > n:
        return (f"ERROR: part {part} is out of range — this result has {n} part"
                f"{'' if n == 1 else 's'} (1..{n}). Start at {tool}({args}{sep}part=1).")
    h = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    changed = None
    if part == 1:
        _part1[(tool, args)] = h
    elif (prior := _part1.get((tool, args))) is not None and prior != h:
        changed = f"⚠ payload changed since part 1 (hash {prior} → {h}) — re-read from part 1"
    a, b = spans[part - 1]
    head = [f"===== PART {part} OF {n} · {tool} · chars {a + 1:,}–{b:,} of {len(text):,} · payload hash {h} ====="]
    if part < n:
        head.append(f"Next: {tool}({args}{sep}part={part + 1})")
    head.append("⚠ You have not read this result until you have read every part.")
    if changed:
        head.append(changed)
    out = "\n".join(head) + "\n" + text[a:b]
    if part < n:
        out += ("" if out.endswith("\n") else "\n") + f"----- continues in part {part + 1} -----"
    return out


def _covering_group(candidate):
    """(group, path relative to its root) of the first group that actually serves `candidate`, or None."""
    try:
        cand = Path(os.path.realpath(str(candidate)))
    except (OSError, ValueError):
        return None
    for other, cfg in _groups().items():
        try:
            if _is_served(other, cand):
                return other, cand.relative_to(Path(os.path.realpath(str(Path(cfg["root"]))))).as_posix()
        except (OSError, ValueError):
            continue
    return None


def _fetch_hint(project, subdir, base):
    """The fetch instruction for a listing, true to what fetch will serve."""
    if _is_served(project, base):
        return f"\nFetch with: fetch('{project}', '{subdir}/<name>')"
    lines = [f"\nNOTE: these files are OUTSIDE '{project}'s served set — fetch('{project}', ...) will refuse them."]
    if hit := _covering_group(base):
        lines.append(f"They ARE served by group '{hit[0]}'. Fetch with: fetch('{hit[0]}', '{hit[1]}/<name>')")
    else:
        lines.append("No configured group serves this path; it is readable on disk but not through fetch.")
    return "\n".join(lines)


# ---- the tools ----

def version() -> str:
    """Report which librarian build this session is running, plus the Filer's heartbeat age
    for at-a-glance daemon liveness."""
    _stamp("version")
    age, pid = _heartbeat()
    return "\n".join([f"tsar_canon {__version__}",
                      "Filer heartbeat: none found" if age is None else f"Filer: ALIVE (heartbeat {age:.0f} min ago)" if age <= 5
                      else f"Filer: MAY BE DOWN — last heartbeat {age:.0f}m ago (pid {pid})"])


def now() -> str:
    """Return the current date and time, authoritative to the librarian host's clock.
    Serves the machine's working time zone (the machine config's time_zone, DST-correct
    via zoneinfo; labelled "ET" for America/New_York, else by its name; none set means UTC
    and no zone line), UTC, and an ISO-8601 stamp. Use this instead of computing time from
    an earlier tool result — an age or timestamp from a prior fetch is stale the moment it
    lands. NOTE: this is the clock of the machine the librarian runs on; if that clock is
    wrong, this is wrong, like any datetime.now()."""
    _stamp("now")
    utc = datetime.now(timezone.utc)
    stamp = f"UTC: {utc.strftime('%Y-%m-%d %H:%M:%S %Z')}"
    zone = machine_config.DEFAULT_ZONE
    try:
        zone = machine_config.load().get(machine_config.ZONE_KEY, zone)
        if zone == machine_config.DEFAULT_ZONE:
            return "\n".join([stamp, f"ISO: {utc.isoformat()}"])
        label = "ET" if zone == tzcheck.ZONE else zone
        tz = tzcheck.eastern() if zone == tzcheck.ZONE else ZoneInfo(zone)      # P56-10: Eastern resolves through the vendored tzdata fallback
        return "\n".join([f"{label}:  {utc.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S %Z')}", stamp, f"ISO: {utc.isoformat()}"])
    except Exception as e:
        return "\n".join([stamp, f"ISO: {utc.isoformat()}", f"NOTE: {zone} unavailable (zone lookup failed: {e}) — UTC only."])


def allow(part: int = 1) -> str:
    """Return everything currently served, grouped — the session's menu of what 'fetch'
    can pull and which projects exist. Lists live .md files under each group's served
    folders (ignored folders excluded)."""
    _stamp("allow")
    out = []
    for group in _groups():
        files = sorted((rel for rel, _ in _walk(group) if rel.endswith(".md")), key=str.lower)
        out.append(f"## {group}  ({len(files)} files)  root: {_group(group)['root']}")
        out += [f"  - {f}" for f in files] or ["  (none — root/served folders may not exist yet)"]
    return _deliver("\n".join(out), "allow", "", part)


def fetch(group: str, name: str, section: str = None, part: int = 1) -> str:
    """Return one doc by its path relative to the group root (e.g.
    fetch('sample', 'canon/Guide.md')). Only docs inside a served folder are returned;
    anything in an ignored folder or outside the served set is refused.

    OPTIONAL section= returns ONE section of a markdown doc instead of the whole file:
    fetch('universal', 'OWNER-RULES.md', section='5.4'). A section runs from its heading to
    the next heading of equal or shallower depth, so '5' carries 5.1-5.6 and '5.4' carries
    only itself. Matching is on the leading numeric token where one exists, else on the
    heading text, case-insensitive. An identifier that matches nothing is a HARD ERROR
    naming near misses — never an empty return. Non-markdown files are never sectioned."""
    _stamp("fetch")
    if section is None:
        text = _read(group, name)
        if not text.startswith("ERROR:"):
            text = _banner(Path(_group(group)["root"]) / name) + text
        return _deliver(text, "fetch", f"'{group}', '{name}'", part)
    return _deliver(_fetch_section(group, name, section), "fetch", f"'{group}', '{name}', section='{section}'", part)


def handoff(project: str, part: int = 1) -> str:
    """Return the latest handoff doc for a project — newest by file modification time —
    from that project's handoffs folder. Names which file it picked (and its mtime) so
    you can confirm. `project` is a group key (e.g. 'sample'). Files whose name starts
    with `_` (templates) are never candidates."""
    _stamp("handoff")
    g = _group(project)
    if g is None:
        return f"ERROR: unknown group '{project}'."
    if not g.get("handoff_dir"):
        return f"ERROR: group '{project}' has no handoff_dir configured."
    base = Path(g["root"]) / g["handoff_dir"]
    if not base.is_dir():
        return f"ERROR: handoffs for '{project}' not found at {base}."
    cands = [p for p in base.glob("*.md") if p.is_file() and not p.name.startswith("_") and not _secret_listed(p, base)]
    if not cands:
        return f"ERROR: no .md handoffs found in {base} (files starting with _ are skipped)."
    newest = max(cands, key=lambda p: p.stat().st_mtime)
    mtime = datetime.fromtimestamp(newest.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    # Read directly, not through _read: a handoff_dir may deliberately point past the group's own serve_dirs, and the
    # caller is told when it does so it does not conclude it can fetch() what it was handed. A secret-class name is still refused.
    note = "" if _is_served(project, base) else (f"\n[NOTE: this file is outside '{project}'s served set — "
                                                  f"fetch('{project}', ...) will refuse it. Returned by direct read.]")
    text = (f"[latest handoff: {newest.name} · mtime {mtime}]{note}\n\n"
            f"{_banner(newest)}{newest.read_text(encoding='utf-8', errors='replace')}")
    return _deliver(text, "handoff", f"'{project}'", part)


def universal(part: int = 1) -> str:
    """Return the universal reference layer — every served doc in the universal group
    (cross-project rules + infra). Read these to load the standing context for all
    projects."""
    _stamp("universal")
    root = Path(_group(UNIVERSAL)["root"])
    out = [f"----- {rel} -----\n{_banner(root / rel)}{_read(UNIVERSAL, rel)}\n"
           for rel in sorted((r for r, _ in _walk(UNIVERSAL) if r.endswith(".md")), key=str.lower)]
    return _deliver("\n".join(out) if out else "(universal group is empty)", "universal", "", part)


def spec(project: str, name: str = "", part: int = 1) -> str:
    """Work with a project's spec folder. spec(project) lists the spec files;
    spec(project, name) returns one spec file. `project` is a group key."""
    _stamp("spec")
    if not name:
        listing = _list_subdir(project, "spec_dir")
        if isinstance(listing, str):
            return listing
        if not listing:
            return f"(no .md specs in '{project}' spec folder)"
        g = _group(project)
        return _deliver(f"Specs in '{project}':\n" + "\n".join(f"  - {n}" for n in listing)
                        + _fetch_hint(project, g["spec_dir"], Path(g["root"]) / g["spec_dir"]), "spec", f"'{project}'", part)
    g = _group(project)
    if not (g and g.get("spec_dir")):
        return f"ERROR: group '{project}' has no spec_dir configured."
    listing = _list_subdir(project, "spec_dir")
    if isinstance(listing, str):
        return listing
    if name not in listing:
        return f"ERROR: '{name}' not in '{project}' spec folder. Available: {', '.join(listing) or '(none)'}"
    path = Path(g["root"]) / g["spec_dir"] / name       # read directly, as handoff does
    return _deliver(_banner(path) + path.read_text(encoding="utf-8", errors="replace"), "spec", f"'{project}', '{name}'", part)


def canon(project: str, part: int = 1) -> str:
    """Return the LIST of canon files in a project's canon folder (names, not a full
    dump — the folder can be large). Review the list, then 'fetch' the relevant docs.
    `project` is a group key (e.g. 'sample')."""
    _stamp("canon")
    listing = _list_subdir(project, "canon_dir")
    if isinstance(listing, str):
        return listing
    if not listing:
        return f"(no .md canon in '{project}' canon folder)"
    g = _group(project)
    out = [f"Canon files in '{project}' (fetch the ones relevant to this session):", *[f"  - {n}" for n in listing],
           _fetch_hint(project, g["canon_dir"], Path(g["root"]) / g["canon_dir"])]
    return _deliver("\n".join(out), "canon", f"'{project}'", part)


def tree(project: str = "", subpath: str = "", part: int = 1) -> str:
    """Serve a group's .canon-manifest.json as an annotated `path — desc` filetree —
    a description-rich, allow-sized menu of what's reachable. tree('sample') renders one
    group; tree() with no arg renders every group concatenated (the cross-project menu —
    reach for this instead of pulling all groups via allow).

    EXPAND: tree('sample', 'reviews') expands ONE collapsed folder level — its files list
    with their descriptions, and any deeper sub-folder re-collapses with its own expand
    hint. One level per call by design: drill as deep as you want, one command at a time.
    subpath requires a project. Every collapsed folder line shows its → tree(...) hint.

    HOW TO USE subpath (read this before deciding the tool is broken):
      · subpath is relative to the GROUP ROOT and must be the FULL path from that root,
        including its served parent. Use 'canon/jc-reports/s100_Sample' — NOT
        'jc-reports/s100_Sample'. A shortened path may still name a real serve_dirs
        entry, so it is accepted, resolves to a directory that does not exist, and comes
        back empty. That empty is YOUR PATH, not a tool fault.
      · The reliable method is to never type a subpath by hand: run tree('<project>') and
        COPY the → tree('<project>', '<path>') hint printed on the folder line, verbatim.
        Every collapsed line carries the exact string that works.
      · Casing does not matter (resolved against disk since v2.7). PREFIX does.
      · An empty result now tells you which case you hit: "no such directory" means a bad
        path — it will suggest the corrected one — while "no DESCRIBED files" means the
        folder is real. Read that line before forming any theory about the renderer.
      · tree shows ALL served files: described ones with descriptions first, then every
        other served file path-only with its size. A file appearing path-only is normal —
        nothing described it — and it is still fetchable by its exact path.
      · If tree and fetch disagree about a folder, check your argument to tree FIRST.
        fetch is NOT prefix-tolerant either; a fetch that works is evidence you used the
        correct full path there and a shortened one here.

    A read-time hash-verify runs first: the served files are walked and hashed, and if any
    file changed/appeared/vanished since the Filer last wrote the manifest, the output opens
    with the Filer's liveness — '✓ FILER ALIVE' (a backlog is normal), '⚠ FILER MAY BE DOWN'
    (heartbeat older than 5m), or 'FILER LIVENESS UNKNOWN' — and the drift counts. A watched
    group with no manifest at all opens '⚠ MANIFEST BEHIND DISK'. Every served file stays
    fetchable either way; what lags is description, not availability.
    This tool NEVER describes and holds no key; describing is the Filer's job. `project` is
    a group key (e.g. 'sample')."""
    _stamp("tree")
    if subpath and not project:
        return "ERROR: subpath requires a project — e.g. tree('sample', 'reviews')."
    if project:
        if _group(project) is None:
            return f"ERROR: unknown project '{project}'. Use 'allow' to see groups."
        return _deliver(_render_group_tree(project, subpath), "tree",
                        f"'{project}'" + (f", '{subpath}'" if subpath else ""), part)
    return _deliver("\n\n".join(_render_group_tree(g) for g in _groups()), "tree", "", part)
