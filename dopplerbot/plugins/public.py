"""Which plugins' public pages are on: the ones anyone with the link can read.

Off until an owner turns one on, for each server separately. Stored next to the
plugin switches: the main server's in ``settings``, the others' in
``guild_settings``. Here ``None`` is the main server, as it is everywhere the
dashboard asks about one.
"""

from dopplerbot import instances
from dopplerbot.database import (
    get_guild_category,
    get_guild_settings,
    get_settings,
    set_guild_setting,
    set_settings,
)

CATEGORY = "PublicPages"


async def is_on(plugin_id: str, guild_id: int | None) -> bool:
    if guild_id is None:
        return await get_settings(plugin_id, "", category=CATEGORY) == "true"
    return (await get_guild_settings(guild_id, CATEGORY)).get(plugin_id) == "true"


async def switch(plugin_id: str, guild_id: int | None, on: bool) -> None:
    value = "true" if on else "false"
    if guild_id is None:
        await set_settings(plugin_id, value, CATEGORY)
    else:
        await set_guild_setting(guild_id, plugin_id, value, CATEGORY)


async def forget(plugin_id: str) -> None:
    """Turn it off everywhere, so that a plugin installed again starts private."""
    if await is_on(plugin_id, None):
        await switch(plugin_id, None, False)
    for guild_id, key, value in await get_guild_category(CATEGORY):
        if key == plugin_id and value == "true":
            await switch(plugin_id, int(guild_id), False)


def address(plugin_id: str, guild_id: int | None) -> str:
    """The page's path on the dashboard."""
    path = f"/public/{instances.CURRENT_BOT_ID}/{plugin_id}"
    return path if guild_id is None else f"{path}/server/{guild_id}"
