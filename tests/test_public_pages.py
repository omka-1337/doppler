"""Public plugin pages in the dashboard: who may reach them, and how often.

    python -m unittest discover tests
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_staff import BOSS, DashboardTest  # noqa: E402

from dopplerbot import history  # noqa: E402
from web import app as web  # noqa: E402
from web import public_pages  # noqa: E402

GUILD = "200000000000000002"
PAGE = {"html": "<h1>Board</h1>", "title": "Top </title> members", "ui": True,
        "server": {"id": "1", "name": "</script>", "is_main": True}}


class PublicPagesTest(DashboardTest):
    def setUp(self):
        super().setUp()
        self.asked = []
        self.status = 200

        async def get(client, url, params=None, headers=None, **_):
            self.asked.append((url.split("/internal")[1], params, headers))
            body = PAGE if url.endswith("/page") else {"rows": [1]}
            return mock.Mock(status_code=self.status, content=json.dumps(body).encode(),
                             headers={"content-type": "application/json", "set-cookie": "a=b"})

        for patch in (
            mock.patch.object(web, "_public_limiter", public_pages.Limiter()),
            mock.patch.object(web, "_public_answers", public_pages.Kept()),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.bot_answers = mock.patch.object(web.httpx.AsyncClient, "get", get)

    def visit(self, path, client=None, **kwargs):
        with self.bot_answers:
            return (client or self.browser()).get(f"/public/{path}", **kwargs)

    def test_a_stranger_can_read_a_page_and_its_data(self):
        page = self.visit("main/board")
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.text.startswith("<!DOCTYPE html>"))
        self.assertIn("<h1>Board</h1>", page.text)
        self.assertIn('"/public/main/board/data"', page.text)
        self.assertIn("plugin-ui.css", page.text)
        self.assertIn("<title>Top &lt;/title&gt; members</title>", page.text)
        self.assertNotIn('"</script>"', page.text)

        data = self.visit(f"main/board/server/{GUILD}/data/top?page=2")
        self.assertEqual(data.json(), {"rows": [1]})
        self.assertEqual(self.asked[-1], ("/public/board/data/top", [("page", "2")], {web.GUILD_HEADER: GUILD}))

    def test_the_page_cannot_act_as_the_dashboard(self):
        for path in ("main/board", "main/board/data/top"):
            answer = self.visit(path)
            policy = answer.headers["content-security-policy"]
            self.assertTrue(policy.startswith("sandbox"))
            self.assertNotIn("allow-same-origin", policy)
            self.assertNotIn("set-cookie", answer.headers)

    def test_who_is_signed_in_is_not_passed_on(self):
        self.visit("main/board/data/top", self.login(BOSS))
        self.assertEqual(self.asked, [("/public/board/data/top", None, {})])

    def test_it_is_read_only(self):
        for method in ("post", "put", "delete", "patch"):
            for path in ("main/board", "main/board/data/top"):
                self.assertEqual(getattr(self.browser(), method)(f"/public/{path}").status_code, 405)

    def test_what_is_not_a_page(self):
        for path in ("999999999999999999/board", "main/board/server/abc", "main/board/data/%2e%2e/%2e%2e/stats"):
            self.assertEqual(self.visit(path).status_code, 404, path)
        self.assertEqual(self.asked, [])
        self.status = 404
        self.assertIn("There is no page here.", self.visit("main/board").text)

    def test_answers_are_kept_for_a_moment(self):
        for _ in range(3):
            self.visit("main/board?utm=1")
        self.assertEqual(len(self.asked), 1)
        self.login(BOSS).post("/api/plugins/public", json={"plugin": "board", "enabled": False})
        self.visit("main/board")
        self.assertEqual(len(self.asked), 2)

    def test_a_visitor_can_only_ask_so_often(self):
        with mock.patch.object(public_pages, "VISITOR_LIMIT", 3), \
                mock.patch.object(public_pages.time, "time", return_value=6000.0):
            seen = [self.visit("main/board").status_code for _ in range(4)]
        self.assertEqual(seen, [200, 200, 200, 429])

    def test_a_bot_is_only_asked_so_often_but_kept_answers_stay(self):
        with mock.patch.object(public_pages, "BOT_LIMIT", 1), \
                mock.patch.object(public_pages.time, "time", return_value=6000.0) as now:
            self.assertEqual(self.visit("main/board").status_code, 200)
            self.assertEqual(self.visit("main/board/data/top").headers["retry-after"], "60")
            now.return_value += public_pages.FRESH_SECONDS + 1
            self.assertEqual(self.visit("main/board").status_code, 200)
        self.assertEqual(len(self.asked), 1)

    def test_visitors_behind_a_proxy_are_told_apart(self):
        def who(host, forwarded=""):
            return public_pages.visitor(mock.Mock(client=mock.Mock(host=host), headers={"x-forwarded-for": forwarded}))
        self.assertEqual(who("172.18.0.1", "6.6.6.6, 203.0.113.9"), "203.0.113.9")
        self.assertEqual(who("8.8.8.8", "203.0.113.9"), "8.8.8.8")
        self.assertEqual(who("172.18.0.1"), "172.18.0.1")
        self.assertEqual(who("2a00:1:2:3::1"), who("2a00:1:2:3:ffff::9"))

    def test_only_an_owner_turns_one_on(self):
        payload = {"plugin": "board", "enabled": True}
        self.assertEqual(self.staff_member("manager").post("/api/plugins/public", json=payload).status_code, 403)
        self.assertEqual(self.login(BOSS).post("/api/plugins/public", json=payload).status_code, 200)
        self.assertEqual(history.load()[0]["text"], "Turned on the public page of board")


if __name__ == "__main__":
    unittest.main()
