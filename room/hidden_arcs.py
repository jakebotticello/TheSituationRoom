"""Presentation-only hidden arcs. Relay files, project records and history are untouched."""
import threading

from . import config, jsonstore

PATH = config.STATE / "hidden_arcs.json"
_lock = threading.Lock()


def load(path=None):
    return {arc for arc, hidden in jsonstore.load(path or PATH).items()
            if isinstance(arc, str) and hidden is True}


def set_hidden(arc, hidden, path=None):
    path = path or PATH
    with _lock:
        arcs = load(path)
        if hidden:
            arcs.add(arc)
        else:
            arcs.discard(arc)
        jsonstore.write_atomic(path, {name: True for name in sorted(arcs)})
    return hidden
