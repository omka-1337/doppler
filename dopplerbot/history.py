"""Who changed what in the dashboard, and when.

One file for the whole install, ``savedata/history.jsonl``, with a line for each
change. The dashboard is the only one that writes it. Like the staff list it is
not part of a backup: restoring one is itself something to find in here.

Tokens, keys and texts must not be passed to ``add()``. What it is given is kept
as it is, and stays after the setting itself has changed.
"""

import json
import logging
import secrets
import time

from dopplerbot import instances

log = logging.getLogger("history")

FILENAME = "history.jsonl"
# A full file becomes this one and replaces the one before it, so there is always
# at least a full file's worth of history, and never more than two.
OLDER_FILENAME = "history.old.jsonl"
MAX_BYTES = 2 * 1024 * 1024

MAX_TEXT = 300
MAX_DETAILS = 40

# When something marked as repetitive was last written down.
REPEAT_SECONDS = 60.0
_recent: dict[tuple, float] = {}


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def add(person: dict | None, role: str, text: str, details: list[str] = (), *,
        bot_id: str = "", bot_name: str = "", repetitive: bool = False) -> None:
    """Write down one change that has been made.

    ``person`` has an id and a name, or is None while there is no login yet.
    Something ``repetitive`` is written down once a minute at most.

    Never raises for a full or read-only disk: the change has already happened,
    and reporting it as failed would be wrong.
    """
    person = person or {"id": "", "name": ""}
    details = [_short(line) for line in details]
    if len(details) > MAX_DETAILS:
        details = [*details[:MAX_DETAILS], f"and {len(details) - MAX_DETAILS} more"]

    if repetitive:
        now, key = time.monotonic(), (person["id"], bot_id, text, *details)
        for old in [k for k, at in _recent.items() if now - at >= REPEAT_SECONDS]:
            del _recent[old]
        if key in _recent:
            return
        _recent[key] = now

    line = json.dumps({
        "id": secrets.token_hex(8),
        "at": int(time.time()),
        "user_id": person["id"],
        "user": _short(person["name"]),
        "role": role,
        "bot": bot_id,
        "bot_name": _short(bot_name),
        "text": _short(text),
        "details": details,
    }, ensure_ascii=False) + "\n"

    path = instances.SAVEDATA_ROOT / FILENAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= MAX_BYTES:
            path.replace(path.with_name(OLDER_FILENAME))
        with path.open("a+b") as f:
            if f.tell():
                # A line cut short when the machine went down must not take this
                # one with it.
                f.seek(-1, 2)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write(line.encode("utf-8"))
    except OSError as e:
        log.error("Could not write the activity history: %s", e)


def load() -> list[dict]:
    """Every change that is still on record, the latest first."""
    entries = []
    for name in (OLDER_FILENAME, FILENAME):
        try:
            text = (instances.SAVEDATA_ROOT / name).read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        for line in text.split("\n"):
            try:
                entry = json.loads(line)
            except ValueError:  # cut short when the machine went down
                continue
            if isinstance(entry, dict) and "id" in entry:
                entries.append(entry)
    entries.reverse()
    return entries
