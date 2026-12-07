"""Read-only progress reminders from explicit DB keys or file prose; never completion."""
import hashlib
import json
import re

KEY = re.compile(r"(?<![\w.#-])([\w.-]+)#([\w-]+(?:/#[\w-]+)*)(?![\w#-])")


def _keys(text):
    return {owner + "#" + part for owner, chain in KEY.findall(text) for part in chain.split("/#")}


def _validate(document, db_keys=False):
    if not isinstance(document, dict) or not isinstance(document.get("phases"), list):
        raise ValueError("phases must be a list")
    for phase in document["phases"]:
        if not isinstance(phase, dict) or type(phase.get("id")) is not int \
                or not isinstance(phase.get("observations"), list):
            raise ValueError("each phase needs an integer id and observations list")
        for item in phase["observations"]:
            if not isinstance(item, dict) or any(not isinstance(item.get(k), str)
                                                 for k in ("name", "description", "acceptance")):
                raise ValueError("each observation needs name, description and acceptance text")
        if not db_keys:
            if not isinstance(phase.get("gated", []), list):
                raise ValueError("gated must be a list")
            for item in phase.get("gated", []):
                if not isinstance(item, dict) or any(not isinstance(item.get(k), str) for k in ("key", "name", "trigger")):
                    raise ValueError("each gated home needs key, name and trigger text")
    if not isinstance(document.get("observed", []), list):
        raise ValueError("observed must be a list")
    for item in document.get("observed", []):
        if not isinstance(item, dict) or type(item.get("phase")) is not int or not isinstance(item.get("observation"), str):
            raise ValueError("each observed entry needs a phase and exact observation text")


def project(document, arc, items, changes, db_keys=False):
    """Pure projection over one arc's folded board and change rows. File-only rows cannot be associated."""
    _validate(document, db_keys=db_keys)
    observed = {(o["phase"], o["observation"]) for o in document.get("observed", [])}
    effective = {(o["phase"], o["observation"]): o for o in document.get("observed", [])}
    homes = {}
    for phase in document["phases"]:
        for number, item in enumerate(phase["observations"], 1):
            home = {"phase": phase["id"], "item": number, "match": "candidate", "acceptance": item["acceptance"],
                    "observed": (phase["id"], item["acceptance"]) in observed}
            if db_keys:
                keys = item.get("board_keys")
                if not isinstance(keys, list) or not all(isinstance(k, str) and KEY.fullmatch(k) for k in keys):
                    raise ValueError("board_keys must be a list of explicit keys")
                ruling = effective.get((phase["id"], item["acceptance"]))
                parked = bool(ruling and ruling.get("deferred"))
                home.update(match="mapped", item_id=item["item_id"], revision=item["revision"],
                            observed=bool(ruling) and not parked, parked=parked)
            else:
                keys = _keys(item["name"] + " " + item["description"])
            for key in keys:
                homes.setdefault(key, []).append(home)
        for item in [] if db_keys else phase.get("gated", []):
            homes.setdefault(item["key"], []).append({"phase": phase["id"], "match": "gated", "trigger": item["trigger"]})
    by_key = {i["key"]: i for i in items if i.get("project") == arc and i.get("section") in ("tobuild", "deferred", "built")}
    landed, file_only = {}, []
    for row in changes:
        if not row.get("sha"):
            continue
        if not row.get("key"):
            file_only.append(row)
        else:
            landed.setdefault(row["key"], []).append({"id": row["id"], "sha": row["sha"]})
    entries = []
    for key in sorted(by_key.keys() | landed.keys()):
        item, matches = by_key.get(key, {}), homes.get(key, [])
        state, joins = item.get("section", "no board row"), landed.get(key, [])
        activity = "landed" if joins else "built" if state == "built" else "open"
        attention = ""
        if not matches:
            attention = f"{activity} unmatched candidate"
        elif activity != "open":
            if any(h["match"] in ("candidate", "mapped") and not h["observed"] for h in matches):
                attention = f"{activity} unobserved {'mapped home' if db_keys else 'candidate'}"
            elif any(h["match"] == "gated" for h in matches):
                attention = "gated home; parked"
        if db_keys and any(h.get("parked") for h in matches):
            attention = (attention + "; " if attention else "") + "deferred home; parked"
        entries.append({"key": key, "state": state, "homes": matches, "attention": attention,
                        "landings": joins, "board_refs": [e["id"] for e in item.get("events", [])]})
    return {"entries": entries, "file_only": file_only}


def capture(path, arc, items, changes):
    """Read the canonical file once; hash and project those exact bytes, or explicitly report unavailable."""
    sha = None
    try:
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        return dict(project(json.loads(raw), arc, items, changes), sha256=sha, error=None)
    except (OSError, ValueError, TypeError) as e:
        return {"entries": [], "file_only": [], "sha256": sha, "error": f"{type(e).__name__}: {e}"}


def _clip(text, size):
    return " ".join(str(text).split())[:size]


def summary(result, source, limit=1024, attention_only=False):
    """One bounded summary: total/shown/omitted, source/hash pointer and visible file-only limitation."""
    source = _clip(source, 160)
    provenance = result.get("source", {})
    is_db = provenance.get("kind") == "db"
    pointer = (f"DB version {provenance.get('version', 'unavailable')} · "
               f"phase cursor room:{provenance.get('cursor', 'unavailable')} · "
               f"requested cutoff room:{provenance.get('cutoff', 'unavailable')}" if is_db else
               f"phases sha256 {result.get('sha256') or 'unavailable'}")
    if result.get("error"):
        return (f"Ledger candidates: unavailable · {_clip(result['error'], 240)}\n"
                f"source {source} · {pointer}")
    entries = [r for r in result["entries"] if not attention_only or r["attention"]]
    entries.sort(key=lambda r: (0 if r["landings"] else 1 if r["state"] == "built" else 2, r["key"]))
    total = len(entries)
    window = result.get("window")
    since = ("" if not window else f" since g{window['gen']}" if window["gen"] is not None else " since the log start")
    file_only = len(result["file_only"])
    if window and not total and not file_only:
        return f"Ledger candidates: 0{since}"
    tail = ((f"file-only landed rows {file_only}: no board key; not associated. " if file_only or not window else "")
            + f"source {source} · {pointer}. Advisory; "
            + ("explicit DB keys map homes, not completion. " if is_db else
               "prose homes are heuristic candidates, not completion. ")
            + "Repeat joins may repeat advisories.")
    lines = []
    # Reserve the complete denominator and source pointer before filling the row budget.
    used = len((f"Ledger candidates: {total} total; {total} shown; {total} omitted{since}\n\n" + tail).encode())
    for row in entries:
        homes = []
        for h in row["homes"]:
            if h["match"] == "mapped":
                state = "parked" if h["parked"] else "observed entry" if h["observed"] else "unobserved"
                homes.append(f"mapped {h['item_id']} revision {h['revision']} ({state})")
            elif h["match"] == "candidate":
                homes.append(f"candidate phase {h['phase']}, JSON ordinal {h['item']} ({'observed entry' if h['observed'] else 'unobserved'})")
            else:
                homes.append(f"gated P{h['phase']} (parked)")
        home_text = "; ".join(homes)
        refs = [f"{r['id']}@{r['sha']}" for r in row["landings"]] or row["board_refs"][-1:]
        line = (f"- {_clip(row['key'], 80)} · {row['attention'] or 'candidate home reminder'} · "
                f"{_clip(home_text or 'no home matched', 180)} · {_clip(', '.join(refs), 100)}")
        size = len(line.encode()) + 1
        if used + size > limit:
            break
        lines.append(line)
        used += size
    return "\n".join([f"Ledger candidates: {total} total; {len(lines)} shown; {total - len(lines)} omitted{since}",
                      *lines, tail])
