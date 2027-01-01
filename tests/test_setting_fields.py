"""The settings fields of plugin API 2.6, and how large an upload may be.

    python -m unittest discover tests
"""

import base64
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import discord  # noqa: E402
from aiohttp import web as aio  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from dopplerbot import bot as core  # noqa: E402
from dopplerbot import database, instances, servers  # noqa: E402
from dopplerbot.plugins import api, images, loader, trust  # noqa: E402
from dopplerbot.plugins.api import PluginSetting, PluginSettingError, SettingType  # noqa: E402
from test_staff import BOSS, DashboardTest, FakeDiscord  # noqa: E402

MAIN, OTHER = 11, 22
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
GIF = b"GIF89a" + b"y" * 20

PLUGIN = """
    from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

    class Example(Plugin):
        SETTINGS = (
            PluginSetting("roles", SettingType.ROLES, default=(1, 2), section="People"),
            PluginSetting("colour", SettingType.COLOR, default="#5865F2"),
            PluginSetting("banner", SettingType.IMAGE),
        )

        async def setup(self):
            self.ctx.add_endpoint("POST", "/upload", self.upload)

        async def upload(self, request):
            return {"size": len(await request.read())}
"""


def data_url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


class FieldTest(unittest.TestCase):
    def test_lists_of_ids(self):
        field = PluginSetting("roles", SettingType.ROLES)
        big = 1234567890123456789
        self.assertEqual(field.coerce(field.to_stored([str(big), big, 5, 0, mock.Mock(id=7)])), [big, 5, 7])
        self.assertEqual((field.stored_default, field.coerce("")), ("[]", []))
        # What a single-role setting stored before the plugin was updated.
        self.assertEqual([field.coerce(raw) for raw in ("5", "0", "junk")], [[5], [], []])
        for wrong in ("junk", ["x"], {"a": 1}):
            with self.assertRaises(PluginSettingError):
                field.to_stored(wrong)

    def test_colors(self):
        field = PluginSetting("c", SettingType.COLOR, default="#5865F2")
        self.assertEqual(field.to_stored("ABCDEF"), "#abcdef")
        self.assertEqual(field.to_stored(discord.Colour(0x00FF00)), "#00ff00")
        self.assertEqual(field.coerce(field.to_stored("")), "#5865f2")
        self.assertEqual(PluginSetting("c", SettingType.COLOR).coerce(""), "")
        with self.assertRaises(PluginSettingError):
            field.to_stored("blue")
        with self.assertRaises(PluginSettingError):
            PluginSetting("c", SettingType.COLOR, default="blue")

    def test_older_types_store_what_they_always_did(self):
        for value, stored in ((True, "true"), (None, ""), (5, "5"), ("x", "x")):
            self.assertEqual(PluginSetting("a").to_stored(value), stored)


class RunningPluginTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.savedata = root / "savedata"
        plugin = root / "plugins" / "example"
        plugin.mkdir(parents=True)
        (plugin / "plugin.py").write_text(textwrap.dedent(PLUGIN))
        (plugin / "plugin.json").write_text(json.dumps(
            {"id": "example", "name": "Example", "version": "1", "api_version": "2.6", "per_server": True}))

        self.bot = core.DopplerBot(command_prefix="!", intents=discord.Intents.default(), tree_cls=core.DopplerTree)
        for target, name, value in (
            (instances, "SAVEDATA_ROOT", self.savedata),
            (api, "SAVEDATA_DIR", self.savedata),
            (images, "SAVEDATA_DIR", self.savedata),
            (loader, "PLUGIN_ROOTS", (root / "plugins",)),
            (trust, "is_trusted", lambda plugin_id: True),
            (core, "bot", self.bot),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

        for guild_id in (MAIN, OTHER):
            state = self.bot._connection
            state._add_guild(discord.Guild(data={"id": str(guild_id), "name": str(guild_id)}, state=state))
        self.registry = self.bot.plugins = loader.PluginRegistry(self.bot)
        await servers.load()
        await servers.set_home(MAIN)
        await servers.allow_several(True)
        self.registry.discover()
        self.assertTrue(await self.registry.load("example"), self.registry.errors)
        self.settings = self.registry.loaded["example"].context.settings

        # The app as the bot starts it, but on a port of the test's own.
        started = []
        with mock.patch.object(aio, "AppRunner", lambda app, **_: started.append(app) or mock.AsyncMock()), \
                mock.patch.object(aio, "TCPSite", lambda *_: mock.AsyncMock()):
            await core.start_internal_api()
        self.client = TestClient(TestServer(started[0]))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        await self.registry.unload_all()
        await database.close_db()

    async def save(self, guild="", **values):
        res = await self.client.post(
            "/internal/plugins/settings", json={"plugin": "example", "values": values, "guild": guild})
        return res.status, (await res.json()).get("message")

    def files(self):
        return sorted(p.name for p in (self.savedata / images.FOLDER).rglob("*") if p.is_file())

    async def test_the_form_gets_ids_as_text(self):
        plugin = (await (await self.client.get("/internal/plugins")).json())["plugins"][0]
        self.assertEqual(plugin["values"], {"roles": ["1", "2"], "colour": "#5865f2", "banner": ""})
        self.assertEqual([f["section"] for f in plugin["settings_schema"]], ["People", "", ""])

    async def test_a_wrong_value_saves_nothing(self):
        status, message = await self.save(roles=["9"], colour="blue")
        self.assertEqual(status, 400)
        self.assertIn("not a colour", message)
        self.assertEqual(await self.settings.get("roles"), [1, 2])

    async def test_images(self):
        self.assertIsNone(await self.settings.get("banner"))
        self.assertEqual((await self.save(banner=data_url(PNG)))[0], 200)
        path = await self.settings.get("banner")
        self.assertEqual((path.read_bytes(), path.suffix), (PNG, ".png"))
        self.assertEqual((await self.settings.all())["banner"], path)

        # Each server has its own, and replacing one deletes only that one.
        there = self.settings.for_guild(OTHER)
        self.assertIsNone(await there.get("banner"))
        await there.set("banner", GIF)
        await self.settings.set("banner", GIF)
        self.assertEqual(len(self.files()), 2)
        res = await self.client.get(f"/internal/plugins/image?plugin=example&key=banner&guild={OTHER}")
        self.assertEqual((res.status, res.content_type, await res.read()), (200, "image/gif", GIF))
        self.assertEqual((await self.client.get("/internal/plugins/image?plugin=example&key=colour")).status, 404)

        await self.settings.set("banner", await self.settings.get("banner"))
        self.assertIsNotNone(await self.settings.get("banner"))
        await self.save(banner="")
        self.assertIsNone(await self.settings.get("banner"))
        self.assertEqual(len(self.files()), 1)

    async def test_what_is_not_an_image_is_refused(self):
        for wrong in ("/etc/passwd", data_url(b"<svg/>"), "data:image/png;base64,???",
                      data_url(PNG + bytes(images.MAX_IMAGE_BYTES))):
            self.assertEqual((await self.save(banner=wrong))[0], 400)
        self.assertEqual(self.files(), [])
        await database.set_settings("banner", "/etc/passwd", "example")
        self.assertIsNone(await self.settings.get("banner"))

    async def test_a_ten_megabyte_image_fits(self):
        largest = PNG + bytes(images.MAX_IMAGE_BYTES - len(PNG))
        self.assertEqual((await self.save(banner=data_url(largest)))[0], 200)
        res = await self.client.post("/internal/plugin/example/upload", data=bytes(images.MAX_BODY_BYTES))
        self.assertEqual(await res.json(), {"size": images.MAX_BODY_BYTES})


class DashboardUploadTest(DashboardTest):
    def test_the_dashboard_stops_what_is_too_large(self):
        boss = self.login(BOSS)
        self.assertEqual(boss.post("/api/plugin/tickets/x", content=bytes(images.MAX_BODY_BYTES)).status_code, 200)
        FakeDiscord.calls.clear()
        res = boss.post("/api/plugin/tickets/x", content=bytes(images.MAX_BODY_BYTES + 1))
        self.assertEqual((res.status_code, FakeDiscord.calls), (413, []))
        self.assertIn("10 MB", res.json()["detail"])


del DashboardTest  # or its module's tests would run here as well

if __name__ == "__main__":
    unittest.main()
