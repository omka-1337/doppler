"""Which bots this install runs, and where each one keeps its things.

One process per bot. Settings, plugin state and the main server are all global
to a process by design, so running a second bot means running a second process
with a data directory of its own rather than teaching all of that about several
bots at once. One bot in several servers is a different thing: see servers.py.

The **main** bot is the one from first-run setup. It always exists, keeps the
original paths (``savedata/bot.db``, ``logs/``) and port, and is the one dashboard
logins are checked against. Every other bot is an entry in
``savedata/bots.json``, which the dashboard writes and the supervisor in the bot
container acts on. Of the main bot that file only says whether it is stopped and
when to restart it.
"""

import json
import os
import re
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
SAVEDATA_ROOT = _REPO_ROOT / "savedata"
LOGS_ROOT = _REPO_ROOT / "logs"
REGISTRY_FILE = SAVEDATA_ROOT / "bots.json"

MAIN_BOT_ID = "main"
MAIN_PORT = 8001
FIRST_EXTRA_PORT = 8101

# An added bot's id is its Discord application id. That makes adding the same
# bot twice impossible, and lets a removed bot find its old settings again.
_ID_PATTERN = re.compile(r"^(main|[0-9]{15,22})$")


def is_valid_id(bot_id) -> bool:
    return isinstance(bot_id, str) and bool(_ID_PATTERN.match(bot_id))


# Which bot this process is. The supervisor sets it for each process it starts;
# anything else -- the dashboard included -- speaks for the main bot unless it
# names another one.
CURRENT_BOT_ID = os.getenv("DOPPLER_BOT_ID") or MAIN_BOT_ID
if not is_valid_id(CURRENT_BOT_ID):
    raise RuntimeError(f"Invalid DOPPLER_BOT_ID: {CURRENT_BOT_ID!r}")


@dataclass
class BotInstance:
    id: str
    name: str = ""
    port: int = MAIN_PORT
    enabled: bool = True
    # Bumped to ask the supervisor for a restart, e.g. after a token change.
    revision: int = 0

    @property
    def is_main(self) -> bool:
        return self.id == MAIN_BOT_ID


MAIN_BOT = BotInstance(id=MAIN_BOT_ID)


def savedata_dir(bot_id: str = CURRENT_BOT_ID) -> Path:
    if not is_valid_id(bot_id):
        raise ValueError(f"Invalid bot id {bot_id!r}")
    return SAVEDATA_ROOT if bot_id == MAIN_BOT_ID else SAVEDATA_ROOT / "bots" / bot_id


def log_dir(bot_id: str = CURRENT_BOT_ID) -> Path:
    if not is_valid_id(bot_id):
        raise ValueError(f"Invalid bot id {bot_id!r}")
    return LOGS_ROOT if bot_id == MAIN_BOT_ID else LOGS_ROOT / "bots" / bot_id


def dashboard_path(bot_id: str = CURRENT_BOT_ID) -> str:
    """Prefix of this bot's routes. The main bot's also answer without one."""
    return "" if bot_id == MAIN_BOT_ID else f"/bots/{bot_id}"


def load_all() -> list[BotInstance]:
    """Every bot, the main one first.

    A missing file means there is only that one. An unreadable one raises instead:
    the supervisor would otherwise take a damaged file for "stop everything", and
    the dashboard would overwrite it with an empty list.
    """
    try:
        registry = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
        entries = registry["bots"]
    except FileNotFoundError:
        return [replace(MAIN_BOT)]

    main = registry.get("main", {})
    return [replace(
        MAIN_BOT, enabled=bool(main.get("enabled", True)), revision=int(main.get("revision", 0))
    )] + [
        BotInstance(
            id=entry["id"],
            name=str(entry.get("name", "")),
            port=int(entry["port"]),
            enabled=bool(entry.get("enabled", True)),
            revision=int(entry.get("revision", 0)),
        )
        for entry in entries
        if is_valid_id(entry.get("id")) and entry["id"] != MAIN_BOT_ID
    ]


def find(bot_id: str) -> BotInstance | None:
    return next((b for b in load_all() if b.id == bot_id), None)


def _save(bots: list[BotInstance]) -> None:
    REGISTRY_FILE.parent.mkdir(parents=True, exist_ok=True)
    # Replaced in one step: the supervisor reads this every second and must
    # never catch it half-written.
    staging = REGISTRY_FILE.with_suffix(".tmp")
    registry = {
        "main": next({"enabled": b.enabled, "revision": b.revision} for b in bots if b.is_main),
        "bots": [asdict(b) for b in bots if not b.is_main],
    }
    staging.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
    staging.replace(REGISTRY_FILE)


def add(bot_id: str, name: str) -> BotInstance:
    if not is_valid_id(bot_id) or bot_id == MAIN_BOT_ID:
        raise ValueError(f"Invalid bot id {bot_id!r}")

    bots = load_all()
    if any(b.id == bot_id for b in bots):
        raise ValueError("This bot has already been added.")

    taken = {b.port for b in bots}
    port = next(p for p in range(FIRST_EXTRA_PORT, 65536) if p not in taken)
    # Not zero: removing a bot and adding it straight back has to look like a
    # restart to a supervisor that never saw it gone.
    bot = BotInstance(id=bot_id, name=name, port=port, revision=int(time.time()))
    _save([*bots, bot])
    return bot


def update(bot_id: str, *, enabled: bool | None = None, restart: bool = False,
           name: str | None = None) -> BotInstance:
    bots = load_all()
    bot = next((b for b in bots if b.id == bot_id), None)
    if bot is None:
        raise KeyError(bot_id)

    if enabled is not None:
        bot.enabled = enabled
    if restart:
        bot.revision += 1
    if name is not None:
        bot.name = name
    _save(bots)
    return bot


def remove(bot_id: str) -> None:
    """Forget a bot. Its data directory stays, so adding it back restores it."""
    if bot_id == MAIN_BOT_ID:
        raise ValueError("The main bot cannot be removed.")
    _save([b for b in load_all() if b.id != bot_id])
