"""Which Discord servers this bot serves, and what is on in each of them.

A bot always has a **main server**: the first one it joined, stored as
``home_guild_id``. Dashboard logins are checked against it, plugins that know
nothing about servers run only there, and its plugin settings are the ones in
the ``settings`` table, where they were before a bot could serve more than one.

By default that is the only server, and the bot leaves any other. With
``multi_server`` on it stays, and every other server gets settings of its own in
``guild_settings``. A plugin does nothing there until it is switched on for that
server, so being invited somewhere changes nothing by itself.

Kept in memory because events have to be judged without waiting for the
database. ``load()`` reads it again.
"""

import logging

import discord

from dopplerbot.database import get_guild_category, get_settings, set_guild_setting, set_settings

log = logging.getLogger("servers")

HOME_KEY = "home_guild_id"
SEVERAL_KEY = "multi_server"

# Category of guild_settings that says which plugins are on in a server.
PLUGINS_CATEGORY = "Plugins"

_home_id: int | None = None
_home_invalid = False
_several = False
_switched_on: set[tuple[int, str]] = set()


async def load() -> None:
    global _home_id, _home_invalid, _several, _switched_on
    raw = (await get_settings(HOME_KEY, "", category="Main") or "").strip()
    _home_id = int(raw) if raw.isdecimal() else None
    _home_invalid = bool(raw) and _home_id is None
    if _home_invalid:
        log.error("Invalid %s setting: %r", HOME_KEY, raw)
    _several = (await get_settings(SEVERAL_KEY, "", category="Main")) == "true"
    _switched_on = {
        (int(guild_id), plugin_id)
        for guild_id, plugin_id, value in await get_guild_category(PLUGINS_CATEGORY)
        if value == "true"
    }


def home_id() -> int | None:
    return _home_id


def home_is_undecided() -> bool:
    """No main server yet, so the first one the bot is in becomes it."""
    return _home_id is None and not _home_invalid


async def set_home(guild_id: int) -> None:
    await set_settings(HOME_KEY, str(guild_id), "Main")
    await load()


def is_home(guild_id: int) -> bool:
    """Whether this is the main server. Until there is one, any server is."""
    return _home_id is None or guild_id == _home_id


def allows_several() -> bool:
    return _several


async def allow_several(allowed: bool) -> None:
    await set_settings(SEVERAL_KEY, "true" if allowed else "false", "Main")
    await load()


def may_stay(guild_id: int) -> bool:
    return is_home(guild_id) or _several


def is_switched_on(plugin_id: str, guild_id: int) -> bool:
    """The switch of a server other than the main one."""
    return (guild_id, plugin_id) in _switched_on


async def switch(plugin_id: str, guild_id: int, on: bool) -> None:
    await set_guild_setting(guild_id, plugin_id, "true" if on else "false", PLUGINS_CATEGORY)
    if on:
        _switched_on.add((guild_id, plugin_id))
    else:
        _switched_on.discard((guild_id, plugin_id))


def guild_id_of(*args) -> int | None:
    """The server an event is about, from whatever discord.py passes with it."""
    for arg in args:
        if isinstance(arg, (list, tuple)):
            arg = arg[0] if arg else None
        if arg is None or isinstance(arg, (str, int, float)):
            continue
        found = _guild_id(arg)
        if found is None:
            # A reaction has a message, a thread member a thread, and an event
            # of the music library a player.
            for owner in ("message", "thread", "player"):
                found = _guild_id(getattr(arg, owner, None))
                if found is not None:
                    break
        if found is not None:
            return found
    return None


def _guild_id(obj) -> int | None:
    if isinstance(obj, discord.Guild):
        return obj.id
    guild_id = getattr(obj, "guild_id", None) or getattr(getattr(obj, "guild", None), "id", None)
    return guild_id if isinstance(guild_id, int) else None
