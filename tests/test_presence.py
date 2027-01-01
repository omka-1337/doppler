"""The switch for members' online status, which must never keep a bot offline.

    python -m unittest discover tests
"""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import discord
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dopplerbot import bot as core, database, instances, presence  # noqa: E402
from dopplerbot.plugins.api import PluginContext  # noqa: E402
from dopplerbot.plugins.manifest import parse_manifest  # noqa: E402

VERIFIED, UNVERIFIED, OTHER_INTENTS = 1 << 12, 1 << 13, (1 << 14) | (1 << 18)


class PresenceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.answer = httpx.Response(200, json={"flags": UNVERIFIED})
        self.intents = discord.Intents.default()
        self.bot = core.DopplerBot(command_prefix="!", intents=self.intents, tree_cls=core.DopplerTree)
        self.bot.plugins = mock.Mock(load_all=mock.AsyncMock(side_effect=self.at_setup))
        self.seen = []

        client = httpx.AsyncClient
        transport = httpx.MockTransport(self.discord)
        for target, name, value in (
            (instances, "SAVEDATA_ROOT", Path(folder.name)),
            (database, "_db_lock", asyncio.Lock()),
            (httpx, "AsyncClient", lambda: client(transport=transport)),
            (core, "bot", self.bot),
            (core, "intents", self.intents),
            (core, "exit_for_certain", mock.Mock()),
            (core, "start_internal_api", mock.AsyncMock()),
            (core, "resolve_token", mock.AsyncMock(return_value="token")),
            (self.bot, "start", mock.AsyncMock()),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    async def asyncTearDown(self):
        await database.close_db()

    def discord(self, request):
        if self.answer is None:
            raise httpx.ConnectError("down")
        return self.answer

    async def at_setup(self):
        manifest = parse_manifest({"id": "example", "name": "x", "version": "1", "api_version": "2.6"})
        self.seen.append(PluginContext(manifest, self.bot, ()).can_see_presence)

    async def starts_with_it(self) -> bool:
        """Start the bot, and say what it connects with."""
        self.intents.presences = False
        await core.main()
        # What discord.py puts in the message that identifies the bot.
        used = self.bot._connection.intents.presences
        self.assertEqual(self.seen[-1], used)
        return used

    async def switch(self, enabled):
        response = await core.handle_switch_presence(
            mock.Mock(json=mock.AsyncMock(return_value={"enabled": enabled})))
        return response.status, json.loads(response.body)

    async def test_off_by_default(self):
        self.assertFalse(await self.starts_with_it())

    async def test_only_with_both_switches(self):
        await presence.switch(True)
        for flags, expected in ((VERIFIED, True), (UNVERIFIED, True), (OTHER_INTENTS, False)):
            self.answer = httpx.Response(200, json={"flags": flags})
            self.assertEqual(await self.starts_with_it(), expected, flags)

    async def test_no_answer_from_discord_does_not_switch_it_off(self):
        await presence.switch(True)
        self.answer = None
        self.assertTrue(await self.starts_with_it())

    async def test_switching_on_and_off(self):
        status, answer = await self.switch(True)
        self.assertEqual((status, answer["restart_needed"]), (200, True))
        self.assertTrue(await self.starts_with_it())

        self.assertFalse((await self.switch(True))[1]["restart_needed"])
        self.assertTrue((await self.switch(False))[1]["restart_needed"])
        self.assertFalse(await self.starts_with_it())

    async def test_refused_while_discord_does_not_allow_it(self):
        self.answer = httpx.Response(200, json={"flags": OTHER_INTENTS})
        self.assertEqual((await self.switch(True))[0], 409)
        self.answer = None
        self.assertEqual((await self.switch(True))[0], 502)
        self.assertFalse(await presence.is_switched_on())


if __name__ == "__main__":
    unittest.main()
