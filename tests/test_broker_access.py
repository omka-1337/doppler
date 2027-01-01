"""That a plugin cannot use the broker, or the dashboard, to trust its own source.

    python -m unittest discover tests
"""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_staff import BOSS, DashboardTest  # noqa: E402

with mock.patch("docker.from_env"):  # the broker connects to Docker on import
    from broker import main as broker  # noqa: E402
from broker import access, sources  # noqa: E402
from web import app as web  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class BrokerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.token_file = Path(folder.name) / "token"
        for patch in (
            mock.patch.object(sources, "CONFIG_DIR", Path(folder.name)),
            mock.patch.object(sources, "SOURCES_FILE", Path(folder.name) / "sources.json"),
            mock.patch.object(access, "TOKEN_FILE", self.token_file),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        sources.save_sources([{"name": "mine", "repo": "me/plugins", "branch": "main", "trusted": False}])
        self.app = broker.make_app(access.create_token())
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def trust(self, **headers):
        return await self.client.post("/sources/trust", json={"name": "mine", "trusted": True}, headers=headers)

    async def test_only_the_token_can_trust_a_source(self):
        for headers in ({}, {access.HEADER: "guess"}, {access.HEADER: ""}, {access.HEADER: "é"}):
            self.assertEqual((await self.trust(**headers)).status, 403)
        self.assertFalse(sources.load_sources()[0]["trusted"])
        response = await self.trust(**{access.HEADER: self.token_file.read_text(encoding="utf-8")})
        self.assertEqual(response.status, 200)
        self.assertTrue(sources.load_sources()[0]["trusted"])

    async def test_everything_is_closed_unless_listed(self):
        routes = {(r.method, r.resource.canonical) for r in self.app.router.routes() if r.method != "HEAD"}
        self.assertLessEqual(access.OPEN_TO_THE_BOT, routes)
        for method, path in routes - access.OPEN_TO_THE_BOT:
            with self.subTest(path):
                self.assertEqual((await self.client.request(method, path, json={})).status, 403)
        # What plugins use gets past the check, and is answered by the broker itself.
        self.assertEqual((await self.client.post("/ai/complete", json={})).status, 400)
        self.assertEqual((await self.client.post("/services/start", json={})).status, 400)

    def test_the_bot_has_no_access_to_the_token(self):
        compose = (ROOT / "docker-compose.yaml").read_text(encoding="utf-8")
        services = dict(re.findall(r"^  (\w+):\n((?:(?:    .*| *#.*)?\n)+)", compose, re.MULTILINE))
        self.assertIn("- broker-access:/access:ro\n", services["web"])
        self.assertIn("- broker-access:/access\n", services["broker"])
        self.assertNotIn("broker-access", services["bot"])


class DashboardSideTest(DashboardTest):
    def setUp(self):
        super().setUp()
        self.asked = []

        async def call_broker(method, path, payload=None, timeout=60.0):
            self.asked.append((method, path))
            return {"status": "ok"}

        patch = mock.patch.object(web, "_call_broker", call_broker)
        patch.start()
        self.addCleanup(patch.stop)

    def test_owners_can_still_do_all_of_it(self):
        boss = self.login(BOSS)
        plugin = {"source": "mine", "plugin": "tickets"}
        for path, payload in (
            ("sources/add", {"name": "new", "repo": "a/b"}), ("sources/trust", {"name": "new", "trusted": True}),
            ("sources/remove", {"name": "new", "trusted": False}), ("install", plugin), ("uninstall", plugin),
        ):
            with self.subTest(path):
                self.assertEqual(boss.post(f"/api/plugins/{path}", json=payload).status_code, 200)
        self.assertEqual(boss.get("/api/plugins/sources").status_code, 200)
        self.assertEqual(boss.get("/api/plugins/catalog?cached=1").status_code, 200)
        self.assertEqual(self.asked, [
            ("POST", "/sources/add"), ("POST", "/sources/trust"), ("POST", "/sources/remove"),
            ("POST", "/plugins/install"), ("POST", "/plugins/uninstall"),
            ("GET", "/sources"), ("GET", "/catalog?cached=1"),
        ])


class LoginTest(unittest.IsolatedAsyncioTestCase):
    async def test_clearing_the_main_server_does_not_open_the_dashboard(self):
        environment = {"DISCORD_BOT_TOKEN": "t", "DISCORD_CLIENT_SECRET": "s", web.LOGIN_REQUIRED: ""}
        with mock.patch.dict(os.environ, environment), \
                mock.patch.object(web, "update_env_file") as saved, \
                mock.patch.object(web, "get_settings", mock.AsyncMock(return_value="")) as setting:
            self.assertFalse(await web.is_login_configured())  # a fresh install stays open
            saved.assert_not_called()
            setting.return_value = "77"
            self.assertTrue(await web.is_login_configured())
            saved.assert_called_once_with(web.LOGIN_REQUIRED, "1")
            setting.return_value = ""
            self.assertTrue(await web.is_login_configured())


if __name__ == "__main__":
    unittest.main()
