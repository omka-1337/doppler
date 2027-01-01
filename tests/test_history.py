"""The activity history: that changes are in it, and secrets are not.

    python -m unittest discover tests
"""

import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_staff import BOSS, HELPER, DashboardTest  # noqa: E402

from dopplerbot import backup, history, instances, staff  # noqa: E402
from web import app as web  # noqa: E402

# Routes that are not a GET and change nothing worth finding later.
NOT_RECORDED = {
    "setup_validate_token", "setup_validate_secret",  # only look
    "check_backup", "discard_backup",                 # a backup nobody has confirmed yet
}


class HistoryTest(DashboardTest):
    def setUp(self):
        super().setUp()
        history._recent.clear()

    def texts(self):
        return [entry["text"] for entry in history.load()]

    def test_every_route_that_changes_something_records_it(self):
        for route in [*web.app.routes, *web.bot_router.routes]:
            if not hasattr(route, "endpoint") or not (getattr(route, "methods", None) or set()) - {"GET", "HEAD"}:
                continue
            name = route.endpoint.__name__
            recorded = "record" in inspect.signature(route.endpoint).parameters \
                and "record" in inspect.getsource(route.endpoint).split(":\n", 1)[1]
            self.assertNotEqual(recorded, name in NOT_RECORDED, name)

    def test_who_what_and_when(self):
        manager = self.staff_member("manager")
        manager.post("/api/plugins/toggle", json={"plugin": "tickets", "enabled": False})
        entry = history.load()[0]
        self.assertEqual((entry["user_id"], entry["user"], entry["role"], entry["bot"], entry["text"]),
                         (HELPER, "name2", "manager", "main", "Turned off tickets"))
        self.assertGreater(entry["at"], 0)

    def test_what_was_refused_is_not_recorded(self):
        manager = self.staff_member("manager")
        before = self.texts()
        manager.post("/api/plugins/settings", json={"plugin": "tickets", "values": {"api_key": "x"}})
        manager.post("/api/plugins/install", json={"source": "a", "plugin": "b"})
        self.login(BOSS).post(f"/api/staff/{HELPER}", json={"role": "owner", "bots": ["main"]})
        self.assertEqual(self.texts(), before)

    def test_a_plugin_that_does_not_start_was_still_turned_on(self):
        failure = mock.AsyncMock(side_effect=web.HTTPException(status_code=500, detail="boom"))
        with mock.patch.object(web, "_call_bot", failure):
            res = self.login(BOSS).post("/api/plugins/toggle", json={"plugin": "tickets", "enabled": True})
        self.assertEqual(res.status_code, 500)
        self.assertEqual(history.load()[0]["details"], ["It did not start"])

    def test_values_that_may_be_private_are_left_out(self):
        boss = self.login(BOSS)
        boss.post("/api/plugins/settings", json={
            "plugin": "tickets", "values": {"channel": "5", "api_key": "NEW-SECRET"}})
        self.assertEqual(history.load()[0]["details"], ["api_key"])  # the channel is the same as before
        with mock.patch.object(web, "set_settings", mock.AsyncMock()):
            boss.post("/api/save-settings", json={"category": "Modules", "settings": {"some_key": "NEW-SECRET"}})
        with mock.patch.object(web, "_call_broker", mock.AsyncMock(return_value={})):
            boss.post("/api/providers", json={
                "section": "ai", "values": {"provider": "gemini", "gemini_api_key": "NEW-SECRET"}})
        self.assertEqual(len(history.load()), 3)
        self.assertNotIn("NEW-SECRET", (instances.SAVEDATA_ROOT / history.FILENAME).read_text())

    def test_old_and_new_value(self):
        choices = [{"value": "a", "label": "First"}, {"value": "b", "label": "Second"}]
        schema = [
            {"key": "on", "type": "bool", "label": "Enabled"},
            {"key": "size", "type": "slider", "label": "Size"},
            {"key": "same", "type": "slider", "label": "Same"},
            {"key": "mode", "type": "select", "label": "Mode", "choices": choices},
            {"key": "text", "type": "text", "label": "Text"},
            {"key": "unsent", "type": "bool", "label": "Unsent"},
        ]
        before = {"on": False, "size": 1.0, "same": 5.0, "mode": "a", "text": "old", "unsent": True}
        values = {"on": "true", "size": "2.5", "same": "5", "mode": "b", "text": "new"}
        self.assertEqual(web._settings_changes(schema, before, values),
                         ["Enabled: off → on", "Size: 1 → 2.5", "Mode: First → Second", "Text"])

    def test_plugin_actions(self):
        moderator = self.staff_member("moderator", plugins=["tickets"])
        before = len(history.load())
        moderator.get("/api/plugin/tickets/list")
        moderator.post("/api/plugin/music/play")  # refused
        self.assertEqual(len(history.load()), before)
        for _ in range(3):
            moderator.post("/api/plugin/tickets/close/5")
        moderator.post("/api/plugin/tickets/close/6")
        self.assertEqual([e["details"] for e in history.load()[:-before]],
                         [["POST /close/6"], ["POST /close/5"]])

    def test_staff_changes(self):
        helper, boss = self.login(HELPER), self.login(BOSS)
        helper.post("/auth/request")
        helper.post("/auth/request")
        allow = {"role": "moderator", "bots": ["main"], "plugins": ["tickets"]}
        boss.post(f"/api/staff/{HELPER}", json=allow)
        boss.post(f"/api/staff/{HELPER}", json={**allow, "role": "manager"})
        boss.delete(f"/api/staff/{HELPER}")
        self.assertEqual(self.texts()[::-1], [
            "Asked for access", "Gave name2 access", "Changed what name2 may do", "Took name2 off the staff list"])
        self.assertEqual(history.load()[2]["details"],
                         ["Role: moderator", "Plugin pages: tickets", "Bots: Bot"])

    def test_only_owners_see_it(self):
        manager = self.staff_member("manager")
        self.assertEqual(manager.get("/api/history").status_code, 403)
        self.assertEqual(manager.get("/history").headers["location"], "/")
        boss = self.login(BOSS)
        self.assertEqual(boss.get("/history").status_code, 200)
        self.assertEqual(boss.get("/api/history").json()["entries"][0]["text"], "Asked for access")

    def test_filters_and_pages(self):
        for i in range(60):
            history.add({"id": BOSS, "name": "Boss"}, "owner", f"Change {i}", bot_id="main")
        history.add({"id": HELPER, "name": "Helper"}, "manager", "Something else", ["Volume: 1 → 2"], bot_id="gone", bot_name="Gone")
        get = lambda **q: self.login(BOSS).get("/api/history", params=q).json()

        first = get()
        self.assertEqual((len(first["entries"]), first["more"]), (50, True))
        rest = get(after=first["entries"][-1]["id"])
        self.assertEqual((len(rest["entries"]), rest["more"]), (11, False))
        self.assertEqual(rest["entries"][-1]["text"], "Change 0")
        self.assertEqual(get(after="unknown")["entries"], [])

        for query in ({"user": HELPER}, {"bot": "gone"}, {"search": "volume HELPER"}):
            self.assertEqual([e["text"] for e in get(**query)["entries"]], ["Something else"], query)
        self.assertEqual([p["name"] for p in first["people"]], ["Boss", "Helper"])
        self.assertEqual({b["name"] for b in first["bots"]}, {"Bot", "Gone"})

    def test_the_file(self):
        with mock.patch.object(history, "MAX_BYTES", 1000):
            for i in range(40):
                history.add(None, "", f"Change {i}")
        self.assertEqual(self.texts()[0], "Change 39")
        self.assertLess(sum(f.stat().st_size for f in instances.SAVEDATA_ROOT.glob("history*")), 3000)

        path = instances.SAVEDATA_ROOT / history.FILENAME
        with path.open("a") as f:
            f.write('{"id": "cut sho')
        self.assertEqual(self.texts()[0], "Change 39")
        history.add(None, "", "After it")
        self.assertEqual(self.texts()[:2], ["After it", "Change 39"])
        for name in (history.FILENAME, history.OLDER_FILENAME):
            self.assertFalse(backup._is_data(name))

    def test_a_full_disk_does_not_undo_a_change(self):
        with mock.patch.object(Path, "open", side_effect=OSError("disk full")), self.assertLogs("history"):
            history.add(None, "", "Change")


if __name__ == "__main__":
    unittest.main()
