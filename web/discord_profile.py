"""A bot's own profile on Discord: its name, picture, banner and description.

The dashboard talks to Discord directly, so a bot that is stopped or cannot
connect can still be edited. Discord splits a profile over two objects: the
description belongs to the application, everything else to its bot user.
"""

import re

import httpx

API_BASE = "https://discord.com/api/v10"
CDN_BASE = "https://cdn.discordapp.com"

MAX_IMAGE_BYTES = 10 * 1024 * 1024
_IMAGE = re.compile(r"data:image/(?:png|jpeg|gif);base64,[A-Za-z0-9+/]+={0,2}")

USER_FIELDS = ("username", "avatar", "banner")

_TOO_FAST = {
    "username": "Discord limits how often a bot's name can change, and this bot has reached that limit. "
                "The name was not changed. Wait at least an hour, then try again.",
    "avatar": "Discord limits how often a picture can change, and this bot has reached that limit. "
              "Wait a while, then try again.",
    "banner": "Discord limits how often a banner can change, and this bot has reached that limit. "
              "Wait a while, then try again.",
}


class DiscordError(Exception):
    """Discord refused. `fields` says why for each value it named."""

    def __init__(self, message: str, fields: dict[str, str] | None = None):
        super().__init__(message)
        self.fields = fields or {}


def check_image(value: str) -> str | None:
    """What is wrong with an image sent by the browser, or None."""
    if len(value) > MAX_IMAGE_BYTES * 4 // 3 + 64:
        return "This image is larger than 10 MB."
    if not _IMAGE.fullmatch(value):
        return "Use a PNG, JPEG or GIF image."
    return None


def _wait_text(seconds) -> str:
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return "a while"
    if seconds < 60:
        return "a minute"
    minutes = int(seconds // 60) + 1
    if minutes < 60:
        return f"{minutes} minutes"
    hours = -(-minutes // 60)
    return "an hour" if hours == 1 else f"{hours} hours"


def _field_errors(errors) -> dict[str, str]:
    found = {}
    for field, detail in (errors.items() if isinstance(errors, dict) else ()):
        reasons = detail.get("_errors") if isinstance(detail, dict) else None
        if not reasons:
            continue
        if any(str(r.get("code", "")).endswith("RATE_LIMIT") for r in reasons) and field in _TOO_FAST:
            found[field] = _TOO_FAST[field]
        else:
            found[field] = " ".join(str(r.get("message", "")) for r in reasons).strip() or "Discord refused this."
    return found


async def _request(client: httpx.AsyncClient, token: str, method: str, path: str, body: dict | None = None) -> dict:
    try:
        response = await client.request(
            method, f"{API_BASE}{path}", json=body, headers={"Authorization": f"Bot {token}"}
        )
    except httpx.TimeoutException as e:
        raise DiscordError("Discord did not answer in time. Reload this page to see what was saved.") from e
    except httpx.HTTPError as e:
        raise DiscordError("Could not reach Discord. Try again.") from e

    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}

    if response.is_success:
        return data
    if response.status_code == 401:
        raise DiscordError("Discord rejected this bot's token. Enter a new one under API & System.")
    if response.status_code == 429:
        wait = _wait_text(data.get("retry_after") or response.headers.get("Retry-After"))
        raise DiscordError(f"Too many changes in a short time. Discord asks to wait {wait}, then try again.")
    raise DiscordError(
        data.get("message") or f"Discord returned HTTP {response.status_code}.",
        _field_errors(data.get("errors")),
    )


async def _patch(client, token: str, path: str, changes: dict) -> tuple[dict | None, dict[str, str]]:
    """Save what Discord accepts, and say why it refused the rest.

    Discord refuses a request as a whole, so without the second attempt a name
    that was changed too often would keep a new picture from being saved.
    """
    changes, refused = dict(changes), {}
    while changes:
        try:
            return await _request(client, token, "PATCH", path, changes), refused
        except DiscordError as e:
            named = {field: text for field, text in e.fields.items() if field in changes}
            if not named:
                return None, {**refused, **dict.fromkeys(changes, str(e))}
            refused.update(named)
            for field in named:
                del changes[field]
    return None, refused


def image_url(kind: str, user: dict, size: int) -> str | None:
    image = user.get(kind)
    if not image:
        return None
    extension = "gif" if image.startswith("a_") else "png"
    return f"{CDN_BASE}/{kind}s/{user.get('id')}/{image}.{extension}?size={size}"


def user_part(user: dict) -> dict:
    return {
        "username": user.get("username", ""),
        "avatar_url": image_url("avatar", user, 256),
        "banner_url": image_url("banner", user, 1024),
    }


async def read(token: str) -> tuple[dict, dict]:
    """The bot user as Discord sends it, and the profile to show."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        user = await _request(client, token, "GET", "/users/@me")
        application = await _request(client, token, "GET", "/applications/@me")
    return user, {**user_part(user), "description": application.get("description") or ""}


async def save(token: str, changes: dict) -> tuple[dict | None, dict, dict[str, str]]:
    """Returns the changed bot user if any, what was saved, and what was refused."""
    user_changes = {k: v for k, v in changes.items() if k in USER_FIELDS}
    saved, user = {}, None

    # Long enough for a large picture on a slow connection.
    async with httpx.AsyncClient(timeout=60.0) as client:
        user, refused = await _patch(client, token, "/users/@me", user_changes)
        if user is not None:
            saved.update(user_part(user))
        if "description" in changes:
            application, errors = await _patch(
                client, token, "/applications/@me", {"description": changes["description"]}
            )
            refused.update(errors)
            if application is not None:
                saved["description"] = application.get("description") or ""
    return user, saved, refused
