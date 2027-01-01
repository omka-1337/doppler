"""One bot in several Discord servers.

Runs the real bot object, loader, databases and internal API over a temporary
folder. The servers are discord.py's own objects; nothing connects to Discord:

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
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dopplerbot import bot as core, database, instances, servers  # noqa: E402
from dopplerbot.plugins import api, loader, trust  # noqa: E402

MAIN, OTHER = 100000000000000001, 200000000000000002

PLUGIN = """
    import discord
    from discord import app_commands
    from discord.ext import commands

    from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

    HEARD = []

    async def direct_listener(member):
        HEARD.append(("direct", member.guild.id))

    class Buttons(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=None)

        @discord.ui.button(label="x", custom_id="ID:x")
        async def press(self, interaction, button):
            HEARD.append(("button", interaction.guild_id))

    class Listener(commands.Cog, name="ID"):
        @commands.Cog.listener()
        async def on_member_join(self, member):
            HEARD.append(("cog", member.guild.id))

        @app_commands.command(name="ID-command")
        async def command(self, interaction):
            HEARD.append(("command", interaction.guild_id))

    class Example(Plugin):
        SETTINGS = (
            PluginSetting("channel", SettingType.CHANNEL, default=0),
            PluginSetting("text", default="hi"),
            PluginSetting("api_key", SettingType.SECRET, shared=SHARED),
            PluginSetting("state", hidden=True),
        )

        async def setup(self):
            self.heard = HEARD
            self.view = Buttons()
            await self.ctx.add_cog(Listener())
            self.ctx.add_view(self.view)
            self.bot.add_listener(direct_listener, "on_member_join")
            self.ctx.add_endpoint("GET", "/server", self.server)
            self.ctx.add_endpoint("GET", "/private", self.server)
            self.ctx.add_public_endpoint("/server", self.server)
            self.ctx.add_public_endpoint("/broken", self.broken)

        async def server(self, request):
            guild = self.ctx.request_guild(request)
            return {"id": guild.id}

        async def broken(self, request):
            raise RuntimeError("SECRET")

        async def teardown(self):
            self.bot.remove_listener(direct_listener, "on_member_join")
"""


class ServersTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.plugins = root / "plugins"
        self.plugins.mkdir()

        self.bot = core.DopplerBot(
            command_prefix="!", intents=discord.Intents.default(), tree_cls=core.DopplerTree
        )
        for target, name, value in (
            (instances, "SAVEDATA_ROOT", root / "savedata"),
            (api, "SAVEDATA_DIR", root / "savedata"),
            (loader, "PLUGIN_ROOTS", (self.plugins,)),
            (trust, "is_trusted", lambda plugin_id: True),
            (database, "_db_lock", asyncio.Lock()),
            (core, "bot", self.bot),
            (core, "schedule_sync", mock.Mock()),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        self.registry = self.bot.plugins = loader.PluginRegistry(self.bot)
        self.bot.loop = asyncio.get_running_loop()
        self.bot._connection.user = mock.Mock(id=1)
        self.left = []
        await servers.load()

        # OTHER first: the order Discord sends them in means nothing.
        self.other = self.join(OTHER, "Other")
        self.main = self.join(MAIN, "Main")

    async def asyncTearDown(self):
        await self.registry.unload_all()
        await database.close_db()

    def join(self, guild_id, name):
        guild = discord.Guild(data={"id": str(guild_id), "name": name}, state=self.bot._connection)
        self.bot._connection._add_guild(guild)

        async def leave():
            self.left.append(guild.id)
            self.bot._connection._remove_guild(guild)

        patch = mock.patch.object(discord.Guild, "leave", lambda g: leave_of[g.id]())
        leave_of[guild_id] = leave
        patch.start()
        self.addCleanup(patch.stop)
        return guild

    async def several(self):
        await servers.set_home(MAIN)
        await servers.allow_several(True)

    async def install(self, plugin_id, **fields):
        folder = self.plugins / plugin_id
        folder.mkdir()
        (folder / "public.html").write_text("<p>Board</p>")
        code = textwrap.dedent(PLUGIN).replace("ID", plugin_id)
        (folder / "plugin.py").write_text(code.replace("SHARED", str("per_server" in fields)))
        (folder / "plugin.json").write_text(json.dumps(
            {"id": plugin_id, "name": plugin_id, "version": "1", "api_version": "2.1", **fields}
        ))
        self.registry.discover()
        self.assertTrue(await self.registry.load(plugin_id), self.registry.errors)
        return self.registry.loaded[plugin_id].instance

    async def member_joins(self, *guilds):
        for guild in guilds:
            self.bot.dispatch("member_join", mock.Mock(spec=discord.Member, guild=guild))
        await asyncio.sleep(0.01)

    async def post(self, handler, path="/", **body):
        request = mock.Mock(json=mock.AsyncMock(return_value=body))
        response = await handler(request)
        return response.status, json.loads(response.text)

    async def get(self, handler, path, **kwargs):
        response = await handler(make_mocked_request("GET", path, **kwargs))
        return response.status, json.loads(response.text)

    # ------------------------------------------------------- which servers

    async def test_a_bot_with_one_server_still_leaves_the_others(self):
        await servers.set_home(MAIN)
        await core.enforce_servers()
        self.assertEqual(self.left, [OTHER])

    async def test_the_first_server_becomes_the_main_one(self):
        self.bot._connection._remove_guild(self.other)
        await core.on_guild_join(self.main)
        self.assertEqual(servers.home_id(), MAIN)
        self.assertEqual(self.left, [])

    async def test_an_unreadable_main_server_changes_nothing(self):
        await database.set_settings("home_guild_id", "abc", "Main")
        with self.assertLogs("servers", "ERROR"):
            await core.enforce_servers()
        self.assertEqual(self.left, [])
        self.assertEqual(await database.get_settings("home_guild_id"), "abc")

    async def test_going_back_to_one_server_leaves_the_others_and_keeps_their_settings(self):
        await self.several()
        plugin = await self.install("aware", per_server=True)
        await plugin.settings.for_guild(OTHER).set("text", "kept")
        await core.enforce_servers()
        self.assertEqual(self.left, [])

        await self.post(core.handle_allow_several, enabled=False)
        self.assertEqual(self.left, [OTHER])
        self.assertEqual(await plugin.settings.for_guild(OTHER).get("text"), "kept")

    async def test_the_main_server_cannot_be_left(self):
        await self.several()
        for guild in ("", str(MAIN)):
            self.assertEqual((await self.post(core.handle_leave_server, guild=guild))[0], 400)
        self.assertEqual((await self.post(core.handle_leave_server, guild=str(OTHER)))[0], 200)
        self.assertEqual(self.left, [OTHER])

    async def test_only_the_main_servers_admins_may_log_in(self):
        await self.several()
        self.main.owner_id, self.other.owner_id = 11, 22
        for guild, owner in ((self.main, 11), (self.other, 22)):
            guild._add_member(mock.Mock(id=owner, guild_permissions=discord.Permissions.none()))
        gone = discord.NotFound(mock.Mock(status=404, reason=""), "")
        with mock.patch.object(discord.Guild, "fetch_member", mock.AsyncMock(side_effect=gone)):
            self.assertTrue((await self.post(core.handle_check_admin, user_id="11"))[1]["authorized"])
            self.assertFalse((await self.post(core.handle_check_admin, user_id="22"))[1]["authorized"])
            # Also when the bot is no longer in the main server.
            self.bot._connection._remove_guild(self.main)
            self.assertFalse((await self.post(core.handle_check_admin, user_id="22"))[1]["authorized"])

    # ----------------------------------------------------------- plugins

    async def test_a_plugin_that_knows_one_server_runs_only_in_the_main_one(self):
        await self.several()
        plugin = await self.install("old")
        self.assertEqual(self.bot.guilds, [self.main])
        self.assertEqual(self.bot.servers, [self.main, self.other])

        # Even if it was switched on there by an earlier version.
        await servers.switch("old", OTHER, True)
        await self.member_joins(self.main, self.other)
        self.assertCountEqual(plugin.heard, [("cog", MAIN), ("direct", MAIN)])

        status, _ = await self.post(
            core.handle_toggle_plugin, plugin="old", enabled=True, guild=str(OTHER))
        self.assertEqual(status, 400)
        with self.assertRaisesRegex(api.PluginSettingError, "per_server"):
            plugin.settings.for_guild(OTHER)

    async def test_a_plugin_is_off_in_a_new_server_until_it_is_switched_on(self):
        await self.several()
        plugin = await self.install("aware", per_server=True)
        await self.member_joins(self.other)
        self.assertEqual(plugin.heard, [])
        self.assertEqual(plugin.ctx.guilds, [self.main])

        await self.post(core.handle_toggle_plugin, plugin="aware", enabled=True, guild=str(OTHER))
        await self.member_joins(self.other)
        self.assertCountEqual(plugin.heard, [("cog", OTHER), ("direct", OTHER)])
        self.assertEqual(plugin.ctx.guilds, [self.main, self.other])

        # It is remembered, and turning it off there leaves the main server alone.
        await servers.load()
        self.assertTrue(plugin.ctx.active_in(self.other))
        await self.post(core.handle_toggle_plugin, plugin="aware", enabled=False, guild=str(OTHER))
        self.assertFalse(plugin.ctx.active_in(self.other))
        self.assertTrue(plugin.ctx.active_in(self.main))
        self.assertIn("aware", self.registry.loaded)

    async def test_commands_are_registered_where_the_plugin_is_on(self):
        await self.several()
        await self.install("old")
        await self.install("aware", per_server=True)
        await self.install("off", per_server=True)
        await servers.switch("aware", OTHER, True)

        registered = {}

        async def sync(*, guild):
            registered[guild.id] = {c.name for c in self.bot.tree.get_commands(guild=guild)}
            if guild.id == MAIN:
                raise discord.HTTPException(mock.Mock(status=500, reason=""), "")
            return []

        self.bot.tree.sync = sync
        with self.assertLogs(level="ERROR"):
            await core.sync_commands()
        self.assertEqual(registered, {
            MAIN: {"old-command", "aware-command", "off-command"}, OTHER: {"aware-command"},
        })

    def interaction(self, guild_id, name):
        response = mock.Mock(send_message=mock.AsyncMock())
        return mock.Mock(
            guild_id=guild_id, response=response, command=self.bot.tree.get_command(name),
            type=discord.InteractionType.application_command,
        )

    async def test_leftover_commands_and_buttons_answer_that_the_plugin_is_off(self):
        await self.several()
        plugin = await self.install("aware", per_server=True)
        for check in (self.bot.tree.interaction_check, plugin.view.interaction_check):
            there = self.interaction(OTHER, "aware-command")
            self.assertFalse(await check(there))
            there.response.send_message.assert_awaited_once()
            self.assertTrue(await check(self.interaction(MAIN, "aware-command")))
            self.assertTrue(await check(self.interaction(None, "aware-command")))

    # ---------------------------------------------------------- settings

    async def test_each_server_has_its_own_settings(self):
        await self.several()
        plugin = await self.install("aware", per_server=True)
        here, there = plugin.settings.for_guild(self.main), plugin.settings.for_guild(self.other)

        await plugin.settings.set("channel", 5)
        await plugin.settings.set("text", "main")
        await plugin.settings.set("api_key", "secret")
        self.assertEqual(await here.all(), await plugin.settings.all())
        # Nothing of the main server's leaks into the other, except what is shared.
        self.assertEqual(
            await there.all(), {"channel": 0, "text": "hi", "api_key": "secret", "state": ""})

        await there.set("channel", 7)
        await there.set("state", "busy")
        self.assertEqual(await there.get("channel"), 7)
        self.assertEqual(await plugin.settings.get("channel"), 5)
        self.assertEqual(await plugin.settings.get("state"), "")
        await here.set("text", "changed")
        self.assertEqual(await plugin.settings.for_guild(None).get("text"), "changed")
        with self.assertRaises(api.PluginSettingError):
            await there.get("missing")

    async def test_the_dashboard_reads_and_writes_the_selected_server(self):
        await self.several()
        await self.install("old")
        plugin = await self.install("aware", per_server=True)
        await plugin.settings.set("api_key", "secret")
        status, _ = await self.post(
            core.handle_plugin_settings, plugin="aware", values={"text": "there"}, guild=str(OTHER))
        self.assertEqual(status, 200)

        _, data = await self.get(core.handle_list_plugins, f"/?guild={OTHER}")
        old, aware = sorted(data["plugins"], key=lambda p: p["id"], reverse=True)
        self.assertEqual((old["active"], old["settings_schema"], old["values"]), (False, [], {}))
        self.assertEqual([f["key"] for f in aware["settings_schema"]], ["channel", "text"])
        self.assertEqual(aware["values"]["text"], "there")
        self.assertNotIn("api_key", aware["values"])

        _, data = await self.get(core.handle_list_plugins, f"/?guild={MAIN}")
        aware = next(p for p in data["plugins"] if p["id"] == "aware")
        self.assertEqual((aware["values"]["text"], aware["values"]["api_key"]), ("hi", "secret"))

    async def test_an_endpoint_is_told_the_selected_server(self):
        await self.several()
        await self.install("aware", per_server=True)

        async def call(**headers):
            return await self.get(
                core.handle_plugin_endpoint, "/", headers=headers,
                match_info={"plugin_id": "aware", "tail": "server"})

        self.assertEqual(await call(), (200, {"id": MAIN}))
        self.assertEqual((await call(**{"X-Doppler-Guild": str(OTHER)}))[0], 409)
        await servers.switch("aware", OTHER, True)
        self.assertEqual(await call(**{"X-Doppler-Guild": str(OTHER)}), (200, {"id": OTHER}))

    async def test_an_endpoint_is_told_who_is_signed_in(self):
        plugin = await self.install("aware", per_server=True)
        seen = []

        async def who(request):
            seen.append(plugin.ctx.request_user(request))
            return {}

        plugin.ctx.add_endpoint("GET", "/who", who)
        user = api.DashboardUser(100000000000000002, 'Zoë "🎉" %41\r\nX: y', "moderator")
        for headers in ({}, {"X-Doppler-User": user.to_header()}):
            status, _ = await self.get(core.handle_plugin_endpoint, "/", headers=headers,
                                       match_info={"plugin_id": "aware", "tail": "who"})
            self.assertEqual(status, 200)
        self.assertEqual(seen, [None, user])

    async def test_a_server_the_bot_is_not_in_is_refused(self):
        await self.several()
        for guild in ("300000000000000003", "x"):
            with self.assertRaises(core.web.HTTPNotFound):
                core.requested_guild(guild)

    async def test_finding_the_server_of_an_event(self):
        guild = self.other
        cases = {
            "guild": (guild,),
            "member": (mock.Mock(spec=discord.Member, guild=guild),),
            "raw payload": (mock.Mock(spec=["guild_id"], guild_id=OTHER),),
            "reaction": (discord.Reaction(
                message=mock.Mock(guild=guild, guild_id=None), data={"count": 1, "me": False}, emoji="x"), None),
            "deleted messages": ([mock.Mock(spec=["guild"], guild=guild)],),
            "channel after a user": (mock.Mock(spec=discord.User), mock.Mock(spec=["guild"], guild=guild)),
        }
        for name, args in cases.items():
            with self.subTest(name):
                self.assertEqual(servers.guild_id_of(*args), OTHER)
        self.assertIsNone(servers.guild_id_of())
        self.assertIsNone(servers.guild_id_of(mock.Mock(spec=discord.User), "text", 5, []))

    # -------------------------------------------------------- public pages

    PUBLIC = {"public_page": {"title": "Board", "entry": "public.html"}}

    async def public(self, plugin_id, path="page", guild=None):
        """What a visitor gets, through the internal API's real routes."""
        handler, info = (core.handle_public_page, {}) if path == "page" else (core.handle_public_endpoint, {"tail": path})
        try:
            return await self.get(handler, "/", headers={api.GUILD_HEADER: str(guild)} if guild else {},
                                  match_info={"plugin_id": plugin_id, **info})
        except web.HTTPNotFound as e:
            return 404, json.loads(e.text)

    async def test_a_public_page_is_off_until_it_is_turned_on(self):
        await servers.set_home(MAIN)
        await self.install("board", **self.PUBLIC)
        for path in ("page", "server"):
            self.assertEqual((await self.public("board", path))[0], 404)
        self.assertFalse((await self.registry.describe())[0]["public_page"]["on"])

        await self.post(core.handle_toggle_public_page, plugin="board", enabled=True)
        status, page = await self.public("board")
        self.assertEqual((status, page["html"], page["title"]), (200, "<p>Board</p>", "Board"))
        self.assertEqual(page["server"], {"id": str(MAIN), "name": "Main", "is_main": True})
        self.assertEqual(await self.public("board", "server"), (200, {"id": MAIN}))
        self.assertEqual((await self.registry.describe())[0]["public_page"],
                         {"title": "Board", "on": True, "path": "/public/main/board"})

        await self.post(core.handle_toggle_public_page, plugin="board", enabled=False)
        self.assertEqual((await self.public("board"))[0], 404)

    async def test_a_public_page_reaches_only_public_endpoints_and_hides_errors(self):
        await servers.set_home(MAIN)
        await self.install("board", **self.PUBLIC)
        await self.post(core.handle_toggle_public_page, plugin="board", enabled=True)
        self.assertEqual((await self.public("board", "private"))[0], 404)
        with self.assertLogs(level="ERROR"):
            status, answer = await self.public("board", "broken")
        self.assertEqual(status, 500)
        self.assertNotIn("SECRET", json.dumps(answer))

        await self.registry.unload("board")
        self.assertEqual((await self.public("board"))[0], 404)
        self.assertIsNone(core.plugin_endpoints.lookup_public("board", "/server"))

    async def test_each_server_has_its_own_public_page(self):
        await self.several()
        await self.install("board", per_server=True, **self.PUBLIC)
        on = {"plugin": "board", "enabled": True, "guild": str(OTHER)}
        self.assertEqual((await self.post(core.handle_toggle_public_page, **on))[0], 409)  # the plugin is off there
        await servers.switch("board", OTHER, True)
        self.assertEqual((await self.post(core.handle_toggle_public_page, **on))[0], 200)

        self.assertEqual((await self.public("board"))[0], 404)
        self.assertEqual(await self.public("board", "server", OTHER), (200, {"id": OTHER}))
        self.assertEqual((await self.public("board", guild=999999999999999999))[0], 404)

        await servers.switch("board", OTHER, False)
        self.assertEqual((await self.public("board", guild=OTHER))[0], 404)

    async def test_uninstalling_turns_public_pages_off(self):
        await self.several()
        await self.install("board", per_server=True, **self.PUBLIC)
        await servers.switch("board", OTHER, True)
        for guild in ("", str(OTHER)):
            await self.post(core.handle_toggle_public_page, plugin="board", enabled=True, guild=guild)
        await self.post(core.handle_unload_plugin, plugin="board")
        await self.registry.load("board")
        self.assertEqual([(await self.public("board", guild=g))[0] for g in (None, OTHER)], [404, 404])

    async def test_an_untrusted_plugin_has_no_public_page(self):
        await servers.set_home(MAIN)
        await self.install("board", **self.PUBLIC)
        await self.post(core.handle_toggle_public_page, plugin="board", enabled=True)
        with mock.patch.object(trust, "is_trusted", lambda plugin_id: False):
            self.assertEqual((await self.public("board"))[0], 404)
            self.assertIsNone((await self.registry.describe())[0]["public_page"])
            self.assertEqual((await self.post(core.handle_toggle_public_page, plugin="board", enabled=True))[0], 409)


leave_of = {}


if __name__ == "__main__":
    unittest.main()
