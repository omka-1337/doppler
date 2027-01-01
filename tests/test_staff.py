"""Staff accounts: signing up, what each role may do, and that owners stay in.

    python -m unittest discover tests
"""

import inspect
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Importing the dashboard writes a missing one to .env.
os.environ.setdefault("SESSION_SECRET_KEY", "test")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from dopplerbot import backup, instances, staff  # noqa: E402
from web import app as web  # noqa: E402

BOSS, HELPER = "100000000000000001", "100000000000000002"
ADDED = "123456789012345678"

PLUGIN = {
    "id": "tickets",
    "settings_schema": [{"key": "channel", "type": "channel"}, {"key": "api_key", "type": "secret"}],
    "values": {"channel": "5", "api_key": "SECRET"},
}


class FakeDiscord:
    """Stands in for httpx.AsyncClient: Discord's login, and the bot's plugin endpoints."""

    user = None
    calls = []

    def __init__(self, **_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def _answer(self, data):
        return mock.Mock(status_code=200, json=lambda: data, content=b"{}", text="<p>",
                         headers={"content-type": "application/json"})

    async def post(self, url, **_):
        return self._answer({"access_token": "x"})

    async def get(self, url, **_):
        return self._answer({"id": self.user, "username": f"name{self.user[-1]}", "global_name": None, "avatar": None})

    async def request(self, method, url, headers=None, **_):
        self.calls.append(url)
        FakeDiscord.headers = headers
        return self._answer({})


class DashboardTest(unittest.TestCase):
    """The dashboard with a main bot, an owner and someone else, and no network."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.admins = {BOSS}
        self.bot_is_up = True
        self.sent = []

        async def ask(user_id):
            return user_id in self.admins if self.bot_is_up else None

        async def call_bot(bot, method, path, payload=None, timeout=0):
            self.sent.append(path)
            return {
                "/internal/plugins": {"plugins": [{**PLUGIN, "values": dict(PLUGIN["values"])}]},
                "/internal/plugin-pages": {"pages": [{"plugin": "tickets"}, {"plugin": "music"}]},
                "/internal/servers": {"several": False, "servers": []},
            }.get(path, {"status": "ok"})

        FakeDiscord.calls = []
        web._admin_cache.clear()
        for patch in (
            mock.patch.object(instances, "SAVEDATA_ROOT", Path(temp.name)),
            mock.patch.object(instances, "REGISTRY_FILE", Path(temp.name) / "bots.json"),
            mock.patch.object(web, "is_login_configured", mock.AsyncMock(return_value=True)),
            mock.patch.object(web, "is_setup_complete", return_value=True),
            mock.patch.object(web, "get_discord_client_id", mock.AsyncMock(return_value="1")),
            mock.patch.object(web, "get_settings_by_category", mock.AsyncMock(return_value={"home_guild_id": "77"})),
            mock.patch.object(web, "bot_token", mock.AsyncMock(return_value="THE-TOKEN")),
            mock.patch.object(web, "get_bot_info", mock.AsyncMock(
                return_value={"global_name": "Bot", "username": "bot", "avatar_url": None})),
            mock.patch.object(web, "get_user_avatar", mock.AsyncMock(return_value=None)),
            mock.patch.object(web, "_bot_stats", mock.AsyncMock(return_value=None)),
            mock.patch.object(web, "ask_if_admin", ask),
            mock.patch.object(web, "_call_bot", call_bot),
            mock.patch.object(web.httpx, "AsyncClient", FakeDiscord),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def browser(self):
        return TestClient(web.app, follow_redirects=False)

    def login(self, user_id, client=None):
        client = client or self.browser()
        state = re.search(r"state=([\w-]+)", client.get("/auth/login").text)[1]
        FakeDiscord.user = user_id
        self.landed = client.get(f"/auth/callback?code=x&state={state}").headers["location"]
        return client

    def staff_member(self, role, plugins=(), bots=("main",)):
        client = self.login(HELPER)
        client.post("/auth/request")
        staff.allow(HELPER, role, list(bots), list(plugins))
        return client


class StaffTest(DashboardTest):
    # ------------------------------------------------------------ signing up

    def test_a_stranger_has_nothing_until_approved(self):
        boss, helper = self.login(BOSS), self.login(HELPER)
        self.assertEqual(self.landed, "/auth/access")
        self.assertEqual(staff.load()[1], [])  # signing in alone asks for nothing
        self.assertIn("Ask for access", helper.get("/auth/access").text)
        self.assertEqual(helper.post("/auth/request").headers["location"], "/auth/access")
        self.assertIn("Waiting for the owner", helper.get("/auth/access").text)

        for path in ("/", "/bots/main", "/staff"):
            self.assertEqual(helper.get(path).headers["location"], "/auth/login", path)
        self.assertEqual(helper.get("/auth/login").headers["location"], "/auth/access")
        for path in ("/api/bots", "/api/plugins", "/bots/main/api/stats", "/api/staff"):
            self.assertEqual(helper.get(path).status_code, 401, path)

        self.assertEqual(boss.get("/api/bots").json()["waiting"], 1)
        self.assertEqual(boss.get("/api/staff").json()["members"][0]["id"], HELPER)
        res = boss.post(f"/api/staff/{HELPER}", json={"role": "moderator", "bots": ["main"], "plugins": ["tickets"]})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(helper.get("/auth/access").headers["location"], "/")
        self.assertEqual(helper.get("/").status_code, 200)

        boss.delete(f"/api/staff/{HELPER}")
        self.assertEqual(helper.get("/api/bots").status_code, 401)

    def test_declined_or_closed(self):
        helper = self.login(HELPER)
        staff.set_open(False)
        self.assertIn("closed", helper.get("/auth/access").text)
        self.assertIn("error_message", helper.post("/auth/request").headers["location"])
        self.assertEqual(staff.load()[1], [])

        staff.set_open(True)
        helper.post("/auth/request")
        staff.decline(HELPER)
        helper.post("/auth/request")
        self.assertEqual(staff.find(HELPER).status, staff.DECLINED)
        self.assertIsNone(staff.access_for(HELPER))

    def test_nobody_can_be_given_the_owner_role(self):
        self.login(HELPER).post("/auth/request")
        res = self.login(BOSS).post(f"/api/staff/{HELPER}", json={"role": "owner", "bots": ["main"]})
        self.assertEqual(res.status_code, 400)

    def test_a_login_link_only_works_in_the_browser_it_was_made_for(self):
        state = re.search(r"state=([\w-]+)", self.browser().get("/auth/login").text)[1]
        FakeDiscord.user = BOSS
        other = self.browser()
        other.get("/auth/login")
        self.assertIn("error_message", other.get(f"/auth/callback?code=x&state={state}").headers["location"])
        self.assertEqual(other.get("/api/bots").status_code, 401)

    # ---------------------------------------------------------------- owners

    def test_owners_need_no_approval_and_stay_in_while_the_bot_is_down(self):
        boss = self.login(BOSS)
        self.assertEqual(self.landed, "/")
        self.assertIn("THE-TOKEN", boss.get("/bots/main").text)

        # As after an update: the session is there, but nothing is remembered.
        web._admin_cache.clear()
        self.bot_is_up = False
        self.assertEqual(boss.get("/staff").status_code, 200)

        # Signing in now cannot be decided, so it must not end on the sign-up page.
        self.login(BOSS)
        self.assertTrue(self.landed.startswith("/auth/login?error_message"))

    def test_an_owner_does_not_need_the_staff_file(self):
        boss = self.login(BOSS)
        (instances.SAVEDATA_ROOT / "staff.json").write_text("damaged")
        self.assertEqual(boss.get("/bots/main").status_code, 200)
        self.assertEqual(boss.get("/api/plugins").status_code, 200)

    def test_someone_who_stops_being_an_administrator_is_out(self):
        boss = self.login(BOSS)
        self.admins.clear()
        self.assertEqual(boss.get("/api/bots").status_code, 200)  # asked once a minute
        web._admin_cache.clear()
        self.assertEqual(boss.get("/api/bots").status_code, 401)
        # Nor does the bot going down bring it back.
        web._admin_cache.clear()
        self.bot_is_up = False
        self.assertEqual(boss.get("/api/bots").status_code, 401)

    def test_staff_can_sign_in_while_the_bot_is_down(self):
        self.staff_member("manager")
        self.bot_is_up = False
        self.login(HELPER)
        self.assertEqual(self.landed, "/")

    # ----------------------------------------------------------------- roles

    def test_what_is_open_to_staff(self):
        """Fails when a route is opened, so that it is never by accident."""
        opened = {}
        for name, value in vars(web).items():
            if inspect.isfunction(value) and hasattr(value, "allows"):
                opened.setdefault(value.allows, set()).add(name)
        self.assertEqual(opened, {
            None: {"auth_login", "auth_callback", "auth_logout", "access_page", "request_access",
                   "public_page", "public_page_data"},
            "moderator": {"get_home", "get_dashboard", "plugin_api_docs", "list_bots", "bot_info", "guild_options",
                          "get_stats", "list_servers", "list_plugin_pages", "get_plugin_page", "call_plugin_endpoint"},
            "manager": {"list_plugins", "toggle_plugin", "save_plugin_settings", "setting_image"},
        })

    def test_owner_only_requests_are_refused(self):
        manager = self.staff_member("manager")
        for method, path in (
            ("GET", "/api/settings/Main"), ("GET", "/api/settings/system"), ("POST", "/api/settings/system"),
            ("POST", "/api/save-settings"), ("GET", "/api/diagnostics"), ("GET", "/api/providers"),
            ("POST", "/api/plugins/install"), ("POST", "/api/plugins/sources/trust"), ("POST", "/api/plugins/reload"),
            ("POST", "/api/backup"), ("GET", "/api/backup/status"), ("GET", "/api/profile"),
            ("POST", "/api/servers/several"), ("POST", "/api/bots"), ("DELETE", f"/api/bots/{ADDED}"),
            ("GET", "/api/staff"), ("POST", f"/api/staff/{HELPER}"), ("POST", "/api/staff/open"),
        ):
            for prefix in ("", "/bots/main"):
                if prefix and path.startswith(("/api/bots", "/api/staff")):
                    continue
                res = manager.request(method, prefix + path, json={})
                self.assertEqual(res.status_code, 403, (method, prefix + path))
        self.assertEqual(manager.get("/staff").headers["location"], "/")
        for prefix in ("", "/bots/main"):
            with self.assertRaises(WebSocketDisconnect), manager.websocket_connect(f"{prefix}/ws/logs"):
                pass
        with self.assertRaises(WebSocketDisconnect), self.browser().websocket_connect("/ws/logs"):
            pass

    def test_an_owner_gets_the_log(self):
        with mock.patch.object(web.bot_logs, "current_log", return_value=None):
            with self.login(BOSS).websocket_connect("/bots/main/ws/logs"):
                pass

    def test_a_manager_never_gets_secrets(self):
        manager = self.staff_member("manager")
        page = manager.get("/bots/main").text
        self.assertNotIn("THE-TOKEN", page)
        self.assertNotIn("form-settings", page)

        plugin = manager.get("/api/plugins").json()["plugins"][0]
        self.assertEqual(plugin["values"], {"channel": "5"})
        self.assertTrue(plugin["secrets_withheld"])
        self.assertEqual(self.login(BOSS).get("/api/plugins").json()["plugins"][0]["values"], PLUGIN["values"])

        save = lambda values: manager.post("/api/plugins/settings", json={"plugin": "tickets", "values": values})
        self.assertEqual(save({"channel": "6"}).status_code, 200)
        self.assertEqual(self.sent[-1], "/internal/plugins/settings")
        self.assertEqual(save({"channel": "6", "api_key": "x"}).status_code, 403)
        self.assertNotEqual(self.sent[-1], "/internal/plugins/settings")

    def test_a_moderator_only_opens_the_chosen_pages(self):
        moderator = self.staff_member("moderator", plugins=["tickets"])
        self.assertEqual(moderator.get("/api/plugin-pages").json()["pages"], [{"plugin": "tickets"}])
        self.assertEqual(moderator.get("/api/plugin-page/tickets").status_code, 200)
        self.assertEqual(moderator.get("/api/plugin-page/music").status_code, 403)
        self.assertEqual(moderator.post("/api/plugin/tickets/close/5").status_code, 200)
        self.assertEqual(moderator.post("/api/plugin/music/play").status_code, 403)
        self.assertEqual(moderator.get("/api/plugins").status_code, 403)
        self.assertEqual(moderator.post("/api/plugins/toggle", json={}).status_code, 403)

        # Nor any other way around: these would be resolved on the way to the bot.
        sent = len(FakeDiscord.calls)
        for path in ("tickets/%2e%2e/music/play", "tickets/%2e%2e/%2e%2e/plugins/install", "%2e%2e/plugins"):
            self.assertIn(moderator.post(f"/api/plugin/{path}").status_code, (403, 404), path)
        self.assertEqual(len(FakeDiscord.calls), sent)
        moderator.post("/api/plugin/tickets/a%3Fb")
        self.assertEqual(FakeDiscord.calls[-1].partition("/internal")[2], "/plugin/tickets/a%3Fb")

    def test_a_plugin_is_told_who_is_signed_in(self):
        def told(client, **headers):
            client.post("/api/plugin/tickets/close", headers=headers)
            value = FakeDiscord.headers.get(staff.USER_HEADER)
            return value and staff.DashboardUser.from_header(value)

        moderator = self.staff_member("moderator", plugins=["tickets"])
        helper = staff.DashboardUser(int(HELPER), "name2", "moderator")
        self.assertEqual(told(moderator), helper)
        # Not by the browser, which could name anyone.
        forged = staff.DashboardUser(int(BOSS), "name1", "owner").to_header()
        self.assertEqual(told(moderator, **{staff.USER_HEADER.lower(): forged}), helper)
        self.assertEqual([k.lower() for k in FakeDiscord.headers].count(staff.USER_HEADER.lower()), 1)
        self.assertEqual(told(self.login(BOSS)).role, "owner")

        web.is_login_configured.return_value = False
        self.assertIsNone(told(self.browser(), **{staff.USER_HEADER: forged}))

    def test_staff_only_see_their_bots(self):
        instances.add(ADDED, "Other")
        manager = self.staff_member("manager", bots=[ADDED])
        self.assertEqual([b["id"] for b in manager.get("/api/bots").json()["bots"]], [ADDED])
        self.assertEqual(manager.get(f"/bots/{ADDED}/api/plugins").status_code, 200)
        for path in ("/api/plugins", "/bots/main/api/plugins", "/bots/main"):
            self.assertEqual(manager.get(path).status_code, 404, path)

    def test_the_list_is_not_in_a_backup(self):
        self.assertFalse(backup._is_data(staff.FILENAME))


if __name__ == "__main__":
    unittest.main()
