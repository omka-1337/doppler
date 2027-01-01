"""Pictures uploaded in a plugin's settings form.

The settings table holds text, so it only gets the path of a picture. The files
are kept apart from the plugin's ``data_dir``, which is the plugin's to fill and
to clear, but in the bot's data directory, so a backup includes them.
"""

import base64
import binascii
import hashlib
from pathlib import Path
from typing import Any

from dopplerbot.database import SAVEDATA_DIR

MAX_IMAGE_BYTES = 10 * 1024 * 1024

# The largest request the dashboard passes on to the bot: one such picture as
# base64, with room for what is sent along with it.
MAX_BODY_BYTES = 15 * 1024 * 1024

FOLDER = "setting_images"


class ImageError(Exception):
    """Not a picture that can be saved; the message is shown to the operator."""


def _suffix(data: bytes) -> str | None:
    """By content: a name or a declared type can say anything."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _bytes_of(value: Any) -> bytes:
    if isinstance(value, Path):
        return value.read_bytes()
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str) and value.startswith("data:image/"):
        try:
            return base64.b64decode(value.partition(",")[2], validate=True)
        except binascii.Error:
            pass
    raise ImageError("This is not an image.")


def save(plugin_id: str, owner: str, value: Any) -> str:
    """Store a picture in place of the owner's last one; returns what to store.

    Takes the bytes, a path or a ``data:`` URL. Nothing, as None or "", removes it.
    """
    data = _bytes_of(value) if value else b""
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageError("This image is larger than 10 MB. Choose a smaller one.")
    suffix = _suffix(data)
    if data and not suffix:
        raise ImageError("Use a PNG, JPEG, GIF or WebP image.")

    folder = SAVEDATA_DIR / FOLDER / plugin_id
    # A new name for every picture, so that nothing keeps showing the last one.
    name = f"{owner}.{hashlib.sha256(data).hexdigest()[:16]}{suffix}" if data else ""
    if data:
        folder.mkdir(parents=True, exist_ok=True)
        partial = folder / f"{name}.tmp"
        partial.write_bytes(data)
        partial.replace(folder / name)
    for old in folder.glob(f"{owner}.*"):
        if old.name != name:
            old.unlink(missing_ok=True)
    return f"{FOLDER}/{plugin_id}/{name}" if data else ""


def find(stored: str | None) -> Path | None:
    """The file of a stored picture, or None if there is none."""
    if not stored:
        return None
    path = (SAVEDATA_DIR / stored).resolve()
    inside = path.is_relative_to((SAVEDATA_DIR / FOLDER).resolve())
    return path if inside and path.is_file() else None
