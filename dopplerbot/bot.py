import discord
import asyncio
import hashlib
import json
import os
import logging
import math
import mimetypes
import threading
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv
from discord.ext import commands
from aiohttp import web
from dopplerbot import __version__
from dopplerbot import presence
from dopplerbot import servers
from dopplerbot.instances import MAIN_PORT
from dopplerbot import logs as bot_logs
from dopplerbot.database import init_db, get_settings, close_db
from dopplerbot.plugins import PluginRegistry
from dopplerbot.plugins import endpoints as plugin_endpoints
from dopplerbot.plugins import packages
from dopplerbot.plugins import public as public_pages
from dopplerbot.plugins import trust as plugin_trust
from dopplerbot.plugins.api import GUILD_HEADER, OFF_HERE, SettingType
from dopplerbot.plugins.images import MAX_BODY_BYTES
from dopplerbot.plugins.manifest import CURRENT_API_VERSION, plugin_id_of

load_dotenv()

STARTED_AT = datetime.now(timezone.utc)

# LOGGING
# One file per run, named for when the run started, so a restart never buries
# the log that explains why it restarted. bot_logs.prune() keeps the count down.
#
# Deliberately not at import time: tooling that imports this module to reach a
# helper would otherwise start a log of its own and prune a real run's out of
# the way. Only actually running the bot should open one.
def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format='[%(asctime)s] [%(levelname)s]: %(message)s',
        handlers=[
            logging.FileHandler(bot_logs.start_new_log(), mode='a', encoding='utf-8'),
            logging.StreamHandler()
        ]
    )

intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
intents.guilds = True
# Privileged; must also be enabled in the Discord Developer Portal. Required for
# on_member_join, which Server Protect uses to post the verify prompt.
intents.members = True
# The third privileged one, presences, is optional; main() adds it. See presence.py.

# Resolved at startup rather than at import: the token may not exist yet on a
# fresh install, and the dashboard's first-run setup writes it while this
# container is running.
async def resolve_token() -> str:
    token = (os.getenv("DISCORD_BOT_TOKEN") or "").strip()
    if token:
        return token

    # This container is deliberately not shown .env, and compose only reads it
    # when the stack comes up -- so first-run setup also stores the token in the
    # database, which is where it is picked up from here. No extra exposure:
    # discord.py holds the token in memory anyway, where plugin code can reach it.
    return (await get_settings("discord_bot_token", "", category="Main") or "").strip()


class DopplerTree(discord.app_commands.CommandTree):
    """Refuses commands of a plugin that is off in the server they are used in.

    Such a command is not registered there either, but Discord goes on offering
    it for a moment after the switch.
    """

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        command = interaction.command
        if (
            command is None
            or interaction.guild_id is None
            or self.client.is_active_in(command.module, interaction.guild_id)
        ):
            return True
        if interaction.type is discord.InteractionType.application_command:
            await interaction.response.send_message(OFF_HERE, ephemeral=True)
        return False


class DopplerBot(commands.Bot):
    """Slash commands only.

    commands.Bot stays as the base class because plugins register cogs through
    it, but prefix processing is switched off. With no prefix commands left,
    every message would otherwise be parsed as a possible command and each
    mention logged as CommandNotFound — and the AI plugin exists precisely to
    be mentioned.
    """

    async def process_commands(self, message: discord.Message) -> None:
        return

    @property
    def servers(self) -> list[discord.Guild]:
        """Every server the bot is in, the main one first."""
        return sorted(super().guilds, key=lambda guild: guild.id != servers.home_id())

    @property
    def guilds(self) -> list[discord.Guild]:
        """Only the main server.

        Plugins written for a bot with one server take ``bot.guilds[0]`` for it.
        That has to stay true, also if the bot is removed from its main server
        while it is still in others. ``servers`` has all of them.
        """
        return [guild for guild in self.servers if servers.is_home(guild.id)]

    def is_active_in(self, module_name: str | None, guild_id: int) -> bool:
        """Whether code from this module may act in a server. The bot's own may."""
        plugin_id = plugin_id_of(module_name)
        return plugin_id is None or self.plugins.is_active(plugin_id, guild_id)

    # Every listener is started here, also those a plugin adds to the bot
    # directly, which makes it the one place where a plugin can be kept from
    # hearing about servers it is off in. discord.py has no public hook for it;
    # tests/test_servers.py fails if this one stops being used.
    def _schedule_event(self, coro, event_name, *args, **kwargs):
        module_name = getattr(coro, "__module__", None)
        if plugin_id_of(module_name) is not None:
            guild_id = servers.guild_id_of(*args)
            if guild_id is not None and not self.is_active_in(module_name, guild_id):
                return None
        return super()._schedule_event(coro, event_name, *args, **kwargs)


# Required by the constructor and otherwise inert, since the override above
# means it is never consulted.
bot = DopplerBot(
    command_prefix=commands.when_mentioned,
    # discord.py registers a prefix-based !help by default; with prefix
    # processing off it could never run, so it should not be registered.
    help_command=None,
    tree_cls=DopplerTree,
    intents=intents
)

# Everything the bot does comes from plugins; this process only hosts them.
bot.plugins = PluginRegistry(bot)

# ---------------------------------------------------------------------

# ---------------------------------------------------------------------

# ---------------------------------------------------------------------

# BOT STATS FOR THE WEB DASHBOARD
async def handle_stats(request):
    uptime_seconds = (datetime.now(timezone.utc) - STARTED_AT).total_seconds()

    return web.json_response({
        "version": __version__,
        "started_at": STARTED_AT.isoformat(),
        "uptime_seconds": uptime_seconds,
        # First-run setup waits on this to know whether the bot has been invited
        # anywhere yet.
        "guild_count": len(bot.servers),
        "guild_name": bot.guilds[0].name if bot.guilds else None,
        "plugins_running": len(bot.plugins.loaded),
        "plugins_total": len(bot.plugins.manifests),
        # discord.py has two sentinels here: nan while there is no websocket at
        # all, and inf once there is one but its heartbeat has not started --
        # which is every reconnect, not just startup. The old isnan() guard
        # caught the first and let the second through for round() to refuse.
        "latency_ms": round(bot.latency * 1000) if math.isfinite(bot.latency) else None,
        # is_ready(), not is_closed(): a client that has never started is not
        # "closed" either, so while the bot waits for first-run setup the old
        # expression claimed it was online and the setup page moved on too soon.
        # It is also the honest answer during a gateway reconnect.
        "connected": bot.is_ready(),
    })

# ---------------------------------------------------------------------

# THE SERVER A DASHBOARD REQUEST IS ABOUT
def requested_guild(raw) -> int | None:
    """None for the main server, whose settings are the plugin's ordinary ones."""
    if not raw:
        return None
    guild = bot.get_guild(int(raw)) if str(raw).isdecimal() else None
    if guild is None or not servers.may_stay(guild.id):
        raise web.HTTPNotFound(
            text=json.dumps({"status": "error", "message": "The bot is not in that server."}),
            content_type="application/json",
        )
    return None if servers.is_home(guild.id) else guild.id


# SERVERS PAGE
async def handle_servers(request):
    return web.json_response({
        "status": "ok",
        "several": servers.allows_several(),
        "servers": [
            {
                "id": str(guild.id),
                "name": guild.name,
                "icon_url": guild.icon.replace(size=64, static_format="png").url if guild.icon else None,
                "members": guild.member_count,
                "is_home": servers.is_home(guild.id),
                "plugins_on": sum(bot.plugins.is_active(p, guild.id) for p in bot.plugins.loaded),
            }
            for guild in bot.servers
            if servers.may_stay(guild.id)
        ],
    })


async def handle_allow_several(request):
    allowed = bool((await request.json()).get("enabled"))
    if allowed and not bot.guilds:
        # The first server the bot is in becomes the main one, so that has to be
        # settled before a second one can be told from it.
        return web.json_response(
            {"status": "error", "message": "The bot has to be in its main server first."}, status=409
        )
    await servers.allow_several(allowed)
    await enforce_servers()
    return web.json_response({"status": "ok"})


async def handle_leave_server(request):
    guild_id = requested_guild((await request.json()).get("guild"))
    if guild_id is None:
        return web.json_response(
            {"status": "error", "message": "The bot cannot leave its main server."}, status=400
        )
    try:
        await bot.get_guild(guild_id).leave()
    except discord.HTTPException as e:
        return web.json_response({"status": "error", "message": f"Discord refused: {e}"}, status=502)
    return web.json_response({"status": "ok"})

# ---------------------------------------------------------------------

# MEMBERS' ONLINE STATUS
async def handle_presence(request):
    return web.json_response({
        "status": "ok",
        "enabled": await presence.is_switched_on(),
        # Not the same while Discord does not allow it.
        "active": bot.intents.presences,
        "ready": bot.is_ready(),
    })


async def handle_switch_presence(request):
    enabled = bool((await request.json()).get("enabled"))
    if enabled:
        allowed = await presence.is_allowed(await resolve_token())
        if allowed is None:
            return web.json_response(
                {"status": "error", "message": "Could not check this with Discord. Try again in a moment."},
                status=502,
            )
        if not allowed:
            return web.json_response({
                "status": "error",
                "message": "Discord does not allow this yet. Turn on Presence Intent on the bot's page in "
                           "the Developer Portal, save it there, then try again.",
            }, status=409)
    await presence.switch(enabled)
    # The dashboard then has the supervisor restart this bot. Not done from in
    # here: a bot that gets stuck while stopping cannot start itself again.
    return web.json_response({"status": "ok", "restart_needed": enabled != bot.intents.presences})

# ---------------------------------------------------------------------

# DASHBOARD LOGIN AUTHORIZATION
# Called by the web dashboard after a Discord OAuth login, to decide whether
# the authenticated account may enter the panel: the home guild's owner, or
# anyone with Administrator permission there. Never any other server's: they
# would get to manage every server the bot is in.
async def handle_check_admin(request):
    data = await request.json()

    try:
        user_id = int(data.get("user_id"))
    except (TypeError, ValueError):
        return web.json_response({"status": "error", "message": "Invalid user_id"}, status=400)

    if not bot.guilds:
        # Still connecting, or not invited yet. Not the same as a no.
        return web.json_response({"authorized": False, "known": False})

    guild = bot.guilds[0]
    try:
        member = guild.get_member(user_id) or await guild.fetch_member(user_id)
    except discord.NotFound:
        return web.json_response({"authorized": False})

    authorized = guild.owner_id == user_id or member.guild_permissions.administrator
    return web.json_response({"authorized": authorized})

# ---------------------------------------------------------------------

# PLUGIN MANAGEMENT FROM WEB-PANEL
# The dashboard's plugin page is the only way plugins are turned on, off or
# reloaded; reloading swaps a plugin's code in place, without restarting the bot.
async def handle_list_plugins(request):
    guild_id = requested_guild(request.query.get("guild"))
    return web.json_response({"plugins": await bot.plugins.describe(guild_id)})


async def handle_rescan_plugins(request):
    """Pick up plugins added on disk (e.g. just installed from the panel)."""
    bot.plugins.discover()
    return web.json_response({"status": "ok", "plugins": await bot.plugins.describe()})


async def handle_toggle_plugin(request):
    data = await request.json()
    plugin_id = data.get("plugin")
    enabled = bool(data.get("enabled"))

    if plugin_id not in bot.plugins.manifests:
        return web.json_response({"status": "error", "message": "Unknown plugin"}, status=404)

    guild_id = requested_guild(data.get("guild"))
    if guild_id is not None:
        if enabled and not bot.plugins.manifests[plugin_id].per_server:
            return web.json_response(
                {"status": "error", "message": "This plugin only works in the main server."}, status=400
            )
        await servers.switch(plugin_id, guild_id, enabled)
        schedule_sync()
        return web.json_response({"status": "ok"})

    ok = await bot.plugins.set_enabled(plugin_id, enabled)
    schedule_sync()

    if not ok:
        return web.json_response(
            {"status": "error", "message": bot.plugins.errors.get(plugin_id, "Failed to load")},
            status=500,
        )
    return web.json_response({"status": "ok"})


async def handle_reload_plugin(request):
    data = await request.json()
    plugin_id = data.get("plugin")

    if plugin_id not in bot.plugins.manifests:
        return web.json_response({"status": "error", "message": "Unknown plugin"}, status=404)

    ok = await bot.plugins.reload(plugin_id)
    schedule_sync()

    if not ok:
        return web.json_response(
            {"status": "error", "message": bot.plugins.errors.get(plugin_id, "Reload failed")},
            status=500,
        )
    return web.json_response({"status": "ok"})


async def handle_setting_image(request):
    """The picture in one image setting, for the preview in its form."""
    plugin_id, key = request.query.get("plugin"), request.query.get("key", "")
    entry = bot.plugins.loaded.get(plugin_id)
    guild_id = requested_guild(request.query.get("guild"))
    path = None
    if entry is not None:
        settings = entry.context.settings
        if any(s.key == key and s.type is SettingType.IMAGE and not s.hidden for s in settings.schema):
            if guild_id is not None and entry.manifest.per_server:
                settings = settings.for_guild(guild_id)
            path = await settings.get(key)
    if path is None:
        return web.json_response({"status": "error", "message": "No such image"}, status=404)
    return web.Response(body=path.read_bytes(), content_type=mimetypes.guess_type(path.name)[0] or "image/webp")


async def handle_plugin_settings(request):
    """Save a running plugin's settings, validated against its declared schema."""
    data = await request.json()
    plugin_id = data.get("plugin")
    values = data.get("values") or {}

    entry = bot.plugins.loaded.get(plugin_id)
    if entry is None:
        return web.json_response(
            {"status": "error", "message": "Plugin is not running"}, status=400
        )

    guild_id = requested_guild(data.get("guild"))
    try:
        settings = entry.context.settings
        if guild_id is not None:
            settings = settings.for_guild(guild_id)
        # All of them first, so that one bad value does not leave half saved.
        for field in entry.context.settings.schema:
            if field.key in values and field.type is not SettingType.IMAGE:
                field.to_stored(values[field.key])
        for key, value in values.items():
            await settings.set(key, value)
    except Exception as e:
        return web.json_response({"status": "error", "message": str(e)}, status=400)

    return web.json_response({"status": "ok"})

# ---------------------------------------------------------------------

# PLUGIN SOURCES AND INSTALLATION
# The plugins directory is read-only here. The dashboard asks the broker to install
# or remove a plugin, and then tells every bot with the calls below. The bot has no
# part in it, because the broker cannot tell the bot from a plugin running in it.
async def handle_plugin_installed(request):
    """Installed or updated through this bot's dashboard."""
    plugin_id = (await request.json()).get("plugin")
    bot.plugins.discover()

    if plugin_id in bot.plugins.loaded:
        # Installing over a running plugin is an upgrade: load() would return
        # early because it is already loaded, leaving the previous version in
        # memory with the new files sitting unused on disk.
        await bot.plugins.reload(plugin_id)
        schedule_sync()
    elif await bot.plugins.has_enabled_state(plugin_id):
        if await bot.plugins.is_enabled(plugin_id):
            await bot.plugins.load(plugin_id)
            schedule_sync()
    elif plugin_id in bot.plugins.manifests and bot.plugins.manifests[plugin_id].default_enabled:
        # Installing something and then having to switch it on separately is a
        # pointless extra step when the plugin says it wants to be on.
        await bot.plugins.set_enabled(plugin_id, True)
        schedule_sync()

    manifest = bot.plugins.manifests.get(plugin_id)
    return web.json_response({
        "status": "ok",
        "version": manifest.version if manifest else None,
        "running": plugin_id in bot.plugins.loaded,
        "error": bot.plugins.errors.get(plugin_id),
        "packages_needed": packages.needed(manifest) if manifest else [],
    })


# The plugins folder is shared, so a change made through one bot reaches the
# others too.
async def handle_plugin_installed_elsewhere(request):
    await bot.plugins.adopt_shared_install((await request.json()).get("plugin"))
    schedule_sync()
    return web.json_response({"status": "ok"})


async def handle_plugin_packages_changed(request):
    plugin_id = (await request.json()).get("plugin")
    restart_needed = await bot.plugins.packages_changed(plugin_id)
    schedule_sync()
    return web.json_response({
        "status": "ok",
        "running": plugin_id in bot.plugins.loaded,
        "error": bot.plugins.errors.get(plugin_id),
        "restart_needed": restart_needed,
    })


async def handle_unload_plugin(request):
    plugin_id = (await request.json()).get("plugin")
    if await bot.plugins.unload(plugin_id, stop_services=True):
        schedule_sync()
    # Only ever asked for because the plugin is being uninstalled.
    await public_pages.forget(plugin_id)
    return web.json_response({"status": "ok"})


# ---------------------------------------------------------------------

# PLUGIN-SUPPLIED PAGES
# A page is served as plain text and rendered by the dashboard inside a
# sandboxed frame. Trusted sources only, for the same reason endpoints are:
# the page is the plugin's own code running in the operator's browser, and the
# sandbox is a second line of defence rather than the only one.
def _page_revision(manifest, path: Path) -> str:
    """Changes when the plugin's page or version does, but not on a restart."""
    return hashlib.sha256(manifest.version.encode() + b"\n" + path.read_bytes()).hexdigest()[:16]


def _page_file(manifest, page) -> Path | None:
    """The page's file, or None if it is missing.

    The manifest parser rejects escaping paths, but a symlink placed inside the
    plugin folder could still point outside it.
    """
    path = (manifest.path / page.entry).resolve()
    return path if path.is_relative_to(manifest.path.resolve()) and path.is_file() else None


async def handle_list_plugin_pages(request):
    guild_id = requested_guild(request.query.get("guild"))
    pages = []
    for plugin_id, entry in bot.plugins.loaded.items():
        page = entry.manifest.page
        if page and plugin_trust.is_trusted(plugin_id):
            path = _page_file(entry.manifest, page)
            pages.append({
                "plugin": plugin_id,
                "title": page.title,
                "icon": page.icon,
                "plugin_name": entry.manifest.name,
                # The dashboard's menu groups pages by who wrote them.
                "author": entry.manifest.author,
                "ui": page.ui,
                # Lets an open page notice that it is no longer the current one.
                "revision": _page_revision(entry.manifest, path) if path else None,
                "per_server": entry.manifest.per_server,
                "active": guild_id is None or bot.plugins.is_active(plugin_id, guild_id),
            })
    return web.json_response({"status": "ok", "pages": pages})


async def handle_plugin_page(request):
    plugin_id = request.match_info["plugin_id"]
    entry = bot.plugins.loaded.get(plugin_id)

    if entry is None or not entry.manifest.page:
        return web.json_response({"status": "error", "message": "No such page"}, status=404)

    if not plugin_trust.is_trusted(plugin_id):
        return web.json_response(
            {"status": "error", "message": f"{plugin_id!r} came from an untrusted source."}, status=403
        )

    path = _page_file(entry.manifest, entry.manifest.page)
    if path is None:
        return web.json_response({"status": "error", "message": "Page file is missing"}, status=404)

    return web.Response(text=path.read_text(encoding="utf-8"), content_type="text/plain",
                        headers={"X-Doppler-Revision": _page_revision(entry.manifest, path)})


def _read_page(manifest, page) -> str | None:
    path = _page_file(manifest, page)
    return path.read_text(encoding="utf-8") if path else None

# ---------------------------------------------------------------------

# PLUGIN-DECLARED ENDPOINTS
# Registered in a lookup table rather than the router: aiohttp freezes its
# router once the app is running, and plugins come and go long after that.
async def handle_plugin_endpoint(request):
    plugin_id = request.match_info["plugin_id"]
    path = "/" + request.match_info.get("tail", "")

    handler = plugin_endpoints.lookup(plugin_id, request.method, path)
    if handler is None:
        return web.json_response(
            {"status": "error", "message": f"No {request.method} {path} declared by {plugin_id!r}."},
            status=404,
        )

    guild_id = requested_guild(request.headers.get(GUILD_HEADER))
    if guild_id is not None and not bot.plugins.is_active(plugin_id, guild_id):
        # Without this a plugin that knows one set of settings would show, and
        # save, the main server's under another server's name.
        return web.json_response(
            {"status": "error", "message": "This plugin is not on in the selected server."}, status=409
        )

    try:
        result = await handler(request)
    except Exception as e:
        logging.exception("Plugin endpoint %s %s failed", request.method, path)
        return web.json_response({"status": "error", "message": str(e)}, status=500)

    # Returning a dict is shorthand; anything else is passed through as the
    # plugin's own response.
    if isinstance(result, dict):
        return web.json_response(result)
    return result


# PUBLIC PAGES
# What the dashboard passes on from people who are not signed in. A page that is
# off, missing or not trusted gets the same answer as one that never existed.
async def _requested_public_page(request):
    """The plugin id, server and page of a request; 404 unless the page is on."""
    plugin_id = request.match_info["plugin_id"]
    guild_id = requested_guild(request.headers.get(GUILD_HEADER))
    page = bot.plugins.public_page_of(plugin_id, guild_id)
    if page is None or not await public_pages.is_on(plugin_id, guild_id):
        raise web.HTTPNotFound(
            text=json.dumps({"status": "error", "message": "No such page"}), content_type="application/json"
        )
    return plugin_id, guild_id, page


async def handle_public_page(request):
    plugin_id, guild_id, page = await _requested_public_page(request)
    html = _read_page(bot.plugins.loaded[plugin_id].manifest, page)
    if html is None:
        return web.json_response({"status": "error", "message": "Page file is missing"}, status=404)

    guild = bot.get_guild(guild_id) if guild_id else next(iter(bot.guilds), None)
    return web.json_response({
        "html": html,
        "title": page.title,
        "ui": page.ui,
        "server": {"id": str(guild.id), "name": guild.name, "is_main": guild_id is None} if guild else None,
    })


async def handle_public_endpoint(request):
    plugin_id, _, _ = await _requested_public_page(request)
    path = "/" + request.match_info["tail"]
    handler = plugin_endpoints.lookup_public(plugin_id, path)
    if handler is None:
        return web.json_response({"status": "error", "message": "No such page"}, status=404)

    try:
        result = await handler(request)
    except web.HTTPException:
        raise
    except Exception:
        # What went wrong is for the log, not for strangers.
        logging.exception("Public endpoint %s of %s failed", path, plugin_id)
        return web.json_response({"status": "error", "message": "Something went wrong."}, status=500)
    return web.json_response(result) if isinstance(result, dict) else result


async def handle_toggle_public_page(request):
    data = await request.json()
    plugin_id, enabled = data.get("plugin"), bool(data.get("enabled"))
    guild_id = requested_guild(data.get("guild"))

    if enabled and bot.plugins.public_page_of(plugin_id, guild_id) is None:
        return web.json_response(
            {"status": "error", "message": "This plugin has no public page, or is not running here."}, status=409
        )
    await public_pages.switch(plugin_id, guild_id, enabled)
    return web.json_response({"status": "ok"})


async def handle_list_plugin_endpoints(request):
    return web.json_response({"status": "ok", "endpoints": plugin_endpoints.declared()})

# ---------------------------------------------------------------------

# START INTERNAL API
async def start_internal_api():
    # A picture travels as text inside JSON, which makes it a third larger.
    app = web.Application(client_max_size=MAX_BODY_BYTES + 1)
    app.router.add_get("/internal/stats", handle_stats)
    app.router.add_get("/internal/servers", handle_servers)
    app.router.add_post("/internal/servers/several", handle_allow_several)
    app.router.add_post("/internal/servers/leave", handle_leave_server)
    app.router.add_get("/internal/presence", handle_presence)
    app.router.add_post("/internal/presence", handle_switch_presence)
    app.router.add_post("/internal/check-admin", handle_check_admin)
    app.router.add_get("/internal/plugins", handle_list_plugins)
    app.router.add_post("/internal/plugins/rescan", handle_rescan_plugins)
    app.router.add_post("/internal/plugins/toggle", handle_toggle_plugin)
    app.router.add_post("/internal/plugins/reload", handle_reload_plugin)
    app.router.add_post("/internal/plugins/settings", handle_plugin_settings)
    app.router.add_post("/internal/plugins/public", handle_toggle_public_page)
    app.router.add_get("/internal/plugins/image", handle_setting_image)
    app.router.add_post("/internal/plugins/installed", handle_plugin_installed)
    app.router.add_post("/internal/plugins/installed-elsewhere", handle_plugin_installed_elsewhere)
    app.router.add_post("/internal/plugins/packages-changed", handle_plugin_packages_changed)
    app.router.add_post("/internal/plugins/unload", handle_unload_plugin)
    app.router.add_get("/internal/plugin-endpoints", handle_list_plugin_endpoints)
    app.router.add_get("/internal/guild/options", handle_guild_options)
    app.router.add_get("/internal/plugin-pages", handle_list_plugin_pages)
    app.router.add_get("/internal/plugin-page/{plugin_id}", handle_plugin_page)
    app.router.add_get("/internal/public/{plugin_id}/page", handle_public_page)
    app.router.add_get("/internal/public/{plugin_id}/data/{tail:.*}", handle_public_endpoint)
    app.router.add_route("*", "/internal/plugin/{plugin_id}/{tail:.*}", handle_plugin_endpoint)
    # This API is only polled internally (e.g. every few seconds by the dashboard's
    # stats tab) — per-request access logs here are just noise in the log file.
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    # Every bot runs in the same container, so each needs a port of its own.
    port = int(os.getenv("DOPPLER_INTERNAL_PORT") or MAIN_PORT)
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Internal Bot API started on port {port}")

# ---------------------------------------------------------------------

# ---------------------------------------------------------------------

# ---------------------------------------------------------------------

# WHICH SERVERS THE BOT STAYS IN
# The first guild it is ever in becomes its main server and is persisted. Unless
# the operator allowed several, any other guild -- already joined or invited
# later -- is left immediately, so nobody can put the bot somewhere by surprise.
async def enforce_servers():
    await servers.load()

    if servers.home_is_undecided():
        if not bot.servers:
            return
        home_guild = bot.servers[0]
        await servers.set_home(home_guild.id)
        logging.info(f"Home guild locked to: {home_guild.name} ({home_guild.id})")

    for guild in bot.servers:
        if not servers.may_stay(guild.id):
            logging.warning(f"Leaving non-home guild: {guild.name} ({guild.id})")
            try:
                await guild.leave()
            except discord.HTTPException as e:
                logging.error(f"Failed to leave guild {guild.id}: {e}")

# ---------------------------------------------------------------------

# THE BOT'S OWN COMMANDS
# Everything else comes from plugins; this is the one command the bot itself
# provides, so an operator can read the running versions from inside Discord
# without opening the dashboard.
@bot.tree.command(name="bot-info", description="Show the bot, plugin API and installed plugin versions.")
@discord.app_commands.default_permissions(manage_guild=True)
async def bot_info(interaction: discord.Interaction):
    running = sorted(
        (plugin_id, entry) for plugin_id, entry in bot.plugins.loaded.items()
        if interaction.guild_id is None or bot.plugins.is_active(plugin_id, interaction.guild_id)
    )

    embed = discord.Embed(
        title="Doppler",
        colour=discord.Colour.blurple(),
        timestamp=datetime.now(timezone.utc),
    )
    embed.add_field(name="Bot version", value=f"`{__version__}`", inline=True)
    embed.add_field(name="Plugin API", value=f"`{CURRENT_API_VERSION}`", inline=True)
    embed.add_field(name="discord.py", value=f"`{discord.__version__}`", inline=True)

    if running:
        # A guild can install more plugins than one field can hold, and Discord
        # rejects the whole message rather than truncating it.
        lines = [
            f"{entry.manifest.icon} **{entry.manifest.name}** `{entry.manifest.version}`"
            for _, entry in running
        ]
        block, shown = "", 0
        for line in lines:
            if len(block) + len(line) + 1 > 1024:
                break
            block += line + "\n"
            shown += 1
        if shown < len(lines):
            block += f"...and {len(lines) - shown} more"
        embed.add_field(name=f"Active plugins ({len(running)})", value=block, inline=False)
    else:
        embed.add_field(name="Active plugins (0)", value="No plugins are running.", inline=False)

    total = len(bot.plugins.manifests)
    if total > len(running):
        embed.set_footer(text=f"{total - len(running)} installed but not running here")

    if bot.user and bot.user.display_avatar:
        embed.set_thumbnail(url=bot.user.display_avatar.url)

    await interaction.response.send_message(embed=embed, ephemeral=True)


# ---------------------------------------------------------------------

# WHAT THE PANEL OFFERS IN A CHANNEL / CATEGORY / ROLE PICKER
# A settings form that asks for an id makes the operator go hunting in Discord
# with developer mode on, and accepts a typo without complaint. The bot already
# knows the guild, so it answers with the actual list.
async def handle_guild_options(request):
    guild_id = requested_guild(request.query.get("guild"))
    guild = bot.get_guild(guild_id) if guild_id else next(iter(bot.guilds), None)

    if guild is None:
        return web.json_response(
            {"status": "error", "message": "The bot is not in a guild yet."}, status=503
        )

    categories = [{"id": str(c.id), "name": c.name} for c in guild.categories]

    channels = []
    for channel in guild.channels:
        if isinstance(channel, discord.CategoryChannel):
            continue
        kind = "voice" if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)) else "text"
        channels.append({
            "id": str(channel.id),
            "name": channel.name,
            "kind": kind,
            # Grouping by category is what makes a long list readable.
            "category": str(channel.category.id) if channel.category else "",
        })

    # @everyone is never a useful answer to "which role?", and a role above the
    # bot's own cannot be assigned by it anyway.
    roles = [
        {"id": str(r.id), "name": r.name}
        for r in reversed(guild.roles)
        if not r.is_default()
    ]

    return web.json_response({
        "status": "ok",
        "guild": {"id": str(guild.id), "name": guild.name},
        "categories": categories,
        "channels": channels,
        "roles": roles,
    })


# ---------------------------------------------------------------------

# SLASH COMMAND SYNC
# Also called after a plugin is enabled or reloaded, so its commands appear or
# disappear without waiting for a restart.
async def sync_commands() -> int:
    guilds = [g for g in bot.servers if servers.may_stay(g.id)]
    if not guilds:
        logging.warning("Bot is not in any guild, slash commands not synced.")
        return 0

    total = 0
    for guild in guilds:
        # copy_global_to() merges the global commands into whatever the guild copy
        # already holds, so a command whose plugin has been unloaded would stay
        # there and be re-uploaded on every sync. Clearing first makes the guild
        # copy an exact mirror of what is currently loaded.
        bot.tree.clear_commands(guild=guild)
        bot.tree.copy_global_to(guild=guild)
        for command in bot.tree.get_commands(guild=guild):
            if not bot.is_active_in(command.module, guild.id):
                kind = getattr(command, "type", discord.AppCommandType.chat_input)
                bot.tree.remove_command(command.name, guild=guild, type=kind)
        try:
            synced = await bot.tree.sync(guild=guild)
        except discord.HTTPException as e:
            # One server that refuses must not keep the others from getting theirs.
            logging.error(f"Slash command sync failed for guild {guild.name} ({guild.id}): {e}")
            continue
        logging.info(f"Synced {len(synced)} slash command(s) to guild: {guild.name} ({guild.id})")
        total += len(synced)
    return total

# ---------------------------------------------------------------------

# Discord rate limits guild command syncs, and discord.py waits the limit out
# silently -- which can be a full minute. The dashboard's HTTP request must not
# be held open for that: it times out at 15s and reports the bot as unreachable,
# even though the plugin change already applied. So request handlers schedule
# the sync instead of awaiting it.
_sync_task: asyncio.Task | None = None
_sync_again = False


async def _sync_worker():
    global _sync_task, _sync_again
    try:
        while True:
            # A change landing while this is rate-limited would otherwise be left
            # out, because the payload is built before the wait.
            _sync_again = False
            await sync_commands()
            if not _sync_again:
                break
    except Exception:
        logging.exception("Slash command sync failed.")
    finally:
        _sync_task = None


def schedule_sync() -> None:
    """Sync slash commands in the background, one run at a time."""
    global _sync_task, _sync_again
    if _sync_task is not None:
        _sync_again = True
        return
    _sync_task = asyncio.create_task(_sync_worker())


# ---------------------------------------------------------------------

# EVENTS
@bot.event
async def on_ready():
    logging.info(f"Logged in as {bot.user}")

    await enforce_servers()
    await sync_commands()

# ---------------------------------------------------------------------

# An invite is refused by leaving again, unless several servers are allowed.
@bot.event
async def on_guild_join(guild: discord.Guild):
    await enforce_servers()
    if servers.may_stay(guild.id):
        schedule_sync()

# ---------------------------------------------------------------------

# Seconds a bot that has stopped gets to close what it has open. Less than the
# supervisor allows when it is the one stopping it.
EXIT_SECONDS = 5.0


def exit_for_certain() -> None:
    """End this process shortly, also if a plugin does not let go.

    Python waits for every thread and task when it exits. One that a plugin left
    behind would keep a bot that is already off Discord from ever exiting, and the
    supervisor only starts it again once it has.
    """
    def give_up():
        logging.error("A plugin kept the bot from closing. Ending it anyway.")
        os._exit(1)

    timer = threading.Timer(EXIT_SECONDS, give_up)
    timer.daemon = True
    timer.start()


# MAIN START FUNCTION
# ---------------------------------------------------------------------

# How long between checks while first-run setup is still being filled in.
TOKEN_POLL_SECONDS = 3


async def wait_for_token() -> str:
    """Block until a bot token exists, however long that takes.

    The container used to exit here and let the restart policy bring it back,
    which worked but left a restart every few seconds until someone finished
    setup -- each one writing its own log file, so a slow setup could evict
    every earlier log. Waiting costs nothing: the internal API is already
    listening by this point, so the dashboard can talk to this process while
    the operator is still typing.
    """
    token = await resolve_token()
    if token:
        return token

    logging.info(
        "No bot token configured yet. Waiting for first-run setup to be finished "
        "in the dashboard; nothing else is needed to bring the bot up."
    )
    while not token:
        await asyncio.sleep(TOKEN_POLL_SECONDS)
        token = await resolve_token()

    logging.info("Bot token received. Connecting to Discord.")
    return token


async def main():
    try:
        logging.info(f"Doppler {__version__} starting up.")
        logging.info("Initializing SQLite database...")
        await init_db()
        await servers.load()
        logging.info("Database initialized successfully.")

        await start_internal_api()

        token = await wait_for_token()

        # The bot keeps this very object, and reads it when it connects. Before the
        # plugins, so that they can tell in setup().
        intents.presences = await presence.should_ask_for(token)

        async with bot:
            try:
                await bot.plugins.load_all()
                await bot.start(token)
            finally:
                exit_for_certain()

    finally:
        await close_db()
        logging.info(f"DB connection succecfuly closed.")

if __name__ == "__main__":
    setup_logging()
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logging.info("Bot execution stopped safely.")