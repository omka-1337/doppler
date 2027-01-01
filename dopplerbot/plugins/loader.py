"""Plugin discovery, loading and hot-reloading.

Plugins live in ``plugins/`` at the repo root: the broker installs them there
from a configured source, and the directory is mounted **read-only** into the
bot. There is deliberately no second root inside the bot's own package -- one
that plugin code could write to would let a plugin plant a plugin, and the
broker would have no way to tell it apart from something an operator installed.

Every plugin is imported under a single synthetic package, ``doppler_plugins``,
whose search path is those two roots. That buys two things: a plugin's own
files can import each other relatively (``from .helpers import x``), and
unloading is just dropping one module prefix out of ``sys.modules`` -- which is
what makes reloading a plugin without restarting the bot possible.
"""

import asyncio
import importlib
import importlib.machinery
import json
import importlib.util
import inspect
import logging
import sys
import traceback
import types
from collections import defaultdict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from dopplerbot import instances, servers
from dopplerbot.database import get_settings_by_category, set_settings
from dopplerbot.plugins import packages, public, trust
from dopplerbot.plugins.api import (
    ID_LIST_TYPES,
    Plugin,
    PluginContext,
    ServiceManager,
    ServiceUnavailable,
    SettingType,
)
from dopplerbot.plugins.manifest import (
    PLUGIN_PACKAGE,
    PluginManifest,
    PluginManifestError,
    load_manifest,
)

log = logging.getLogger("plugins")

_REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALLED_ROOT = _REPO_ROOT / "plugins"

PLUGIN_ROOTS = (INSTALLED_ROOT,)

# Written by the broker; read-only here. Says which source each plugin came
# from, so the dashboard can show it and offer to uninstall.
INSTALLED_RECORD = _REPO_ROOT / "config" / "installed.json"

# Settings category holding each plugin's on/off state, keyed by plugin id.
ENABLED_CATEGORY = "Plugins"

# Stored in place of "false" for a plugin that was only ever installed for some
# other bot. Both mean off; this one also means it was never wanted here.
NEVER_ENABLED = "unused"

# How long a failed plugin's tasks get to react to being cancelled.
CANCEL_SECONDS = 5.0


@dataclass
class LoadedPlugin:
    manifest: PluginManifest
    instance: Plugin
    context: PluginContext


def _install_plugin_package():
    """Register the synthetic ``doppler_plugins`` package over both roots."""
    for root in PLUGIN_ROOTS:
        root.mkdir(parents=True, exist_ok=True)

    search_paths = [str(root) for root in PLUGIN_ROOTS]

    existing = sys.modules.get(PLUGIN_PACKAGE)
    if existing is not None:
        existing.__path__ = search_paths  # type: ignore[attr-defined]
        return

    spec = importlib.machinery.ModuleSpec(PLUGIN_PACKAGE, None, is_package=True)
    spec.submodule_search_locations = search_paths  # type: ignore[assignment]
    package = types.ModuleType(PLUGIN_PACKAGE)
    package.__spec__ = spec
    package.__path__ = search_paths  # type: ignore[attr-defined]
    sys.modules[PLUGIN_PACKAGE] = package


def _find_plugin_class(module: types.ModuleType, plugin_id: str) -> type[Plugin]:
    """A plugin module names its class ``PLUGIN``, or defines exactly one."""
    candidate = getattr(module, "PLUGIN", None)
    if inspect.isclass(candidate) and issubclass(candidate, Plugin):
        return candidate

    found = [
        obj
        for obj in vars(module).values()
        if inspect.isclass(obj)
        and issubclass(obj, Plugin)
        and obj is not Plugin
        and obj.__module__ == module.__name__
    ]
    if len(found) == 1:
        return found[0]
    if not found:
        raise PluginManifestError(
            f"{plugin_id!r}: entrypoint defines no Plugin subclass "
            "(subclass dopplerbot.plugins.api.Plugin, or set PLUGIN = YourClass)."
        )
    raise PluginManifestError(
        f"{plugin_id!r}: entrypoint defines several Plugin subclasses "
        f"({', '.join(c.__name__ for c in found)}); set PLUGIN = YourClass to pick one."
    )


def _purge_modules(module_prefix: str):
    """Drop a plugin's modules so the next import reads the code from disk."""
    doomed = [
        name
        for name in sys.modules
        if name == module_prefix or name.startswith(module_prefix + ".")
    ]
    for name in doomed:
        del sys.modules[name]
    importlib.invalidate_caches()



# Discord ids are 64-bit, and JSON numbers become doubles in a browser -- an id
# like ...763230 comes back as ...763200, silently off by a few digits. The
# panel would then fail to match it against the real channel, and saving the
# form would write the rounded value back. These go out as strings; the plugin
# side still gets ints from ctx.settings.
_ID_TYPES = (SettingType.CHANNEL, SettingType.CATEGORY, SettingType.ROLE)


def _for_the_panel(values: dict, schema) -> dict:
    """The values of the settings in the schema, as the panel needs them."""
    def shown(setting):
        value = values[setting.key]
        if setting.type in _ID_TYPES:
            return str(value)
        if setting.type in ID_LIST_TYPES:
            return [str(i) for i in value]
        if setting.type is SettingType.IMAGE:
            return value.name if value else ""
        return value

    return {s.key: shown(s) for s in schema}


class StartupTasks:
    """The asyncio tasks a plugin starts while it is coming up.

    A plugin that crashes in setup() never gets the chance to cancel what it
    already started, so the loader has to know which tasks those are. They are
    found through the context they inherit, which covers tasks started by a
    library on the plugin's behalf and leaves the rest of the bot's alone.
    """

    _current: ContextVar["StartupTasks | None"] = ContextVar("plugin_startup_tasks", default=None)

    def __init__(self):
        self._tasks: set[asyncio.Task] | None = set()

    def __enter__(self) -> "StartupTasks":
        self._install_factory()
        self._token = self._current.set(self)
        return self

    def __exit__(self, *exc_info):
        self._current.reset(self._token)
        # The tasks of a plugin that came up keep this object in their context
        # for as long as they run, so it must stop collecting.
        self._tasks = None

    @classmethod
    def _install_factory(cls):
        loop = asyncio.get_running_loop()
        previous = loop.get_task_factory()
        if getattr(previous, "tracks_plugins", False):
            return

        def factory(loop, coro, **kwargs):
            task = previous(loop, coro, **kwargs) if previous else asyncio.Task(coro, loop=loop, **kwargs)
            starting = cls._current.get()
            if starting is not None and starting._tasks is not None:
                starting._tasks.add(task)
            return task

        factory.tracks_plugins = True
        loop.set_task_factory(factory)

    async def cancel(self) -> list[asyncio.Task]:
        """Cancel everything still running. Returns what refused to stop."""
        deadline = asyncio.get_running_loop().time() + CANCEL_SECONDS
        # Repeated, because a task can start another while it is shutting down.
        while pending := [t for t in self._tasks if not t.done()]:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return pending
            for task in pending:
                task.cancel()
            await asyncio.wait(pending, timeout=remaining)
        return []


# Plugins whose lifecycle lock the current code already runs under.
_locked: ContextVar[frozenset[str]] = ContextVar("locked_plugins", default=frozenset())


class PluginRegistry:
    """Owns the lifecycle of every plugin for one bot process."""

    def __init__(self, bot):
        self.bot = bot
        self.manifests: dict[str, PluginManifest] = {}
        self.loaded: dict[str, LoadedPlugin] = {}
        # Discovery/load failures, kept so the dashboard can show what broke
        # instead of the user having to read the log.
        self.errors: dict[str, str] = {}
        # What ENABLED_CATEGORY held when it was last read.
        self._states: dict[str, str] = {}
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        _install_plugin_package()

    # ---------------------------------------------------------------- discovery

    @staticmethod
    def _installed_record() -> dict:
        try:
            return json.loads(INSTALLED_RECORD.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def discover(self) -> dict[str, PluginManifest]:
        """Re-scan both roots for valid plugin directories."""
        self.manifests = {}
        self.errors = {}

        for root in PLUGIN_ROOTS:
            if not root.is_dir():
                continue
            for entry in sorted(root.iterdir()):
                if not entry.is_dir() or entry.name.startswith((".", "_")):
                    continue
                try:
                    manifest = load_manifest(entry)
                except PluginManifestError as e:
                    self.errors[entry.name] = str(e)
                    log.warning("Ignoring %s: %s", entry, e)
                    continue

                if manifest.id in self.manifests:
                    self.errors[manifest.id] = (
                        f"Duplicate plugin id, ignoring {entry} "
                        f"(already provided by {self.manifests[manifest.id].path})."
                    )
                    log.warning(self.errors[manifest.id])
                    continue

                self.manifests[manifest.id] = manifest

        log.info("Discovered %d plugin(s): %s", len(self.manifests), ", ".join(self.manifests) or "none")
        return self.manifests

    # ------------------------------------------------------------ enabled state

    async def _read_states(self) -> dict[str, str]:
        self._states = await get_settings_by_category(ENABLED_CATEGORY)
        return self._states

    async def _write_state(self, plugin_id: str, state: str) -> None:
        await set_settings(plugin_id, state, ENABLED_CATEGORY)
        self._states[plugin_id] = state

    def _enabled_by_default(self, plugin_id: str) -> bool:
        # The plugins folder is shared by every bot, so an added bot starts out
        # with whatever the others installed. It runs only what it was told to.
        if instances.CURRENT_BOT_ID != instances.MAIN_BOT_ID:
            return False
        manifest = self.manifests.get(plugin_id)
        return manifest.default_enabled if manifest else False

    async def is_enabled(self, plugin_id: str) -> bool:
        states = await self._read_states()
        if plugin_id in states:
            return states[plugin_id].strip().lower() == "true"
        return self._enabled_by_default(plugin_id)

    async def has_enabled_state(self, plugin_id: str) -> bool:
        """Whether anyone has decided about this plugin for this bot yet."""
        return (await self._read_states()).get(plugin_id, NEVER_ENABLED) != NEVER_ENABLED

    def is_used(self, plugin_id: str) -> bool:
        """Whether this bot has the plugin, on or off; see ctx.has_plugin."""
        if plugin_id not in self.manifests:
            return False
        if plugin_id in self._states:
            return self._states[plugin_id] != NEVER_ENABLED
        return self._enabled_by_default(plugin_id)

    def is_active(self, plugin_id: str, guild_id: int) -> bool:
        """Whether a plugin may do anything in a server.

        Always in the main one. Elsewhere only if the plugin keeps settings per
        server and was switched on there: any other would treat both servers as
        one, and post what happens here to the main server's channels.
        """
        if servers.is_home(guild_id):
            return True
        entry = self.loaded.get(plugin_id)
        manifest = entry.manifest if entry else self.manifests.get(plugin_id)
        return (
            servers.allows_several()
            and manifest is not None
            and manifest.per_server
            and servers.is_switched_on(plugin_id, guild_id)
        )

    async def adopt_shared_install(self, plugin_id: str) -> None:
        """Follow an install or upgrade made through another bot's dashboard.

        Running plugins move to the new code. A plugin new to this bot is
        recorded as off, or a restart would quietly turn it on here because of
        what someone installed for a different bot.
        """
        self.discover()
        if plugin_id in self.loaded:
            await self.reload(plugin_id)
        elif plugin_id in self.manifests and not await self.has_enabled_state(plugin_id):
            await self._write_state(plugin_id, NEVER_ENABLED)

    async def set_enabled(self, plugin_id: str, enabled: bool) -> bool:
        """Persist a plugin's on/off state and apply it immediately."""
        await self._write_state(plugin_id, "true" if enabled else "false")
        if enabled:
            return await self.load(plugin_id)
        # Turning a plugin off should also take its sidecar containers down;
        # a reload should not, or every reload would restart them.
        await self.unload(plugin_id, stop_services=True)
        return True

    # ---------------------------------------------------------------- lifecycle

    @asynccontextmanager
    async def _exclusive(self, plugin_id: str):
        """One lifecycle change at a time per plugin.

        Two starts at once would trip over each other's commands, and cleaning
        up after the one that fails would take the other down with it.
        """
        held = _locked.get()
        if plugin_id in held:
            # A plugin managing itself from its own setup() or teardown().
            yield
            return
        async with self._locks[plugin_id]:
            token = _locked.set(held | {plugin_id})
            try:
                yield
            finally:
                _locked.reset(token)

    async def load(self, plugin_id: str) -> bool:
        """Import and start one plugin. Returns whether it came up."""
        async with self._exclusive(plugin_id):
            return await self._load(plugin_id)

    async def _load(self, plugin_id: str) -> bool:
        if plugin_id in self.loaded:
            return True

        manifest = self.manifests.get(plugin_id)
        if manifest is None:
            self.errors[plugin_id] = "Plugin not found."
            log.error("Cannot load %r: not discovered.", plugin_id)
            return False

        packages.activate(plugin_id)
        # Older plugins start regardless, as they always have: some declare a
        # package that they can do without.
        if manifest.targets_api(2, 6) and (needed := packages.needed(manifest)):
            self.errors[plugin_id] = f"Needs Python packages that are not approved yet: {', '.join(needed)}"
            log.warning("Not starting %r. %s", plugin_id, self.errors[plugin_id])
            await self._stop_services(manifest)
            return False

        context = None
        with StartupTasks() as tasks:
            try:
                await self._read_states()

                # The entrypoint may be a plain file or a package __init__; import
                # the plugin directory as a package either way.
                module = importlib.import_module(manifest.module_name)
                entry_stem = Path(manifest.entrypoint).stem
                if entry_stem != "__init__":
                    module = importlib.import_module(f"{manifest.module_name}.{entry_stem}")

                plugin_class = _find_plugin_class(module, plugin_id)
                context = PluginContext(manifest, self.bot, plugin_class.SETTINGS)
                await context.settings.seed_defaults()

                instance = plugin_class(context)
                await instance.setup()

            except Exception as e:
                self.errors[plugin_id] = f"{type(e).__name__}: {e}"
                log.error("Failed to load plugin %r:\n%s", plugin_id, traceback.format_exc())
                await self._clean_up_failed_start(manifest, context, tasks)
                await self._stop_services(manifest)
                return False
            except BaseException:
                # The bot is shutting down. Sidecars stay up for the next start,
                # as they do for a plugin that was running.
                await self._clean_up_failed_start(manifest, context, tasks)
                raise

        self.loaded[plugin_id] = LoadedPlugin(manifest, instance, context)
        self.errors.pop(plugin_id, None)
        log.info("Loaded plugin: %s v%s", manifest.name, manifest.version)
        return True

    async def _clean_up_failed_start(
        self, manifest: PluginManifest, context: PluginContext | None, tasks: StartupTasks
    ) -> None:
        """Take back everything a plugin did before its start failed.

        Its settings and files stay: they may be from an earlier version that
        worked, and are what the next attempt starts from.
        """
        # First, so that nothing is still using what goes away below.
        for task in await tasks.cancel():
            log.warning("A task of %r did not stop: %r", manifest.id, task)

        if context is not None:
            await context._unregister()

        # What bypassed the context: listeners and commands added to the bot
        # directly, and those of a cog that failed halfway through add_cog().
        # This is what discord.py runs when an extension of its own fails, but
        # it is not public, so a version without it only loses this step.
        try:
            await self.bot._remove_module_references(manifest.module_name)
        except Exception:
            log.exception("Could not remove everything %r registered", manifest.id)

        _purge_modules(manifest.module_name)

    async def _stop_services(self, manifest: PluginManifest) -> None:
        if not manifest.services:
            return
        try:
            # Without a context: a plugin whose new code cannot even be imported
            # may still have containers up from before the reload.
            stopped = await ServiceManager(manifest, None, log).stop()
            if stopped:
                log.info("Stopped sidecar service(s) for %r: %s", manifest.id, ", ".join(stopped))
        except ServiceUnavailable as e:
            log.warning("Could not stop %r's services: %s", manifest.id, e)

    async def unload(self, plugin_id: str, stop_services: bool = False) -> bool:
        """Stop one plugin and remove everything it registered.

        `stop_services` also takes down the plugin's sidecar containers. It is
        off for reloads, so swapping a plugin's code doesn't bounce a service
        that takes a while to come back.
        """
        async with self._exclusive(plugin_id):
            return await self._unload(plugin_id, stop_services)

    async def _unload(self, plugin_id: str, stop_services: bool = False) -> bool:
        entry = self.loaded.pop(plugin_id, None)
        if entry is None:
            return False

        try:
            await entry.instance.teardown()
        except Exception:
            log.error("teardown() failed for %r:\n%s", plugin_id, traceback.format_exc())

        # Runs even if teardown() raised, so a buggy plugin can't leave its
        # cogs and views wired into the bot.
        await entry.context._unregister()

        # Sidecars go last, once the plugin has had its say. Pulling a service
        # out from under still-running code means the client that was talking
        # to it sees an unexpected drop -- and a library that reconnects on its
        # own will then retry a host that no longer resolves, forever.
        if stop_services:
            await self._stop_services(entry.manifest)

        _purge_modules(entry.manifest.module_name)

        log.info("Unloaded plugin: %s", entry.manifest.name)
        return True

    async def reload(self, plugin_id: str) -> bool:
        """Swap in the plugin's code from disk without restarting the bot."""
        async with self._exclusive(plugin_id):
            return await self._reload(plugin_id)

    async def _reload(self, plugin_id: str) -> bool:
        await self._unload(plugin_id)
        # Re-read the manifest too: a reload should pick up a bumped version or
        # a changed entrypoint, not just changed Python.
        manifest = self.manifests.get(plugin_id)
        if manifest is not None and manifest.path is not None:
            try:
                self.manifests[plugin_id] = load_manifest(manifest.path)
            except PluginManifestError as e:
                self.errors[plugin_id] = str(e)
                log.error("Cannot reload %r: %s", plugin_id, e)
                await self._stop_services(manifest)
                return False
        return await self._load(plugin_id)

    async def packages_changed(self, plugin_id: str) -> bool:
        """Start a plugin with the packages that were just approved for it.

        Returns whether the bot has to restart first, because it already runs
        another version of one of them.
        """
        outdated = packages.is_outdated(plugin_id)
        if plugin_id in self.manifests and await self.is_enabled(plugin_id):
            await self.reload(plugin_id)
        return outdated

    async def load_all(self):
        """Discover everything and start whatever is enabled."""
        self.discover()
        for plugin_id in self.manifests:
            if await self.is_enabled(plugin_id):
                await self.load(plugin_id)
            else:
                log.info("Skipped disabled plugin: %s", plugin_id)

    async def unload_all(self):
        for plugin_id in list(self.loaded):
            await self.unload(plugin_id)

    # ------------------------------------------------------------- dashboard IO

    def public_page_of(self, plugin_id: str, guild_id: int | None):
        """The public page a plugin could show for a server, if it is turned on."""
        entry = self.loaded.get(plugin_id)
        if entry is None or not entry.manifest.public_page or not trust.is_trusted(plugin_id):
            return None
        if guild_id is not None and not self.is_active(plugin_id, guild_id):
            return None
        return entry.manifest.public_page

    async def _describe_public_page(self, plugin_id: str, guild_id: int | None) -> dict | None:
        page = self.public_page_of(plugin_id, guild_id)
        return page and {
            "title": page.title,
            "on": await public.is_on(plugin_id, guild_id),
            "path": public.address(plugin_id, guild_id),
        }

    async def describe(self, guild_id: int | None = None) -> list[dict]:
        """Everything the dashboard needs to render the plugins page.

        With a guild id, as seen from that server: ``active`` is its own switch,
        and the settings are its own, without the ones all servers share.
        """
        installed = self._installed_record()
        out = []
        for plugin_id, manifest in self.manifests.items():
            entry = self.loaded.get(plugin_id)
            settings = entry.context.settings if entry else None
            schema = settings.schema if settings else []
            if guild_id is not None:
                if settings and entry.manifest.per_server:
                    schema = [s for s in schema if not s.shared]
                    settings = settings.for_guild(guild_id)
                else:
                    settings, schema = None, []
            out.append({
                **manifest.to_dict(),
                "services": [service.to_dict() for service in manifest.services],
                # The source it was installed from, or "local" for a directory
                # someone put there by hand -- which the broker cannot uninstall
                # and does not consider trusted.
                "installed_from": installed.get(plugin_id, {}).get("source", "local"),
                "enabled": await self.is_enabled(plugin_id),
                "running": entry is not None,
                "active": guild_id is None or self.is_active(plugin_id, guild_id),
                "public_page": await self._describe_public_page(plugin_id, guild_id),
                "error": self.errors.get(plugin_id),
                "packages_needed": packages.needed(manifest),
                "settings_schema": [s.to_dict() for s in schema if not s.hidden],
                "values": _for_the_panel(await settings.all(), schema) if settings else {},
            })
        return out
