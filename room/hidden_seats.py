"""Presentation-only removed relay participants (oc#222). A name here is hidden from the roster and refused as a room-origin
say/ask recipient; its relay declaration, files and history are untouched. Only `seat op=restore` lifts it."""
import threading

from . import config, jsonstore

PATH = config.STATE / "hidden_seats.json"
_lock = threading.Lock()


def load(path=None):
    return {name for name, hidden in jsonstore.load(path or PATH).items()
            if isinstance(name, str) and hidden is True}


def set_hidden(name, hidden, path=None):
    path = path or PATH
    with _lock:
        names = load(path)
        if hidden:
            names.add(name)
        else:
            names.discard(name)
        jsonstore.write_atomic(path, {n: True for n in sorted(names)})
    return hidden
