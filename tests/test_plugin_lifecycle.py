"""Failed plugin starts, and what one bot sees of another's plugins.

Runs the real loader and databases over a temporary folder, against a real
discord.py bot that never logs in:

    python -m unittest discover tests
"""

import asyncio
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import discord
from discord.ext import commands

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dopplerbot import database, instances  # noqa: E402
from dopplerbot.plugins import api, endpoints, loader, manifest, trust  # noqa: E402

ADDED_BOT = "123456789012345678"

# Uses every way of registering something, then fails if the marker file exists.
CRASHING = """
    import asyncio
    from pathlib import Path

    from discord import app_commands
    from discord.ext import commands, tasks
    import discord

    from dopplerbot.plugins.api import Plugin, PluginSetting

    class Buttons(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=None)

        @discord.ui.button(label="x", custom_id="crashy:x")
        async def press(self, interaction, button):
            pass

    class Good(commands.Cog):
        @commands.Cog.listener()
        async def on_message(self, message):
            pass

        @app_commands.command(name="good")
        async def good(self, interaction):
            pass

    class Late(commands.Cog):
        '''Fails halfway through add_cog(): "taken" belongs to the bot.'''

        @commands.Cog.listener()
        async def on_message(self, message):
            pass

        @app_commands.command(name="before")
        async def before(self, interaction):
            pass

        @app_commands.command(name="taken")
        async def taken(self, interaction):
            pass

    @app_commands.context_menu(name="Direct")
    async def direct(interaction, message: discord.Message):
        pass

    async def on_raw(payload):
        pass

    @tasks.loop(seconds=0.01)
    async def ticking():
        pass

    class Crashy(Plugin):
        SETTINGS = (PluginSetting("greeting", default="hi"),)

        async def setup(self):
            await self.ctx.db.execute("CREATE TABLE IF NOT EXISTS kept (n)")
            await self.ctx.add_cog(Good())
            self.ctx.add_view(Buttons())
            self.ctx.add_endpoint("GET", "/items", self.items)
            self.bot.add_listener(on_raw, "on_raw_reaction_add")
            self.bot.tree.add_command(direct)
            self.task = asyncio.create_task(self.background(), name="crashy-background")
            ticking.start()
            await asyncio.sleep(0.02)
            if Path(MARKER).exists():
                await self.ctx.add_cog(Late())

        async def background(self):
            while True:
                await self.ctx.db.execute("INSERT INTO kept VALUES (1)")
                await asyncio.sleep(0.001)

        async def items(self, request):
            return {}

        async def teardown(self):
            self.task.cancel()
            ticking.cancel()
            self.bot.remove_listener(on_raw, "on_raw_reaction_add")
            self.bot.tree.remove_command("Direct", type=discord.AppCommandType.message)
"""


class PluginTest(unittest.IsolatedAsyncioTestCase):
    """The loader over an empty plugins folder; install() puts something in it."""

    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plugins = self.root / "plugins"
        self.plugins.mkdir()
        self.marker = self.root / "crash"

        for target, name, value in (
            (instances, "SAVEDATA_ROOT", self.root / "savedata"),
            (api, "SAVEDATA_DIR", self.root / "savedata"),
            (loader, "PLUGIN_ROOTS", (self.plugins,)),
            (trust, "is_trusted", lambda plugin_id: True),
            (database, "_db_lock", asyncio.Lock()),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        self.bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        self.bot.plugins = self.registry = loader.PluginRegistry(self.bot)

        @self.bot.tree.command(name="taken")
        async def taken(interaction):
            pass

    async def asyncTearDown(self):
        await self.registry.unload_all()
        await database.close_db()

    def install(self, plugin_id: str, code: str, **fields):
        folder = self.plugins / plugin_id
        folder.mkdir(exist_ok=True)
        (folder / "plugin.py").write_text(textwrap.dedent(code).replace("MARKER", repr(str(self.marker))))
        (folder / "plugin.json").write_text(json.dumps(
            {"id": plugin_id, "name": plugin_id, "version": "1", "api_version": "2.1", **fields}
        ))
        self.registry.discover()


class LifecycleTest(PluginTest):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.before = self.registered()

    def registered(self) -> dict:
        return {
            "cogs": set(self.bot.cogs),
            "commands": {(c.name, type(c).__name__) for c in self.bot.tree._get_all_commands()},
            "listeners": {name for name, found in self.bot.extra_events.items() if found},
            "views": len(self.bot.persistent_views),
            "endpoints": endpoints.declared(),
            "tasks": len(asyncio.all_tasks()),
            "modules": {m for m in sys.modules if m.startswith("doppler_plugins.")},
        }

    async def test_a_failed_start_leaves_nothing_and_can_be_repeated(self):
        self.install("crashy", CRASHING)
        self.marker.touch()

        for _ in range(2):
            with self.assertLogs("plugins", "ERROR"):
                self.assertFalse(await self.registry.load("crashy"))
            self.assertIn("taken", self.registry.errors["crashy"])
            self.assertEqual(self.registered(), self.before)

        self.marker.unlink()
        self.assertTrue(await self.registry.load("crashy"))
        self.assertNotIn("crashy", self.registry.errors)
        self.assertIn("Good", self.bot.cogs)
        # Its data was kept through the failures.
        self.assertTrue(await self.registry.loaded["crashy"].context.db.fetchone("SELECT n FROM kept"))

    async def test_tasks_of_a_working_plugin_are_left_alone(self):
        self.install("crashy", CRASHING)
        self.assertTrue(await self.registry.load("crashy"))
        self.install("broken", "raise RuntimeError('no')")
        with self.assertLogs("plugins", "ERROR"):
            self.assertFalse(await self.registry.load("broken"))
        self.assertFalse(self.registry.loaded["crashy"].instance.task.done())

    async def test_a_plugin_that_cleans_up_itself_still_reports_its_own_error(self):
        self.install("careful", """
            from dopplerbot.plugins.api import Plugin

            class Careful(Plugin):
                async def setup(self):
                    try:
                        await self.ctx.db.execute("CREATE TABLE t (n)")
                        raise RuntimeError("mine")
                    except Exception:
                        await self.ctx._unregister()
                        raise
        """)
        with self.assertLogs("plugins", "ERROR"):
            self.assertFalse(await self.registry.load("careful"))
        self.assertEqual(self.registry.errors["careful"], "RuntimeError: mine")
        self.assertEqual(self.registered(), self.before)

    async def test_starting_twice_at_once_starts_it_once(self):
        self.install("crashy", CRASHING)
        self.assertEqual(
            await asyncio.gather(self.registry.load("crashy"), self.registry.load("crashy")), [True, True]
        )
        self.assertIn("Good", self.bot.cogs)

    async def test_a_plugin_can_turn_itself_off_while_starting(self):
        self.install("shy", """
            from dopplerbot.plugins.api import Plugin

            class Shy(Plugin):
                async def setup(self):
                    await self.bot.plugins.set_enabled(self.ctx.id, False)
        """)
        await asyncio.wait_for(self.registry.load("shy"), 5)

    async def test_services_of_a_failed_start_are_stopped(self):
        self.install("crashy", "raise RuntimeError('no')")
        self.install("served", """
            from dopplerbot.plugins.api import Plugin

            class Served(Plugin):
                async def setup(self):
                    raise RuntimeError("no")
        """, services=[{"name": "db", "image": "redis:7", "port": 6379}])
        self.install("unimportable", "raise RuntimeError('no')", services=[{"name": "db", "image": "redis:7"}])
        with mock.patch.object(api.ServiceManager, "stop", mock.AsyncMock(return_value=["x"])) as stop:
            with self.assertLogs("plugins", "ERROR"):
                await self.registry.load("crashy")
                stop.assert_not_awaited()
                await self.registry.load("served")
                await self.registry.reload("unimportable")
        self.assertEqual(stop.await_count, 2)

    async def test_a_plugin_of_another_bot_is_not_this_bots(self):
        self.install("one", "from dopplerbot.plugins.api import Plugin\nclass One(Plugin): pass")
        self.install("two", "from dopplerbot.plugins.api import Plugin\nclass Two(Plugin): pass")
        with mock.patch.object(instances, "CURRENT_BOT_ID", ADDED_BOT):
            await self.registry.set_enabled("one", True)
            has_plugin = self.registry.loaded["one"].context.has_plugin

            # Installed while this bot was stopped, then while it was running.
            self.assertFalse(has_plugin("two"))
            await self.registry.adopt_shared_install("two")
            self.assertFalse(has_plugin("two"))
            self.assertFalse(await self.registry.is_enabled("two"))
            self.assertFalse(await self.registry.has_enabled_state("two"))

            await self.registry.set_enabled("two", True)
            self.assertTrue(has_plugin("two"))
            await self.registry.set_enabled("two", False)
            self.assertTrue(has_plugin("two"))
            self.assertFalse(has_plugin("missing"))

    def test_api_versions(self):
        accepted = {v: manifest.is_api_compatible(v) for v in ("2.0", "2.1", "2.2", "2.3", "2.4", "2.5", "2.6", "2.7", "1.0")}
        self.assertEqual(
            accepted, {"2.0": True, "2.1": True, "2.2": True, "2.3": True, "2.4": True, "2.5": True, "2.6": True, "2.7": False, "1.0": False}
        )


if __name__ == "__main__":
    unittest.main()
