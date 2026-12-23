"""One codec for a fold's state, and the digest two states are compared by (G31 slice 1).

The folds hold plain Python values: dict, OrderedDict (an order that is state), set, tuple, list, array('q') and scalars, with
tuple keys. `dump` writes them as tagged JSON so `load` gives back the same types; any other type raises by name, so a fold
that grows a value the codec cannot hold fails at the dump and not at a restore. `digest` is what a checkpoint is compared by:
`canon` sorts what has no order (dict, set) and keeps what has (OrderedDict, list, tuple, array).
"""
import array
import collections
import hashlib
import json


class CodecError(ValueError):
    """A value the codec cannot hold, or a blob that is not one of its own."""


def _enc(x, path):
    if isinstance(x, collections.OrderedDict):
        return {"$o": [[_enc(k, path), _enc(v, f"{path}[{k!r}]")] for k, v in x.items()]}
    if isinstance(x, dict):
        return {"$d": [[_enc(k, path), _enc(v, f"{path}[{k!r}]")] for k, v in x.items()]}
    if isinstance(x, (set, frozenset)):
        return {"$s": [_enc(v, path) for v in x]}
    if isinstance(x, tuple):
        return {"$t": [_enc(v, path) for v in x]}
    if isinstance(x, list):
        return [_enc(v, path) for v in x]
    if isinstance(x, array.array) and x.typecode == "q":
        return {"$a": x.tolist()}
    if x is None or isinstance(x, (str, int, float, bool)):
        return x
    raise CodecError(f"no codec for {type(x).__name__} at {path or 'the top'}")


def _dec(x):
    if isinstance(x, list):
        return [_dec(v) for v in x]
    if isinstance(x, dict):
        if len(x) != 1:
            raise CodecError(f"not a tagged value: {sorted(x)}")
        (tag, body), = x.items()
        if tag in ("$d", "$o"):
            return (collections.OrderedDict if tag == "$o" else dict)((_dec(k), _dec(v)) for k, v in body)
        if tag == "$s":
            return {_dec(v) for v in body}
        if tag == "$t":
            return tuple(_dec(v) for v in body)
        if tag == "$a":
            return array.array("q", body)
        raise CodecError(f"unknown tag {tag!r}")
    return x


def dump(state):
    """-> the JSON text of `state` (a dict of a fold's attributes)."""
    return json.dumps(_enc(state, ""), separators=(",", ":"))


def load(text):
    """-> the dict `dump` was given."""
    try:
        return _dec(json.loads(text))
    except json.JSONDecodeError as e:
        raise CodecError(f"not JSON: {e}") from e


def canon(x):
    """A form two equal states share: dict by key, set by value, OrderedDict and list by order."""
    if isinstance(x, dict):
        # an OrderedDict's order is state (receipts.Keys.seen is trimmed oldest first); a plain dict's is not
        items = list(x.items()) if type(x).__name__ == "OrderedDict" else sorted(x.items(), key=lambda kv: repr(kv[0]))
        return [[canon(k), canon(v)] for k, v in items]
    if isinstance(x, (set, frozenset)):
        return sorted((canon(v) for v in x), key=repr)
    if isinstance(x, (list, tuple, array.array)):
        return [canon(v) for v in x]
    return x


def digest(state):
    """sha256 hex of `state` (a dict of attributes) in its canonical form."""
    return hashlib.sha256(json.dumps(canon(state), sort_keys=True, default=repr).encode("utf-8")).hexdigest()
