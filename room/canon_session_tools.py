"""The product canon server's session tools (orch#53, P21-35 S2b1): `boot`, and the session helpers `anchor` and `anchor_set` share
(canon_anchor_tools.py).

The target is the legacy librarian's OUTPUT (the parity harness runs both on one fixture tree); the code is not its code. What differs, by
design, from the legacy librarian's boot (each a named divergence, plan s2b_plan.md section 2):
  · the session is the verified one the /mcp gate put in canon_sessions.CURRENT; boot attaches to it and mints nothing, so the
    SESSION ID block prints that session's nonsecret sid;
  · `session`, `arc` and `what_for` record a relay declaration through canon_decls (S5b), the payload opens with the declaration
    block, and a declaration that cannot be stored is a warning line, never a refused boot; boot's part 2 and later are cached
    slices and declare nothing;
  · the session record changes through SessionStore.update (copy, write, swap), so a failed save fails the call loudly;
  · the part-1 text of a long result lives in a small in-memory cache, not on disk.
"""
import hashlib
import json
from collections import OrderedDict
from pathlib import Path

from . import canon_decls, canon_serve, canon_sessions
from .canon_serve import (FLOOR, TREE_COLLAPSE, UNIVERSAL, _archive_dirs, _banner, _deliver, _desc, _front, _group, _groups,
                          _is_served, _log, _max_part_chars, _sections, _walk)

CHANGELOG_PREFIX = "CHANGELOG"
STORE = [None]                                                   # the SessionStore, bound by the switchboard route
CACHE_CAP = 32
RESEND_EVERY_DEFAULT = 2
_parts = OrderedDict()                                           # (sid, tool) -> the part-1 text of a result that needed parts


def bind(store):
    STORE[0] = store


def _remember(sid, tool, text):
    _parts[(sid, tool)] = text
    _parts.move_to_end((sid, tool))
    while len(_parts) > CACHE_CAP:
        _parts.popitem(last=False)


def _section_hash(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _should_section(rel):
    """ONLY markdown is sectioned; code and data hash and serve whole."""
    return str(rel).lower().endswith((".md", ".markdown"))


def _parse_entry(entry):
    """'universal/OWNER-RULES.md#5.4' -> ('universal', 'OWNER-RULES.md', '5.4')."""
    body, _, sec = entry.partition("#")
    group, _, rel = body.partition("/")
    if not group or not rel:
        raise ValueError(f"malformed entry '{entry}' — expected group/path[#section]")
    return group, rel, (sec or None)


def _anchor_cfg():
    """The parsed canon_floor.json. LOUD ON FAILURE, never empty: a floor that degraded to [] would make every anchor succeed
    while serving nothing."""
    data = json.loads(FLOOR.read_text(encoding="utf-8"))
    floor = data.get("floor") if isinstance(data, dict) else None
    if not isinstance(floor, list) or not floor:
        raise ValueError(f"canon_floor.json has no non-empty 'floor' list at {FLOOR}")
    return data


def _anchor_floor():
    return _anchor_cfg()["floor"]


def _resend_every():
    """N: re-send an unchanged body every Nth anchor, because hash-equality is not evidence that a re-read will work. Floored at 1."""
    try:
        return max(1, int(_anchor_cfg().get("resend_every_n_anchors", RESEND_EVERY_DEFAULT)))
    except (TypeError, ValueError):
        return RESEND_EVERY_DEFAULT


def _stub_list(group):
    g = _group(group)
    return [s.upper() for s in (g.get("stub_files") or [])] if g else []


def _stub_headings(body, max_lines=80):
    """Only the heading lines of a doc: its skeleton, for a stubbed reference file."""
    heads = [ln.rstrip() for ln in body.splitlines() if ln.lstrip().startswith("#")]
    if not heads:
        return "(no headings found — fetch the full file if needed)"
    truncated = len(heads) > max_lines
    out = "\n".join(heads[:max_lines])
    return out + (f"\n... ({max_lines}+ headings; truncated)" if truncated else "")


def _dump_folder(group, subdir, skip_changelog):
    """(relpath, contents) for every served .md under a group's subdir, optionally skipping CHANGELOG-named files."""
    g = _group(group)
    if g is None:
        return
    root = Path(g["root"])
    base = root if subdir in (None, ".") else root / subdir
    if not base.is_dir():
        return
    for p in sorted(base.rglob("*.md")):
        if p.is_file() and _is_served(group, p) and not (skip_changelog and p.name.upper().startswith(CHANGELOG_PREFIX)):
            yield p.relative_to(root).as_posix(), p.read_text(encoding="utf-8", errors="replace")


def _boot_index_on():
    """The universal group's own `boot_index` flag: how the universal layer is served for every boot."""
    return bool((_group(UNIVERSAL) or {}).get("boot_index", False))


def _floor_rels(group):
    """The rels of `group` named in the anchor floor, or None when the floor is unreadable (then everything is served whole)."""
    try:
        return {rel for g, rel, _sec in map(_parse_entry, _anchor_floor()) if g == group}
    except Exception as e:
        _log(f"boot_index: anchor floor unreadable ({type(e).__name__}: {e}) — serving the universal layer whole this call")
        return None


def _index_desc(path, body):
    """An INDEX entry's one line: the frontmatter description, else the first `# ` heading."""
    if d := _desc(_front(path)):
        return d
    return next((ln[2:].strip() for ln in body.splitlines() if ln.startswith("# ")),
                "(no description and no top-level heading — fetch it to see it)")


def _universal_layer(project, header):
    out, stubs = [header], _stub_list(project)
    uroot = Path((_group(UNIVERSAL) or {}).get("root", ""))
    floor_rels = _floor_rels(UNIVERSAL) if _boot_index_on() else None
    for rel, body in _dump_folder(UNIVERSAL, ".", skip_changelog=True):
        ban = _banner(uroot / rel)
        if floor_rels is not None:
            if rel in floor_rels:
                out.append(f"\n----- {rel} -----\n{ban}{body}")
            else:
                out.append(f"\n----- {rel}  [INDEX — not loaded] -----\n{ban}{_index_desc(uroot / rel, body)}\n"
                           f"(Pull it with: fetch universal {rel})")
        elif Path(rel).name.upper() in stubs:
            out.append(f"\n----- {rel}  [STUBBED — headings only] -----\n{ban}{_stub_headings(body)}\n"
                       f"(Full text NOT loaded. If a task touches this doc's domain, "
                       f"pull it with: fetch universal {Path(rel).name})")
        else:
            out.append(f"\n----- {rel} -----\n{ban}{body}")
    return out


def _group_digest():
    """One line per group: name, bootable/content, root. From the live config."""
    lines = ["===== GROUPS YOU CAN REACH (live config) ====="]
    for name, cfg in _groups().items():
        kind = ("shared universal layer" if name == "universal" else "bootable project" if cfg.get("boot_doc")
                else "content only (no boot)")
        lines.append(f"  {name:16} [{kind}]  root: {cfg.get('root')}")
    lines.append("  → fetch <group> <path> reaches any of these. `allow` for the full "
                 "file list only when a session genuinely spans projects.")
    return "\n".join(lines)


def _collapse_set(group):
    g = _group(group)
    cfg = g.get("tree_collapse") if g else None
    arch = {d.rstrip("/") for d in _archive_dirs(g or {}) if "/" not in d.rstrip("/")}
    return (TREE_COLLAPSE if cfg is None else set(cfg)) | arch


def _project_tree(group):
    """Filetree of THIS project's served files: top-level files and canon listed, bulky folders collapsed to name and count."""
    if _group(group) is None:
        return ""
    collapse, top_files, buckets = _collapse_set(group), [], {}
    for rel, _ in _walk(group):
        head, sep, _rest = rel.partition("/")
        (buckets.setdefault(head, []) if sep else top_files).append(rel)
    lines = [f"===== WHAT'S REACHABLE — {group} (live from disk) ====="]
    lines += [f"  {f}" for f in top_files]
    for folder in sorted(buckets):
        items = buckets[folder]
        if folder == "canon":
            subs = {}
            for i in items:
                seg = i.split("/")
                if len(seg) > 2:
                    subs[seg[1]] = subs.get(seg[1], 0) + 1
            lines += [f"  {i}" for i in sorted(i for i in items if i.count("/") == 1)]
            for sub in sorted(subs):
                hint = {"handoffs": f"→ handoff('{group}')", "changelog": "→ read 3 newest",
                        "foundation": "(dumped above)"}.get(sub, f"→ tree('{group}', 'canon/{sub}')")
                lines.append(f"  canon/{sub}/  ({subs[sub]} file{'' if subs[sub] == 1 else 's'})  {hint}")
        elif folder in collapse:
            lines.append(f"  {folder}/  ({len(items)} file{'' if len(items) == 1 else 's'})  → tree('{group}', '{folder}')")
        else:
            lines += [f"  {i}" for i in sorted(items)]
    lines.append("  → fetch <path> to pull any file; tree('%s', '<folder>') to expand a "
                 "collapsed folder one level; canon('%s') for a full folder listing." % (group, group))
    return "\n".join(lines)


def _snapshot_sections(project):
    """{label: {"hash", "served_at"}} for every document boot ACTUALLY served in full (boot counts as a serve: served_at 0).
    A stubbed or index-only document is skipped, so the first anchor serves it in full. One extra read of the layer is accepted."""
    seen, stubs = {}, _stub_list(project)
    floor_rels = _floor_rels(UNIVERSAL) if _boot_index_on() else None

    def take(group, rel, body):
        seen[f"{group}/{rel}"] = {"hash": _section_hash(body), "served_at": 0}
        if _should_section(rel):
            for key, _h, _d, raw in _sections(body):
                seen[f"{group}/{rel}#{key}"] = {"hash": _section_hash(raw), "served_at": 0}

    try:
        for rel, body in _dump_folder(UNIVERSAL, ".", skip_changelog=True):
            if (rel not in floor_rels) if floor_rels is not None else Path(rel).name.upper() in stubs:
                continue
            take(UNIVERSAL, rel, body)
    except Exception:
        pass
    if fdir := (_group(project) or {}).get("foundation_dir"):
        try:
            for rel, body in _dump_folder(project, fdir, skip_changelog=True):
                take(project, rel, body)
        except Exception:
            pass
    return seen


def _boot_args(project, sid):
    return f"'{project}', sid='{sid}'"


def boot(project: str, part: int = 1, sid: str = "", session: str = "", arc: str = "", what_for: str = "") -> str:
    """Ignite a session for a project. Returns, in one call: that project's BOOT.md
    ignition text, the full contents of its foundation docs, and the shared universal
    layer (rules + infra, minus CHANGELOG). Read all of it, then follow the BOOT.md
    sequence. `project` is a group key (e.g. 'sample'). Fails loud if the project has
    no BOOT.md yet.

    A result longer than the delivery ceiling arrives in PARTS. Part 1 prints
    `Next: boot('<project>', sid='<sid>', part=2)` — call exactly that. Parts ≥2
    are pure re-slices of the part-1 text. You have not booted until you have read every
    part. The session is the one this connection initialized: boot attaches to it and
    prints its id.

    DECLARE ONCE, AT BOOT: `session`, `arc` and `what_for` are recorded as this session's
    declaration (add seat and instance with declare()), and the payload opens with the
    declaration block. Never refuses to boot: a declaration that cannot be stored is a
    warning line in the payload."""
    canon_serve.STAMP[0]("boot")                                 # the session store's stamp stays loud
    soft = []
    try:
        canon_serve.DECL_STAMP[0]("boot")
    except (canon_decls.DeclError, canon_decls.StoreError, OSError) as exc:
        soft.append(f"⚠ DECLARATION ACTIVITY NOT STAMPED — {exc}")       # boot never refuses; an ordinary tool's failed stamp is loud
    verified = canon_sessions.CURRENT.get()
    if verified is None:
        return "ERROR: boot needs a verified session: initialize, then send Mcp-Session-Id with its credential."
    try:
        part = int(part)
    except (TypeError, ValueError):
        return f"ERROR: part must be an integer (got {part!r})."
    if part == 1:
        _parts.pop((verified, "boot"), None)      # a new part 1 retires the old cache, even if it errors or fits one part (P37-6 R35)
    g = _group(project)
    if g is None:
        return f"ERROR: unknown project '{project}'. Use 'allow' to see groups."
    if part != 1:
        cached = _parts.get((verified, "boot"))
        if cached is None:
            return (f"ERROR: no part-1 delivery on record for sid '{verified}' (boot) — either part 1 "
                    f"was never served on this sid, or its result fit in one part and was never "
                    f"cached. Call boot({_boot_args(project, verified)}, part=1).")
        return _deliver(cached, "boot", _boot_args(project, verified), part)
    boot_doc = g.get("boot_doc")
    if not boot_doc:
        return f"ERROR: project '{project}' has no boot_doc configured."
    boot_path = Path(g["root"]) / boot_doc
    if not boot_path.is_file():
        return (f"ERROR: BOOT.md for '{project}' not found at {boot_path}. "
                f"(Create it, or this project isn't bootable yet.)")
    out = ["===== IGNITION (BOOT.md) =====\n", _banner(boot_path) + boot_path.read_text(encoding="utf-8", errors="replace")]
    stubs = _stub_list(project)
    out.extend(_universal_layer(project, "\n\n===== UNIVERSAL LAYER (shared) ====="))
    fdir = g.get("foundation_dir")
    out.append(f"\n\n===== FOUNDATION ({project}) =====")
    if fdir:
        any_found = False
        for rel, body in _dump_folder(project, fdir, skip_changelog=True):
            any_found = True
            out.append(f"\n----- {rel} -----\n{_banner(Path(g['root']) / rel)}{body}")
        if not any_found:
            out.append(f"\n(no foundation docs found at {Path(g['root']) / fdir})")
    else:
        out.append("\n(no foundation_dir configured for this project)")
    out.append("\n\n===== NEXT (follow the BOOT.md sequence) =====")
    out.append("· CHANGELOG: entries are per-session files in canon/changelog/ named "
               "YYYY-MM-DD_S##_<slug>.md (date-first, so a name-sort is a date-sort). "
               "READ THE 3 NEWEST IN FULL. STUB the 4th and 5th (headings only — enough "
               "to know what they were about; fetch one in full only if a thread traces "
               "back to it). Ignore older entries unless canon points at them. Read "
               "canon/changelog/_README.md for the format. Do the same for the universal "
               "CHANGELOG if one exists.")
    out.append("· If your ignition names a track contract, fetch it now, before the handoff.")
    out.append(f"· Then: canon('{project}') for the canon list, handoff('{project}') for "
               f"the latest handoff, then fetch the canon files it references.")
    out.append("· Then MOVE 0: verify against live — confirm the handoff's claimed "
               "landings/commits actually show via fetch or git before building on them. "
               "No CDN/codeload freshness check; the librarian reads live disk, save-is-live.")
    if _boot_index_on():
        out.append("· NOTE: universal docs marked [INDEX — not loaded] above were NOT loaded — "
                   "only their one-line description. The anchor floor was served whole. Fetch "
                   "any other universal doc in full before relying on it.")
    elif stubs:
        out.append("· NOTE: any universal doc marked [STUBBED] above was NOT fully loaded. "
                   "Its headings show its shape. If your task enters its domain, fetch it "
                   "in full before relying on it.")
    out.append("\n\n" + _group_digest())
    out.append("\n" + _project_tree(project))
    seen = _snapshot_sections(project)
    out.append(f"\n\n===== SESSION ID: {verified} =====\n"
               f"Carry this id for the whole session. Re-anchor with: anchor('{verified}')\n"
               f"It is the ONLY argument anchor takes — anchor('{project}') serves the floor but "
               f"tracks no session. {len(seen)} sections fingerprinted at boot; "
               f"a later anchor re-serves only what CHANGED, plus the floor.")
    STORE[0].update(verified, lambda rec: rec.update(project=project, seen=seen, set=None, anchors=0))
    decl = canon_decls.boot_declaration(verified, session, arc, what_for) + soft
    text = "\n".join(decl) + "\n" + "\n".join(out)
    if len(text) > _max_part_chars():
        _remember(verified, "boot", text)
    return _deliver(text, "boot", _boot_args(project, verified), 1)
