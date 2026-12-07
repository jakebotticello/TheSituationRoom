"""A room's own full copy of the universal canon snapshot (P21-5, switchboard contract §5).

    sync(room_home, fetch)        copy one whole verified snapshot into <room_home>\\universal\\ and select it
    local(room_home)              -> {id, dir, table}: the copy a boot or an anchor may read, verified, or SnapshotError
    freshness(info)               the one plain line a manifest or an anchor serve carries

`fetch()` -> (table, bodies): the machine store's selected snapshot, however it arrives (the CLI reads the machine store off
disk; the real loopback fetch with a room token is added once the switchboard issues tokens). The copy is re-derived from the
bytes: the table's id must be the hash of what arrived, every body must match its row, and the whole set goes through the same
verification as the machine store before anything is selected. A failed or interrupted sync leaves the previous copy selected.
Boot and anchor read only local(); they never call fetch.
"""
import pathlib

from . import universal_snapshot as snap


def root_of(room_home):
    return pathlib.Path(room_home) / "universal"


def machine_fetch(machine_root):
    """A fetch over the machine store on disk -> (table, bodies) of its selected snapshot."""
    got = snap.current(machine_root)
    return got["table"], {f["name"]: (pathlib.Path(got["dir"]) / f["name"]).read_bytes() for f in got["table"]["files"]}


def sync(room_home, fetch):
    """-> the room copy's verified table. Refuses, by name, a table that is not the hash of the bytes sent or a body that does
    not match its row, before anything is written."""
    table, bodies = fetch()
    if not isinstance(table, dict) or not isinstance(bodies, dict):
        raise snap.SnapshotError("the fetch did not return a table and bodies")
    rows = {f.get("name"): f for f in table.get("files") or [] if isinstance(f, dict)}
    if set(rows) != set(bodies):
        raise snap.SnapshotError(f"the fetched bodies {sorted(bodies)} are not the table's {sorted(rows)}")
    for name, data in bodies.items():
        if not isinstance(data, bytes) or snap._entry(name, data) != rows[name]:
            raise snap.SnapshotError(f"{name}: does not match the fetched table")
    if table.get("id") != snap.snapshot_id(list(rows.values())):
        raise snap.SnapshotError(f"the fetched id {table.get('id')} is not the hash of its table")
    return snap.publish(root_of(room_home), bodies, str(table.get("source", "")), str(table.get("applied_utc", "")))


def local(room_home):
    return snap.current(root_of(room_home))


def freshness(info):
    """The line boot and anchor say: which snapshot, applied when, and that the room does not know whether a newer one exists."""
    t = info["table"]
    return (f"Universal canon: snapshot {t['id']}, applied {t['applied_utc']}. Freshness unknown: this room does not ask "
            f"whether a newer one exists.")
