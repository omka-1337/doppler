"""Whether this bot sees members' online status and activity.

That is Discord's presence intent. It is off by default, and needs two things: the
switch in the dashboard, and Discord's own switch on the application's page in the
Developer Portal. A bot that asks for it without the second is refused by Discord
and would never come online. So Discord is asked first, and a bot that is not
allowed starts without it.

What a bot wants to see is settled when it connects, so changing the switch takes
a restart.
"""

import logging

import httpx

from dopplerbot.database import get_settings, set_settings

log = logging.getLogger("presence")

KEY = "online_status"

# Of an application's flags: allowed for a verified bot, and for any other.
FLAGS = (1 << 12) | (1 << 13)

APPLICATION_URL = "https://discord.com/api/v10/applications/@me"


async def is_switched_on() -> bool:
    return (await get_settings(KEY, "", category="Main")) == "true"


async def switch(on: bool) -> None:
    await set_settings(KEY, "true" if on else "false", "Main")


async def is_allowed(token: str) -> bool | None:
    """Whether Discord's switch is on. None if Discord does not say."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                APPLICATION_URL, headers={"Authorization": f"Bot {token}"}, timeout=10.0
            )
        response.raise_for_status()
        flags = response.json().get("flags")
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Could not ask Discord about the Presence Intent: %s", e)
        return None
    return bool(flags & FLAGS) if isinstance(flags, int) else None


async def should_ask_for(token: str) -> bool:
    """Whether to connect with the intent."""
    if not await is_switched_on():
        return False
    # Without an answer it is asked for: if that turns out wrong, the bot is
    # started again and asks again. Leaving it out would go unnoticed.
    if await is_allowed(token) is not False:
        return True
    log.warning(
        "Online status is switched on, but the Presence Intent is off in the Discord "
        "Developer Portal. Starting without it."
    )
    return False
