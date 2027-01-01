"""Backups: what is in one, what is not, and what a restore does to a bot.

    python -m unittest discover tests
"""

import io
import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dopplerbot import backup, instances  # noqa: E402

ADDED = "123456789012345678"
PASSWORD = "correct horse"


def sql(path, *statements):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        rows = [db.execute(s).fetchall() for s in statements]
        db.commit()
    return rows[-1]


SETTINGS = "CREATE TABLE settings (category TEXT, key TEXT, value TEXT, PRIMARY KEY (category, key))"


class BackupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "savedata"
        patch = mock.patch.object(instances, "SAVEDATA_ROOT", self.root)
        patch.start()
        self.addCleanup(patch.stop)

        self.file = Path(temp.name) / "x.doppler-backup"
        sql(self.root / "bot.db", SETTINGS,
            "INSERT INTO settings VALUES ('Main','discord_bot_token','TOKEN-OLD'), ('Main','home_guild_id','1'),"
            "('Main','multi_server','true'), ('levels','rate','5'), ('Plugins','levels','true'), ('Plugins','off','false')")
        sql(self.root / "plugins/levels/data.db", "CREATE TABLE xp (n)", "INSERT INTO xp VALUES (7)")
        (self.root / "embeds").mkdir()
        (self.root / "embeds/a.json").write_text("old")
        (self.root / "bots.json").write_text('{"bots": []}')
        sql(self.root / "bots" / ADDED / "bot.db", SETTINGS, "INSERT INTO settings VALUES ('x','y','OTHER-BOT')")

    def create(self, bot="main"):
        backup.create(bot, "Bot", PASSWORD, self.file)
        return self.file.read_bytes()

    def contents(self, data):
        out = io.BytesIO()
        backup._decrypt(io.BytesIO(data), out, PASSWORD)
        return zipfile.ZipFile(out)

    def check(self, data, bot="main", password=PASSWORD):
        return backup.check(bot, io.BytesIO(data), password)

    def settings(self, bot="main"):
        rows = sql(instances.savedata_dir(bot) / "bot.db", "SELECT category || '/' || key, value FROM settings")
        return dict(rows)

    def change_everything(self):
        sql(self.root / "bot.db",
            "UPDATE settings SET value = 'TOKEN-NEW' WHERE key = 'discord_bot_token'",
            "UPDATE settings SET value = '2' WHERE key = 'home_guild_id'",
            "DELETE FROM settings WHERE key = 'multi_server'",
            "UPDATE settings SET value = '9' WHERE key = 'rate'",
            "INSERT INTO settings VALUES ('later','k','v')")
        sql(self.root / "plugins/levels/data.db", "UPDATE xp SET n = 8")
        (self.root / "embeds/a.json").write_text("new")
        (self.root / "embeds/b.json").write_text("new")

    def assert_changed(self):
        self.assertEqual(self.settings()["levels/rate"], "9")
        self.assertEqual(self.settings()["Main/discord_bot_token"], "TOKEN-NEW")
        self.assertEqual(sql(self.root / "plugins/levels/data.db", "SELECT n FROM xp"), [(8,)])
        self.assertEqual((self.root / "embeds/a.json").read_text(), "new")
        self.assertTrue((self.root / "embeds/b.json").exists())

    def assert_restored(self):
        self.assertEqual(self.settings(), {
            "Main/discord_bot_token": "TOKEN-NEW", "Main/home_guild_id": "2",
            "levels/rate": "5", "Plugins/levels": "true", "Plugins/off": "false",
        })
        self.assertEqual(sql(self.root / "plugins/levels/data.db", "SELECT n FROM xp"), [(7,)])
        self.assertEqual((self.root / "embeds/a.json").read_text(), "old")
        self.assertFalse((self.root / "embeds/b.json").exists())
        # The other bots are none of its business.
        self.assertTrue((self.root / "bots.json").exists())
        self.assertEqual(self.settings(ADDED), {"x/y": "OTHER-BOT"})

    def test_contents(self):
        data = self.create()
        archive = self.contents(data)
        self.assertEqual(set(archive.namelist()),
                         {"manifest.json", "bot.db", "files/plugins/levels/data.db", "files/embeds/a.json"})
        everything = b"".join(archive.read(n) for n in archive.namelist())
        self.assertNotIn(b"TOKEN-OLD", everything)
        self.assertNotIn(b"OTHER-BOT", everything)
        self.assertNotIn(b"levels", data)

    def test_database_in_use(self):
        path = self.root / "plugins/levels/data.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("INSERT INTO xp VALUES (99)")
            db.commit()
            archive = self.contents(self.create())
        self.assertFalse([n for n in archive.namelist() if n.endswith(("-wal", "-shm"))])
        copy = self.root.parent / "copy.db"
        copy.write_bytes(archive.read("files/plugins/levels/data.db"))
        self.assertEqual(sql(copy, "SELECT n FROM xp"), [(7,), (99,)])

    def test_refuses_what_it_cannot_trust(self):
        with mock.patch.object(backup, "_CHUNK", 200):
            data = self.create()
            step = 200 + backup._TAG
            start = len(backup._MAGIC) + 16
            swapped = data[:start] + data[start + step:start + 2 * step] + data[start:start + step] + data[start + 2 * step:]
            for name, bad in {
                "changed": data[:-1] + bytes([data[-1] ^ 1]), "cut": data[:start + 2 * step],
                "swapped": swapped, "empty": b"", "header": data[:start], "other": b"PK" + bytes(500),
                "newer": data[:len(backup._MAGIC) - 1] + b"\x02" + data[len(backup._MAGIC):],
            }.items():
                with self.subTest(name), self.assertRaises(backup.BackupError):
                    self.check(bad)
            with self.assertRaisesRegex(backup.BackupError, "password is wrong"):
                self.check(data, password="something else")
        with self.assertRaises(backup.BackupError):
            backup.create("main", "Bot", "short", self.file)
        self.assertEqual([p.name for p in (self.root / "restore").iterdir()], [])

    def test_refuses_files_outside_the_bots_data(self):
        for name in ("files/../../x", "/etc/x", "files/bots.json", "files/bots/1/bot.db", "files/bot.db", "x",
                     "files/restore/pending/x", "files/bot.db-wal"):
            with self.subTest(name), self.assertRaises(backup.BackupError):
                backup._check_member(zipfile.ZipInfo(name))

    def test_restore_and_undo(self):
        found_in = self.create()
        self.change_everything()
        found = self.check(found_in)
        self.assertEqual((found["bot_name"], found["plugins"]), ("Bot", ["levels"]))
        self.assert_changed()

        # The dashboard keeps its connection open throughout.
        with closing(sqlite3.connect(self.root / "bot.db")) as dashboard:
            dashboard.execute("SELECT * FROM settings").fetchall()
            backup.confirm("main")
            self.assertTrue(backup.is_pending("main"))
            self.assertTrue(backup.apply_pending("main"))
            self.assertEqual(dashboard.execute("SELECT value FROM settings WHERE key = 'rate'").fetchall(), [("5",)])
        self.assert_restored()
        self.assertTrue(backup.status("main")["undo"])
        self.assertNotIn(b"TOKEN-NEW", (self.root / "restore/undo/bot.db").read_bytes())

        backup.undo("main")
        self.assertTrue(backup.apply_pending("main"))
        self.assert_changed()
        with self.assertRaises(backup.BackupError):
            backup.confirm("main")

    def test_restore_onto_another_version_and_bot(self):
        data = self.create()
        guild = "CREATE TABLE guild_settings (guild_id TEXT, category TEXT, key TEXT, value TEXT)"
        sql(self.root / "bots" / ADDED / "bot.db", guild, "INSERT INTO guild_settings VALUES ('1','a','b','c')",
            "ALTER TABLE settings ADD COLUMN extra TEXT DEFAULT 'd'")
        self.check(data, ADDED)
        backup.confirm(ADDED)
        self.assertTrue(backup.apply_pending(ADDED))
        db = self.root / "bots" / ADDED / "bot.db"
        self.assertEqual(sql(db, "SELECT * FROM guild_settings"), [])
        self.assertEqual(sql(db, "SELECT value, extra FROM settings WHERE key = 'rate'"), [("5", "d")])
        self.assertNotIn("Main/discord_bot_token", self.settings(ADDED))
        self.assertTrue((self.root / "bots" / ADDED / "embeds/a.json").exists())

    def test_failure_keeps_the_data(self):
        data = self.create()
        self.change_everything()
        real = backup._move_entries
        for fail_at in (1, 2, 3):
            with self.subTest(fail_at):
                self.check(data)
                backup.confirm("main")
                calls = []

                def move(source, target):
                    calls.append(1)
                    real(source, target)
                    if len(calls) == fail_at:
                        raise OSError("disk trouble")

                broken = mock.patch.object(backup, "_move_entries", move) if fail_at < 3 else \
                    mock.patch.object(backup, "_load_settings", side_effect=OSError("disk trouble"))
                with broken, self.assertLogs("backup"):
                    self.assertFalse(backup.apply_pending("main"))
                self.assert_changed()
                status = backup.status("main")
                self.assertFalse(status["pending"] or status["result"]["ok"])
                self.assertEqual([p.name for p in (self.root / "restore").iterdir()], ["result.json"])

    def test_continues_after_a_power_cut(self):
        """Killed at every rename in turn, then started again."""
        class PowerCut(BaseException):
            pass

        data = self.create()
        real = Path.rename
        cut_at = 0
        while True:
            cut_at += 1
            sql(self.root / "bot.db", "DELETE FROM settings WHERE key = 'k'")
            self.change_everything()
            self.check(data)
            backup.confirm("main")
            calls = []

            def rename(path, target):
                calls.append(1)
                if len(calls) == cut_at:
                    raise PowerCut
                return real(path, target)

            with mock.patch.object(Path, "rename", rename):
                try:
                    backup.apply_pending("main")
                    break
                except PowerCut:
                    pass
            if backup.is_pending("main"):
                self.assertTrue(backup.apply_pending("main"))
            self.assert_restored()
        self.assertGreater(cut_at, 5)

        # Whatever the last cut left behind did not confuse this restore.
        self.assert_restored()
        backup.undo("main")
        backup.apply_pending("main")
        self.assert_changed()


if __name__ == "__main__":
    unittest.main()
