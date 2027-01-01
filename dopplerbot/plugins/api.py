"""The surface a plugin is written against.

A plugin imports only from here::

    from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

Two ideas drive the design:

* **Namespaced settings.** A plugin reads and writes its own settings through
  ``ctx.settings``, which is bound to that plugin's id as the settings
  category. It cannot reach the core's keys (the bot token, the session secret)
  or another plugin's keys through this object, and it never touches ``.env``
  or the database module itself.
* **Settings declared in code.** ``Plugin.SETTINGS`` is the single source of
  truth: the dashboard generates the plugin's settings form from it, defaults
  are seeded from it on first load, and reads/writes of an undeclared key are
  rejected -- a typo in a key name becomes an error instead of a setting that
  silently never applies.

This is a namespace boundary, not a security sandbox. A plugin is Python
running in the bot's own process, so it *could* reach anything if it set out
to. The API's job is to make sure a well-behaved plugin never has a reason to
go looking. Treat installing a third-party plugin as running third-party code.
"""

import asyncio
import json
import logging
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

import discord
import httpx

from dopplerbot import ai as core_ai
from dopplerbot import database as core_db
from dopplerbot.ai import AIError  # re-exported for plugins
from dopplerbot.instances import CURRENT_BOT_ID
from dopplerbot import servers
from dopplerbot.database import (
    SAVEDATA_DIR,
    get_guild_settings,
    get_settings,
    get_settings_by_category,
    set_guild_setting,
    set_settings,
)
from dopplerbot.plugins import endpoints as plugin_endpoints
from dopplerbot.plugins import drawing  # noqa: F401  re-exported for plugins
from dopplerbot.plugins import images
from dopplerbot.plugins import trust
from dopplerbot.plugins.db import PluginDatabase
from dopplerbot.plugins.manifest import PluginManifest, ServiceSpec, sidecar_name
from dopplerbot.staff import USER_HEADER, DashboardUser

if TYPE_CHECKING:
    from discord.ext import commands

# What someone sees who uses a leftover button or command of a plugin that is
# switched off in their server.
OFF_HERE = "This is turned off in this server."

_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class SettingType(str, Enum):
    """Field kinds the dashboard knows how to render.

    Values are plain strings so the schema serialises straight to JSON for the
    panel's form generator.
    """

    STRING = "string"      # single-line text
    TEXT = "text"          # multi-line textarea (e.g. a system prompt)
    SECRET = "secret"      # password-style input, masked in the panel
    INT = "int"
    FLOAT = "float"
    BOOL = "bool"          # toggle switch
    SELECT = "select"      # dropdown; requires choices
    SLIDER = "slider"      # numeric range; requires min/max
    CHANNEL = "channel"    # Discord channel id (text or voice)
    CATEGORY = "category"  # Discord category id
    ROLE = "role"          # Discord role id
    # Since API 2.6
    CHANNELS = "channels"      # several of them, as a list of ids
    CATEGORIES = "categories"
    ROLES = "roles"
    COLOR = "color"            # "#rrggbb"
    IMAGE = "image"            # an uploaded picture, as the path of its file


ID_LIST_TYPES = (SettingType.CHANNELS, SettingType.CATEGORIES, SettingType.ROLES)

_COLOR_PATTERN = re.compile(r"^#?([0-9a-fA-F]{6})$")


class PluginSettingError(Exception):
    """Raised for an invalid settings schema or an undeclared settings key."""


@dataclass(frozen=True)
class PluginSetting:
    """One field in a plugin's settings form."""

    key: str
    type: SettingType = SettingType.STRING
    default: Any = ""
    label: str = ""
    description: str = ""
    # SELECT only: (stored value, label shown in the panel) pairs.
    choices: Sequence[tuple[str, str]] = field(default_factory=tuple)
    # SLIDER / INT / FLOAT bounds.
    min: float | None = None
    max: float | None = None
    step: float | None = None
    # Persisted like any other setting, but not rendered in the panel. For
    # runtime state a plugin wants to survive a restart (e.g. "lockdown is
    # currently active") rather than something the operator sets.
    hidden: bool = False
    # One value for the whole bot, even if the plugin has settings per server:
    # an API key, or the password of a sidecar that all servers use.
    shared: bool = False
    # Fields with the same section are shown together under it as a heading.
    section: str = ""

    def __post_init__(self):
        if not _KEY_PATTERN.match(self.key):
            raise PluginSettingError(
                f"Invalid setting key {self.key!r}: lowercase letters, digits and "
                "underscores only, starting with a letter."
            )
        if self.type is SettingType.SELECT and not self.choices:
            raise PluginSettingError(f"Setting {self.key!r} is a select but declares no choices.")
        if self.type is SettingType.SLIDER and (self.min is None or self.max is None):
            raise PluginSettingError(f"Setting {self.key!r} is a slider but declares no min/max.")
        if self.type is SettingType.IMAGE and self.default:
            raise PluginSettingError(f"Setting {self.key!r} is an image, which cannot have a default.")
        self.stored_default  # raises if it does not fit the type

    def coerce(self, raw: str) -> Any:
        """Turn the stored string into the Python type this setting describes."""
        if self.type is SettingType.BOOL:
            return str(raw).strip().lower() in ("true", "1", "yes", "on")
        if self.type in (SettingType.INT, SettingType.CHANNEL, SettingType.CATEGORY, SettingType.ROLE):
            try:
                return int(raw)
            except (TypeError, ValueError):
                return int(self.default or 0)
        if self.type in (SettingType.FLOAT, SettingType.SLIDER):
            try:
                return float(raw)
            except (TypeError, ValueError):
                return float(self.default or 0)
        if self.type in ID_LIST_TYPES:
            return _read_ids(raw)
        if self.type is SettingType.COLOR:
            match = _COLOR_PATTERN.match(str(raw or "").strip())
            return f"#{match[1].lower()}" if match else self.stored_default
        if self.type is SettingType.IMAGE:
            return images.find(raw)
        return "" if raw is None else str(raw)

    @property
    def stored_default(self) -> str:
        return self.to_stored(self.default)

    def to_stored(self, value: Any) -> str:
        """The text to store for a value, which must fit the newer types.

        The types from before API 2.6 take anything, as they always did. An
        image is not text: ScopedSettings saves it and stores where it is.
        """
        if self.type in ID_LIST_TYPES:
            try:
                if isinstance(value, str):
                    value = json.loads(value or "[]")
                if isinstance(value, int):
                    value = [value]
                ids = dict.fromkeys(int(getattr(item, "id", item)) for item in value or ())
            except (TypeError, ValueError):
                raise PluginSettingError(f"{self.key!r} takes a list of ids.") from None
            return json.dumps([str(i) for i in ids if i])
        if self.type is SettingType.COLOR:
            text = str(value or "").strip()
            match = _COLOR_PATTERN.match(text)
            if text and not match:
                raise PluginSettingError(f"{text!r} is not a colour. Use a hex code such as #5865f2.")
            return f"#{match[1].lower()}" if match else ""
        return self.serialize(value)

    @staticmethod
    def serialize(value: Any) -> str:
        """Everything is stored as TEXT; booleans get the same spelling the core uses."""
        if isinstance(value, bool):
            return "true" if value else "false"
        return "" if value is None else str(value)

    def to_dict(self) -> dict:
        """Schema for the dashboard's form generator."""
        return {
            "key": self.key,
            "type": self.type.value,
            "default": self.stored_default,
            "label": self.label or self.key.replace("_", " ").title(),
            "description": self.description,
            "choices": [{"value": v, "label": l} for v, l in self.choices],
            "min": self.min,
            "max": self.max,
            "step": self.step,
            "hidden": self.hidden,
            "shared": self.shared,
            "section": self.section,
        }


def _read_ids(raw: Any) -> list[int]:
    """Ids from their stored form. A single id is a list of one, so a plugin can
    turn a ROLE setting into ROLES and keep what was chosen."""
    try:
        found = json.loads(raw) if isinstance(raw, str) else raw
        return [i for i in map(int, found if isinstance(found, list) else [found]) if i]
    except (TypeError, ValueError):
        return []


class ScopedSettings:
    """A plugin's view of the settings table, locked to its own namespace.

    Every read and write goes to the ``settings`` row whose category equals the
    plugin id, and only for keys the plugin declared in ``Plugin.SETTINGS``.

    These are the main server's settings. ``for_guild()`` has those of any other.
    """

    def __init__(self, namespace: str, schema: Sequence[PluginSetting], per_server: bool = False):
        self._namespace = namespace
        self._per_server = per_server
        self._schema = {s.key: s for s in schema}

    def _field(self, key: str) -> PluginSetting:
        try:
            return self._schema[key]
        except KeyError:
            raise PluginSettingError(
                f"{self._namespace!r} has no declared setting {key!r}. "
                f"Declared: {', '.join(sorted(self._schema)) or '(none)'}."
            ) from None

    @property
    def schema(self) -> list[PluginSetting]:
        return list(self._schema.values())

    async def _stored(self, setting: PluginSetting, value: Any, guild_id: int | None = None) -> str:
        if setting.type is not SettingType.IMAGE:
            return setting.to_stored(value)
        owner = setting.key if guild_id is None else f"{setting.key}-{guild_id}"
        try:
            return await asyncio.to_thread(images.save, self._namespace, owner, value)
        except images.ImageError as e:
            raise PluginSettingError(str(e)) from None

    async def seed_defaults(self):
        """Insert declared settings that aren't in the database yet.

        Existing values are never overwritten, so an upgraded plugin that adds
        a new setting picks up its default without disturbing the others.
        """
        existing = await get_settings_by_category(self._namespace)
        for setting in self._schema.values():
            if setting.key not in existing:
                await set_settings(setting.key, setting.stored_default, self._namespace)

    async def get(self, key: str) -> Any:
        """Read one setting, already coerced to its declared type."""
        setting = self._field(key)
        raw = await get_settings(key, None, category=self._namespace)
        if raw is None:
            return setting.coerce(setting.stored_default)
        return setting.coerce(raw)

    async def set(self, key: str, value: Any):
        setting = self._field(key)
        await set_settings(key, await self._stored(setting, value), self._namespace)

    async def all(self) -> dict[str, Any]:
        """Every declared setting, coerced. Missing rows fall back to defaults."""
        raw = await get_settings_by_category(self._namespace)
        return {
            key: setting.coerce(raw.get(key, setting.stored_default))
            for key, setting in self._schema.items()
        }

    def for_guild(self, guild: "discord.abc.Snowflake | int | None") -> "GuildSettings":
        """The settings of one server, given as a guild or its id.

        For the main server these are the plugin's ordinary settings, and so
        they are for None, which is what a direct message has for a guild.
        """
        if not self._per_server:
            raise PluginSettingError(
                f"{self._namespace!r} has one set of settings. "
                'Add "per_server": true to its plugin.json to have them per server.'
            )
        return GuildSettings(self, None if guild is None else int(getattr(guild, "id", guild)))


class GuildSettings:
    """A plugin's settings in one server; see ScopedSettings.for_guild().

    A value that was never set there is the declared default, not what the main
    server uses: that may be a channel or a role the other server does not have.
    Settings declared ``shared`` are the same everywhere.
    """

    def __init__(self, base: ScopedSettings, guild_id: int | None):
        self._base = base
        self._guild_id = guild_id

    def _is_base(self, setting: PluginSetting | None = None) -> bool:
        return (
            self._guild_id is None
            or servers.is_home(self._guild_id)
            or (setting is not None and setting.shared)
        )

    async def get(self, key: str) -> Any:
        """Read one setting, already coerced to its declared type."""
        setting = self._base._field(key)
        if self._is_base(setting):
            return await self._base.get(key)
        stored = await get_guild_settings(self._guild_id, self._base._namespace)
        return setting.coerce(stored.get(key, setting.stored_default))

    async def set(self, key: str, value: Any):
        setting = self._base._field(key)
        if self._is_base(setting):
            await self._base.set(key, value)
        else:
            await set_guild_setting(
                self._guild_id, key, await self._base._stored(setting, value, self._guild_id),
                self._base._namespace,
            )

    async def all(self) -> dict[str, Any]:
        """Every declared setting, coerced. Missing ones are their defaults."""
        values = await self._base.all()
        if self._is_base():
            return values
        stored = await get_guild_settings(self._guild_id, self._base._namespace)
        return {
            setting.key: values[setting.key] if setting.shared
            else setting.coerce(stored.get(setting.key, setting.stored_default))
            for setting in self._base.schema
        }


# Set by the dashboard on requests to a plugin's endpoints: the server that is
# selected there. Missing for the main server.
GUILD_HEADER = "X-Doppler-Guild"


# The broker is the only component that talks to Docker. Plugins reach it only
# through this class, and it will only ever name a service the plugin's own
# manifest declares -- the container's image, mounts and privileges come from
# the manifest as the broker reads it, never from anything sent here.
BROKER_URL = os.getenv("BROKER_URL", "http://doppler_service_broker:8002")


class ServiceUnavailable(Exception):
    """Raised when the broker cannot be reached or refuses a request."""


class ServiceManager:
    """A plugin's view of its declared sidecar containers."""

    def __init__(self, manifest: PluginManifest, settings: "ScopedSettings | None", log: logging.Logger):
        self._manifest = manifest
        self._settings = settings
        self._log = log

    def _spec(self, name: str) -> ServiceSpec:
        for service in self._manifest.services:
            if service.name == name:
                return service
        raise ServiceUnavailable(
            f"{self._manifest.id!r} declares no service {name!r} in its manifest."
        )

    async def start(self, name: str) -> dict:
        """Bring up a declared sidecar and return its details, including `uri`.

        Values for the environment the manifest lists under `env_from_settings`
        are read from this plugin's own settings; everything else about the
        container is decided by the broker.
        """
        spec = self._spec(name)
        env = {
            env_name: str(await self._settings.get(setting_key))
            for env_name, setting_key in spec.env_from_settings.items()
        }

        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{BROKER_URL}/services/start",
                    json={
                        "plugin": self._manifest.id, "service": name, "env": env, "bot": CURRENT_BOT_ID,
                    },
                    timeout=180.0,  # the first start may have to pull the image
                )
        except Exception as e:
            raise ServiceUnavailable(f"Service broker is not reachable: {e}") from e

        if response.status_code != 200:
            raise ServiceUnavailable(response.json().get("message", response.text))

        service = response.json()["service"]
        self._log.info("Service %r is up at %s", name, service.get("uri") or service["name"])
        return service

    async def wait_until_ready(self, name: str, timeout: float = 90.0) -> bool:
        """Wait for a sidecar to start accepting connections.

        A container is running the moment Docker returns, but the process
        inside it is not; Lavalink takes tens of seconds to boot. Returns
        whether the port opened before the timeout.
        """
        spec = self._spec(name)
        if not spec.port:
            return True

        host = sidecar_name(self._manifest.id, name, CURRENT_BOT_ID)
        deadline = asyncio.get_running_loop().time() + timeout

        while asyncio.get_running_loop().time() < deadline:
            try:
                _, writer = await asyncio.open_connection(host, spec.port)
                writer.close()
                await writer.wait_closed()
                return True
            except (OSError, asyncio.TimeoutError):
                await asyncio.sleep(2)

        self._log.warning("Service %r did not become reachable within %ss.", name, timeout)
        return False

    async def stop(self, name: str | None = None) -> list[str]:
        """Stop one of this plugin's sidecars, or all of them."""
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{BROKER_URL}/services/stop",
                    json={"plugin": self._manifest.id, "service": name, "bot": CURRENT_BOT_ID},
                    timeout=60.0,
                )
        except Exception as e:
            raise ServiceUnavailable(f"Service broker is not reachable: {e}") from e

        if response.status_code != 200:
            raise ServiceUnavailable(response.json().get("message", response.text))
        return response.json()["stopped"]


class EconomyError(Exception):
    """Something went wrong with a wallet."""


class InsufficientFunds(EconomyError):
    """The member does not have that much to spend."""


class EconomyAccess:
    """A shared per-member wallet.

    Currency lives in the bot's own database rather than a plugin's, because
    the point of it is to be shared: a shop and a game have to see one balance
    between them, not one each. Plugins never touch that table directly -- they
    go through here, where the amounts are checked and the arithmetic is done
    in a single statement so two plugins spending at once cannot overdraw.

    Amounts are whole numbers. Currency in floating point is a bug in waiting.
    """

    def __init__(self, bot: "commands.Bot", log: logging.Logger):
        self._bot = bot
        self._log = log

    def _user_id(self, member) -> int:
        """Accepts a member, a user, or a plain id -- and refuses bots.

        A bot cannot earn or be paid. Where the account is known this is
        enforced; an id for someone the bot has never seen cannot be checked,
        and is allowed rather than guessed at.
        """
        if isinstance(member, int):
            known = self._bot.get_user(member)
            if known is not None and known.bot:
                raise EconomyError("Bots do not have wallets.")
            return member

        if getattr(member, "bot", False):
            raise EconomyError("Bots do not have wallets.")

        user_id = getattr(member, "id", None)
        if user_id is None:
            raise EconomyError(f"Cannot work out whose wallet {member!r} is.")
        return int(user_id)

    async def balance(self, member) -> int:
        """What this member has. Someone with no wallet yet has nothing."""
        return await core_db.get_balance(self._user_id(member))

    async def add(self, member, amount: int) -> int:
        """Credit a wallet. Returns the new balance."""
        return await core_db.add_balance(self._user_id(member), amount)

    async def take(self, member, amount: int) -> int:
        """Debit a wallet. Raises InsufficientFunds rather than going negative."""
        user_id = self._user_id(member)
        remaining = await core_db.take_balance(user_id, amount)
        if remaining is None:
            held = await core_db.get_balance(user_id)
            raise InsufficientFunds(f"Needed {int(amount)}, has {held}.")
        return remaining

    async def transfer(self, sender, recipient, amount: int) -> None:
        """Move currency between two members, or do nothing at all."""
        from_id = self._user_id(sender)
        to_id = self._user_id(recipient)
        if not await core_db.transfer_balance(from_id, to_id, amount):
            held = await core_db.get_balance(from_id)
            raise InsufficientFunds(f"Needed {int(amount)}, has {held}.")

    async def set(self, member, amount: int) -> int:
        """Overwrite a balance. For putting a mistake right, not for gameplay."""
        return await core_db.set_balance(self._user_id(member), amount)

    async def top(self, limit: int | None = 10, include_empty: bool = False) -> list[dict]:
        """Wallets as ``{"user_id": ..., "balance": ...}``, richest first.

        Pass ``limit=None`` for the whole table, which is what a plugin
        building its own ranking wants. Ids rather than members: resolving a
        member may need a request, and which of them you actually intend to
        show is the plugin's business.
        """
        rows = await core_db.top_balances(limit, include_empty)
        return [{"user_id": user_id, "balance": balance} for user_id, balance in rows]

    async def currency(self) -> dict:
        """What the operator calls the currency, and the emoji for it.

        Set once under Settings -> Main and shared by every plugin, so a shop
        and a game do not invent two different names for the same coins. The
        symbol may be a plain emoji, a server one in Discord's ``<:name:id>``
        form, or nothing at all; the name always has something in it.
        """
        symbol = await core_db.get_settings("currency_symbol", "", category="Main")
        name = await core_db.get_settings("currency_name", "", category="Main")
        return {"symbol": (symbol or "").strip(), "name": (name or "").strip() or "coins"}


class AIAccess:
    """A plugin's route to text generation.

    The provider and its API key are the bot's settings, not the plugin's, so
    the plugin passes a prompt and receives text. It has no way to read the key
    through this object, and no reason to know which service answered.
    """

    def __init__(self, log: logging.Logger):
        self._log = log

    async def complete(self, system_prompt: str, prompt: str) -> str:
        """Generate a reply. Raises AIError if nothing is configured."""
        return await core_ai.complete(system_prompt, prompt)

    async def is_configured(self) -> bool:
        """Whether an API key is set, so a plugin can fail politely."""
        return await core_ai.is_configured()


class PluginContext:
    """Everything a plugin is handed at load time."""

    def __init__(self, manifest: PluginManifest, bot: "commands.Bot", schema: Sequence[PluginSetting]):
        self.manifest = manifest
        self.id = manifest.id
        self.bot = bot
        self.log = logging.getLogger(f"plugin.{manifest.id}")
        self.settings = ScopedSettings(manifest.id, schema, manifest.per_server)
        self.services = ServiceManager(manifest, self.settings, self.log)
        self.ai = AIAccess(self.log)
        self.economy = EconomyAccess(bot, self.log)
        self._db: PluginDatabase | None = None
        # Registrations tracked so unloading a plugin really removes it -- this
        # is what makes reloading a plugin without restarting the bot work.
        self._cogs: list[str] = []
        self._views: list[discord.ui.View] = []
        self._endpoints: list[tuple[str, str]] = []

    @property
    def data_dir(self) -> Path:
        """A private directory for this plugin's files, created on first use.

        Private to this bot as well: every bot running the plugin has its own.
        """
        path = SAVEDATA_DIR / "plugins" / self.id
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db(self) -> PluginDatabase:
        """This plugin's own SQLite database, for data that needs tables.

        The file lives in ``data_dir``; create the schema in ``setup()``.
        """
        if self._db is None:
            self._db = PluginDatabase(self.id, self.data_dir / "data.db")
        return self._db

    @property
    def savedata_dir(self) -> Path:
        """This bot's data directory, which all of its plugins share.

        For the main bot that is the root of ``savedata/``, so the other bots'
        directories are inside it, under ``bots/``. Do not walk it.

        Only for data a plugin has to share with the dashboard -- the embed
        plugin reads the templates the panel's builder writes, for instance.
        Anything private to the plugin belongs in ``data_dir``.
        """
        return SAVEDATA_DIR

    def has_plugin(self, plugin_id: str, guild: "discord.abc.Snowflake | int | None" = None) -> bool:
        """Whether this bot uses another plugin, even if it is off right now.

        True from the first time the plugin is turned on for this bot until it
        is uninstalled, so it stays true while the plugin is reloading or
        switched off. ``bot.plugins.manifests`` does not answer this: installed
        files are shared, so it also lists what was installed for other bots.

        With a guild, whether it is used in that server. Apart from the main
        server that means switched on there.
        """
        if not self.bot.plugins.is_used(plugin_id):
            return False
        return guild is None or self.bot.plugins.is_active(plugin_id, int(getattr(guild, "id", guild)))

    def active_in(self, guild: "discord.abc.Snowflake | int") -> bool:
        """Whether this plugin is on in a server.

        Events, commands and persistent views of a server where it is off never
        reach the plugin. This is for what the bot cannot see: background tasks,
        and buttons that are not registered with ``add_view``.
        """
        return self.bot.plugins.is_active(self.id, int(getattr(guild, "id", guild)))

    @property
    def can_see_presence(self) -> bool:
        """Whether members' online status and activity are known.

        Off unless the operator switched it on. While it is off every member looks
        offline and without activities, and on_presence_update is never called.
        """
        return self.bot.intents.presences

    @property
    def guilds(self) -> list[discord.Guild]:
        """The servers this plugin is on in, the main one first.

        ``bot.guilds`` is only ever the main server, whatever else the bot is in.
        """
        return [guild for guild in self.bot.servers if self.active_in(guild)]

    def request_guild(self, request) -> discord.Guild | None:
        """The server selected in the dashboard, inside an endpoint's handler.

        None while the bot is not connected to it.
        """
        selected = request.headers.get(GUILD_HEADER) or servers.home_id()
        return self.bot.get_guild(int(selected)) if selected else next(iter(self.bot.guilds), None)

    def request_user(self, request) -> DashboardUser | None:
        """Who is signed in to the dashboard, inside an endpoint's handler.

        None while login has not been set up, when anyone can use the dashboard.
        """
        value = request.headers.get(USER_HEADER)
        return DashboardUser.from_header(value) if value else None

    def add_endpoint(self, method: str, path: str, handler) -> str:
        """Expose an HTTP endpoint at ``/api/plugin/<id><path>`` on the dashboard.

        For settings a generated form cannot express -- the embed builder, for
        one. The handler takes an ``aiohttp.web.Request``; returning a dict is
        shorthand for a JSON response.

        Only a plugin installed from a trusted source may do this. Its endpoint
        answers behind the dashboard's login, on the dashboard's own origin, so
        granting it to code whose author has not been vouched for would hand
        that code the operator's session.
        """
        if not trust.is_trusted(self.id):
            raise PermissionError(
                f"{self.id!r} came from an untrusted source and may not declare endpoints. "
                "Mark its source trusted in the dashboard to allow this."
            )

        url = plugin_endpoints.register(self.id, method, path, handler)
        self._endpoints.append((method.upper(), path))
        return url

    def add_public_endpoint(self, path: str, handler) -> None:
        """Let the plugin's public page read something, without a login.

        Only GET, and only while an owner has the page turned on. The handler is
        like that of ``add_endpoint``, but whoever asks is a stranger: it must
        not change anything, and must return only what everyone may see. Answers
        are reused for a few seconds, so it is not called for every visitor.

        ``request_guild`` is the server the page is for, and ``request_user`` is
        always None. Trusted sources only, like ``add_endpoint``.
        """
        if not trust.is_trusted(self.id):
            raise PermissionError(
                f"{self.id!r} came from an untrusted source and may not declare endpoints. "
                "Mark its source trusted in the dashboard to allow this."
            )

        plugin_endpoints.register_public(self.id, path, handler)
        self._endpoints.append(("GET", path))

    async def add_cog(self, cog: "commands.Cog"):
        """Register a cog and remember it, so unload can take it back out."""
        await self.bot.add_cog(cog)
        self._cogs.append(cog.qualified_name)

    def add_view(self, view: discord.ui.View):
        """Register a persistent view (timeout=None with explicit custom_ids)."""
        if self.manifest.per_server:
            self._ignore_where_off(view)
        self.bot.add_view(view)
        self._views.append(view)

    def _ignore_where_off(self, view: discord.ui.View):
        """Its buttons stay in the channel after the plugin is switched off there."""
        allowed = view.interaction_check

        async def interaction_check(interaction: discord.Interaction) -> bool:
            if interaction.guild_id is not None and not self.active_in(interaction.guild_id):
                await interaction.response.send_message(OFF_HERE, ephemeral=True)
                return False
            return await allowed(interaction)

        view.interaction_check = interaction_check

    async def _unregister(self):
        """Undo every registration made through this context."""
        if self._endpoints:
            removed = plugin_endpoints.unregister_plugin(self.id)
            self.log.info("Removed %d endpoint(s).", removed)
            self._endpoints.clear()

        if self._db is not None:
            # Kept, because closing is not final: code still holding on to the
            # database can open it again, and a second call here closes that.
            await self._db.close()

        for cog_name in reversed(self._cogs):
            try:
                await self.bot.remove_cog(cog_name)
            except Exception:
                self.log.exception("Failed to remove cog %s", cog_name)
        self._cogs.clear()

        for view in self._views:
            try:
                view.stop()
                # discord.py exposes Client.add_view but no public counterpart,
                # so the persistent-view store has to be reached directly. If a
                # future version moves it, unloading still succeeds -- the view
                # is stopped either way, it just stays registered until restart.
                store = getattr(getattr(self.bot, "_connection", None), "_view_store", None)
                if store is None:
                    self.log.warning("Cannot unregister persistent views on this discord.py version.")
                else:
                    store.remove_view(view)
            except Exception:
                self.log.exception("Failed to remove a persistent view")
        self._views.clear()


class Plugin:
    """Base class every plugin subclasses.

    Identity (id, name, version) comes from ``plugin.json`` so that the
    dashboard's plugin browser can describe a plugin without importing it;
    this class carries only behaviour and the settings schema.
    """

    # Settings the dashboard renders a form for, and the only keys
    # ctx.settings will read or write.
    SETTINGS: Sequence[PluginSetting] = ()

    def __init__(self, ctx: PluginContext):
        self.ctx = ctx
        self.log = ctx.log
        self.bot = ctx.bot
        self.settings = ctx.settings

    async def setup(self):
        """Called when the plugin is enabled. Register cogs and views here.

        If this raises, everything registered so far is removed and every task
        started here is cancelled. teardown() is not called.
        """

    async def teardown(self):
        """Called when the plugin is disabled or reloaded.

        Cogs and views added through the context are removed automatically;
        override this to stop background tasks or close connections.
        """
