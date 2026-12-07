"""P52-2: the Code Map's asset files. The bytes are judged (size, and the declared media type against the image type
read from them), hashed and published under <ATTACHMENTS>/codeboard before anything refers to them. There is no delete
here: history and shares keep their references, and disposal is the room's governed delete.

    codeboard_assets.publish(data, media_type)   -> {id, sha256, size, mediaType}
    codeboard_assets.read(asset)                 -> the bytes, checked against the asset's sha256

A refusal raises codeboard_model.CodeboardError and names why."""
import hashlib
import os
import secrets

from . import attachments, codeboard_model as model, config

MAX_BYTES = attachments.MAX_BYTES
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}


def sniff(data):
    """The image type the bytes themselves declare, or None. SVG is not taken: it can carry script."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _path(asset):
    return config.ATTACHMENTS / "codeboard" / f"{asset['id']}{EXTENSIONS[asset['mediaType']]}"


def publish(data, media_type):
    """Judge one asset and put its file in place. -> what the caller files. A refusal writes nothing."""
    if not data:
        raise model.CodeboardError("invalid", "an asset cannot be empty")
    if len(data) > MAX_BYTES:
        raise model.CodeboardError("invalid", f"the asset is {len(data)} bytes, over the "
                                              f"{MAX_BYTES // (1024 * 1024)} MB cap")
    kind = sniff(data)
    if kind is None:
        raise model.CodeboardError("invalid", f"the bytes are not one of {', '.join(sorted(EXTENSIONS))}")
    if media_type != kind:
        raise model.CodeboardError("invalid", f"declared '{media_type}', but the bytes are {kind}")
    asset = {"id": secrets.token_hex(16), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
             "mediaType": kind}
    path = _path(asset)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".tmp")
    partial.write_bytes(data)
    os.replace(partial, path)
    return asset


def read(asset):
    """The bytes a filed asset names. A missing or altered file is refused by name, never served."""
    try:
        data = _path(asset).read_bytes()
    except FileNotFoundError:
        raise model.CodeboardError("unavailable", f"asset {asset['id']} has no file") from None
    if hashlib.sha256(data).hexdigest() != asset["sha256"]:
        raise model.CodeboardError("unavailable", f"asset {asset['id']}: the file no longer matches its sha256")
    return data
