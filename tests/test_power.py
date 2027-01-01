"""Starting, stopping and restarting a bot, which must always bring it back.

    python -m unittest discover tests
"""

import json
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from dopplerbot import instances  # noqa: E402
from test_staff import ADDED, BOSS, HELPER, DashboardTest, web  # noqa: E402

ask_if_admin = web.ask_if_admin
AsyncClient = httpx.AsyncClient


class RegistryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "bots.json"
        patch = mock.patch.object(instances, "REGISTRY_FILE", self.file)
        patch.start()
        self.addCleanup(patch.stop)

    def main(self):
        bot = instances.find("main")
        return bot.enabled, bot.revision

    def test_a_file_from_before_runs_the_main_bot(self):
        self.assertEqual(self.main(), (True, 0))
        self.file.write_text(json.dumps({"bots": [{"id": ADDED, "port": 8101}]}))
        self.assertEqual(self.main(), (True, 0))
        self.assertEqual([b.id for b in instances.load_all()], ["main", ADDED])

    def test_the_main_bot_is_remembered_next_to_the_others(self):
        instances.add(ADDED, "Other")
        instances.update("main", enabled=False, restart=True)
        instances.update(ADDED, name="New name")
        self.assertEqual(self.main(), (False, 1))
        instances.remove(ADDED)
        self.assertEqual(self.main(), (False, 1))
        self.assertEqual([b.id for b in instances.load_all()], ["main"])
        with self.assertRaises(ValueError):
            instances.remove("main")
        # The constant others start from stays as it is.
        self.assertTrue(instances.MAIN_BOT.enabled)


class PowerTest(DashboardTest):
    def test_the_main_bot(self):
        boss = self.login(BOSS)
        status = lambda: boss.get("/api/bots").json()["bots"][0]["status"]  # noqa: E731
        self.assertEqual(boss.post("/api/bots/main/enabled", json={"enabled": False}).status_code, 200)
        self.assertEqual(status(), "stopped")
        self.assertTrue(boss.get("/bots/main/api/stats").json()["stopped"])
        boss.post("/api/bots/main/enabled", json={"enabled": True})
        self.assertEqual(status(), "offline")
        boss.post("/api/bots/main/restart")
        self.assertEqual(instances.find("main").revision, 1)
        self.assertEqual(boss.delete("/api/bots/main").status_code, 400)

    def test_only_owners(self):
        manager = self.staff_member("manager")
        self.assertEqual(manager.post("/api/bots/main/restart").status_code, 403)
        self.assertEqual(manager.post("/api/bots/main/enabled", json={"enabled": False}).status_code, 403)

    def test_a_damaged_file_does_not_lock_the_main_bot_away(self):
        boss = self.login(BOSS)
        instances.REGISTRY_FILE.write_text("damaged")
        self.assertEqual(boss.get("/bots/main/api/stats").status_code, 200)

    def test_online_status_restarts_through_the_supervisor(self):
        boss = self.login(BOSS)
        for needed, revision in ((False, 0), (True, 1)):
            with mock.patch.object(web, "_call_bot", mock.AsyncMock(return_value={"restart_needed": needed})):
                boss.post("/bots/main/api/presence", json={"enabled": True})
            self.assertEqual(instances.find("main").revision, revision)


class LoginWithoutTheBotTest(unittest.IsolatedAsyncioTestCase):
    """Who is an owner, asked of Discord while the bot is stopped."""

    async def ask(self, user_id=HELPER, owner=BOSS, roles=(), everyone="0", member=200, guild=200, home="77"):
        def answer(request):
            if request.url.host != "discord.com":
                raise httpx.ConnectError("stopped")
            if "/members/" in request.url.path:
                return httpx.Response(member, json={"roles": list(roles)})
            return httpx.Response(guild, json={"owner_id": owner, "roles": [
                {"id": "77", "permissions": everyone},
                {"id": "5", "permissions": str(1 << 3 | 1)},
                {"id": "6", "permissions": str(1 << 5)},
            ]})

        with mock.patch.object(web, "get_settings", mock.AsyncMock(return_value=home)), \
                mock.patch.object(web, "bot_token", mock.AsyncMock(return_value="t")), \
                mock.patch.object(web.httpx, "AsyncClient",
                                  lambda **k: AsyncClient(transport=httpx.MockTransport(answer), **k)):
            return await ask_if_admin(user_id)

    async def test_answers(self):
        for expected, case in (
            (True, {"user_id": BOSS}),
            (True, {"roles": ["5"]}),
            (True, {"everyone": "8"}),
            (False, {}),
            (False, {"roles": ["6"]}),
            (False, {"member": 404}),
            (None, {"member": 500}),
            (None, {"guild": 404, "user_id": BOSS}),
            (None, {"home": "", "user_id": BOSS}),
            (None, {"user_id": "1/../2"}),
        ):
            with self.subTest(case):
                self.assertIs(await self.ask(**case), expected)


class StuckPluginTest(unittest.TestCase):
    def test_a_bot_that_stopped_ends_although_a_plugin_is_busy(self):
        code = """
            import asyncio, threading
            from unittest import mock
            from dopplerbot import bot as core

            async def connect(token):
                asyncio.get_running_loop().run_in_executor(None, threading.Event().wait)
                raise RuntimeError("lost the connection")

            core.EXIT_SECONDS = 0.5
            core.bot.plugins = mock.Mock(load_all=mock.AsyncMock())
            core.bot.start = connect
            for name in ("init_db", "close_db", "start_internal_api"):
                setattr(core, name, mock.AsyncMock())
            core.servers.load = mock.AsyncMock()
            core.resolve_token = mock.AsyncMock(return_value="t")
            core.presence.should_ask_for = mock.AsyncMock(return_value=False)
            asyncio.run(core.main())
        """
        ended = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT,
                               capture_output=True, text=True, timeout=20)
        self.assertEqual(ended.returncode, 1)
        self.assertIn("kept the bot from closing", ended.stderr)


# Imported for its set-up; its own tests run in test_staff.py.
del DashboardTest

if __name__ == "__main__":
    unittest.main()
