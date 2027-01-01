"""Backing up one bot's data, and putting it back.

A backup is everything in the bot's data directory: its settings, which plugins
are on, and every plugin's databases and files. Plugins keep credentials there
too -- a music worker's token is a row in a table nobody but the plugin can
recognise -- so the file is always encrypted, with a password chosen when it is
made. What belongs to the install rather than to the bot stays out entirely; see
``KEPT_SETTINGS``. So do the AI keys, which only the broker can read.

The dashboard makes backups, and unpacks an uploaded one next to the bot's data.
Putting it in place is the supervisor's job, since the bot must not be running
while its files are swapped. The two meet in ``<data directory>/restore/``:

    checked/  unpacked and verified, waiting for the operator to confirm
    pending/  confirmed; the supervisor applies it within a second or so
    undo/     what the last restore replaced, in the same form, so that
              undoing a restore is restoring this

Each holds ``manifest.json``, ``bot.db`` and ``files/``.
"""

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import struct
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

from dopplerbot import __version__, instances

log = logging.getLogger("backup")

FORMAT = 1
MIN_PASSWORD_LENGTH = 8

# Rows of the settings table that are neither backed up nor overwritten. The
# token decides which bot this is, and an old one would stop it from starting.
# The other two decide which servers the bot leaves, and who may log in.
KEPT_SETTINGS = (("Main", "discord_bot_token"), ("Main", "home_guild_id"), ("Main", "multi_server"))

RESTORE_DIR = "restore"
# In the data directory, but not part of this bot's data. The registry, the other
# bots' directories, the staff and the history are only there for the main bot.
_NOT_DATA = {RESTORE_DIR, "bots", "bots.json", "bots.tmp", "staff.json", "staff.tmp",
             "history.jsonl", "history.old.jsonl"}
_SQLITE_SIDE_FILES = ("-wal", "-shm", "-journal")

# How long an uploaded backup waits for a confirmation before it is deleted.
CHECKED_SECONDS = 3600


class BackupError(Exception):
    """Something the operator can act on; the message is shown to them."""


# ------------------------------------------------------------------ encryption
#
# AES-256-GCM over chunks, so that a large backup never has to fit in memory.
# Every chunk's nonce is its position, and the last chunk is marked as such:
# reordering or cutting the file short is caught just like changing it. The key
# is only ever used for one file, because the salt is random.

_MAGIC = b"DOPPLER-BACKUP\x01"
_CHUNK = 1024 * 1024
_TAG = 16


def _cipher(password: str, salt: bytes):
    # Imported here: the bot process and its supervisor never need it.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**16, r=8, p=1,
                         maxmem=128 * 1024 * 1024, dklen=32)
    return AESGCM(key)


def _nonce(index: int) -> bytes:
    return struct.pack(">IQ", 0, index)


class _EncryptingWriter:
    """A write-only file. zipfile accepts one that cannot seek."""

    def __init__(self, out, password: str):
        salt = os.urandom(16)
        self._out = out
        self._cipher = _cipher(password, salt)
        self._buffer = bytearray()
        self._index = 0
        out.write(_MAGIC + salt)

    def write(self, data) -> int:
        self._buffer += data
        # One full chunk is held back, as it may turn out to be the last.
        while len(self._buffer) > _CHUNK:
            self._emit(bytes(self._buffer[:_CHUNK]), b"more")
            del self._buffer[:_CHUNK]
        return len(data)

    def _emit(self, chunk: bytes, position: bytes) -> None:
        self._out.write(self._cipher.encrypt(_nonce(self._index), chunk, position))
        self._index += 1

    def flush(self) -> None:
        pass

    def finish(self) -> None:
        self._emit(bytes(self._buffer), b"last")


def _decrypt(source, out, password: str) -> None:
    from cryptography.exceptions import InvalidTag

    header = source.read(len(_MAGIC) + 16)
    if len(header) != len(_MAGIC) + 16 or not header.startswith(_MAGIC[:-1]):
        raise BackupError("This is not a Doppler backup.")
    if not header.startswith(_MAGIC):
        raise BackupError("This backup was made by a newer version of Doppler. Update first.")

    cipher = _cipher(password, header[len(_MAGIC):])
    index = 0
    chunk = source.read(_CHUNK + _TAG)
    while True:
        following = source.read(_CHUNK + _TAG)
        try:
            out.write(cipher.decrypt(_nonce(index), chunk, b"more" if following else b"last"))
        except InvalidTag:
            raise BackupError(
                "The password is wrong, or the file is damaged." if index == 0
                else "The file is damaged or incomplete."
            ) from None
        if not following:
            return
        chunk = following
        index += 1


# -------------------------------------------------------------------- creating

def _is_sqlite(path: Path) -> bool:
    with path.open("rb") as f:
        return f.read(16) == b"SQLite format 3\x00"


def _snapshot(source: Path, target: Path) -> None:
    """Copy a database that may be in use, as of one moment."""
    with closing(sqlite3.connect(source, timeout=10)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def _snapshot_settings(directory: Path, target: Path) -> None:
    """Copy bot.db without the rows that stay with the install."""
    _snapshot(directory / "bot.db", target)
    with closing(sqlite3.connect(target, isolation_level=None)) as db:
        db.executemany("DELETE FROM settings WHERE category = ? AND key = ?", KEPT_SETTINGS)
        # Deleted rows stay readable in the file until it is rewritten.
        db.execute("VACUUM")


def _is_data(name: str) -> bool:
    return name not in _NOT_DATA and name.removesuffix("-wal").removesuffix("-shm").removesuffix(
        "-journal") != "bot.db"


def _data_files(directory: Path):
    """Every file besides bot.db, with its path relative to the directory."""
    for entry in sorted(directory.iterdir()):
        if not _is_data(entry.name) or entry.is_symlink():
            continue
        if entry.is_file():
            yield entry, entry.name
        for folder, _, names in os.walk(entry):  # does not follow links
            for name in sorted(names):
                path = Path(folder) / name
                if path.is_file() and not path.is_symlink():
                    yield path, path.relative_to(directory).as_posix()


def _plugins_on(settings_db: Path) -> list[str]:
    """The plugins this bot runs, in any of its servers."""
    with closing(sqlite3.connect(settings_db)) as db:
        rows = db.execute("SELECT key, value FROM settings WHERE category = 'Plugins'").fetchall()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'guild_settings'").fetchone():
            rows += db.execute("SELECT key, value FROM guild_settings WHERE category = 'Plugins'").fetchall()
    return sorted({plugin for plugin, state in rows if state.strip().lower() == "true"})


def _write_manifest(target: Path, manifest: dict) -> None:
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def create(bot_id: str, bot_name: str, password: str, target: Path) -> None:
    """Write an encrypted backup of one bot to `target`. The bot may be running."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise BackupError(f"Use a password of at least {MIN_PASSWORD_LENGTH} characters.")

    directory = instances.savedata_dir(bot_id)
    if not (directory / "bot.db").exists():
        raise BackupError("This bot has no data yet.")

    with target.open("wb") as raw, tempfile.TemporaryDirectory() as scratch:
        writer = _EncryptingWriter(raw, password)
        snapshot = Path(scratch) / "snapshot.db"

        with zipfile.ZipFile(writer, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
            _snapshot_settings(directory, snapshot)
            archive.writestr("manifest.json", json.dumps({
                "format": FORMAT,
                "version": __version__,
                "created_at": int(time.time()),
                "bot_name": bot_name,
            }))
            archive.write(snapshot, "bot.db")
            snapshot.unlink()

            for path, relative in _data_files(directory):
                try:
                    database = _is_sqlite(path)
                    if not database:
                        base = next((relative.removesuffix(s) for s in _SQLITE_SIDE_FILES
                                     if relative.endswith(s)), None)
                        if base and (directory / base).is_file() and _is_sqlite(directory / base):
                            continue  # already part of the snapshot
                        archive.write(path, f"files/{relative}")
                        continue
                    _snapshot(path, snapshot)
                except FileNotFoundError:
                    continue  # a plugin deleted it in the meantime
                except sqlite3.OperationalError as e:
                    raise BackupError(f"Could not read the database {relative}: {e}") from e
                except sqlite3.DatabaseError:
                    # Only looks like one, or is damaged. Kept as it is.
                    archive.write(path, f"files/{relative}")
                    snapshot.unlink(missing_ok=True)
                    continue
                archive.write(snapshot, f"files/{relative}")
                snapshot.unlink()
        writer.finish()


# ------------------------------------------------------------------- restoring

def _area(bot_id: str) -> Path:
    return instances.savedata_dir(bot_id) / RESTORE_DIR


def _check_member(info: zipfile.ZipInfo) -> None:
    path = PurePosixPath(info.filename)
    if info.filename in ("manifest.json", "bot.db"):
        return
    if (
        path.is_absolute() or ".." in path.parts or "\\" in info.filename or "\0" in info.filename
        or len(path.parts) < 2 or path.parts[0] != "files" or not _is_data(path.parts[1])
    ):
        raise BackupError("The backup contains a file that does not belong in one.")


def _read_manifest(directory: Path) -> dict | None:
    try:
        return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _describe(directory: Path) -> dict | None:
    manifest = _read_manifest(directory)
    if manifest is None:
        return None
    return {
        "created_at": manifest.get("created_at"),
        "bot_name": manifest.get("bot_name", ""),
        "version": manifest.get("version", ""),
        "plugins": manifest.get("plugins", []),
    }


def check(bot_id: str, upload, password: str) -> dict:
    """Unpack an uploaded backup and verify it. Changes nothing about the bot."""
    area = _area(bot_id)
    area.mkdir(parents=True, exist_ok=True)
    checked = area / "checked"

    with tempfile.TemporaryDirectory(dir=area, prefix="upload-") as scratch:
        unpacked = Path(scratch) / "unpacked"
        (unpacked / "files").mkdir(parents=True)
        plain = Path(scratch) / "backup.zip"
        with plain.open("wb") as out:
            _decrypt(upload, out, password)

        try:
            with zipfile.ZipFile(plain) as archive:
                members = archive.infolist()
                for info in members:
                    _check_member(info)
                if sum(info.file_size for info in members) > shutil.disk_usage(area).free:
                    raise BackupError("There is not enough free disk space to restore this backup.")
                archive.extractall(unpacked)
        except (zipfile.BadZipFile, EOFError) as e:
            raise BackupError("The file is damaged.") from e

        manifest = _read_manifest(unpacked)
        if not isinstance(manifest, dict) or not isinstance(manifest.get("format"), int):
            raise BackupError("The file is damaged.")
        if manifest["format"] > FORMAT:
            raise BackupError("This backup was made by a newer version of Doppler. Update first.")
        try:
            manifest["plugins"] = _plugins_on(unpacked / "bot.db")
        except sqlite3.Error as e:
            raise BackupError("The settings in this backup cannot be read.") from e
        _write_manifest(unpacked, manifest)

        shutil.rmtree(checked, ignore_errors=True)
        unpacked.rename(checked)
    return _describe(checked)


def discard(bot_id: str) -> None:
    """Drop an uploaded backup that was not confirmed."""
    shutil.rmtree(_area(bot_id) / "checked", ignore_errors=True)


def forget_requests(bot_id: str) -> None:
    """Drop anything not applied yet, for a bot that is being removed."""
    discard(bot_id)
    shutil.rmtree(_area(bot_id) / "pending", ignore_errors=True)


def _request(bot_id: str, name: str, missing: str) -> None:
    area = _area(bot_id)
    if (area / "pending").exists():
        raise BackupError("A restore is already in progress.")
    (area / "result.json").unlink(missing_ok=True)
    try:
        (area / name).rename(area / "pending")
    except FileNotFoundError:
        raise BackupError(missing) from None


def confirm(bot_id: str) -> None:
    _request(bot_id, "checked", "The uploaded backup is no longer there. Upload it again.")


def undo(bot_id: str) -> None:
    _request(bot_id, "undo", "There is no restore to undo.")


def is_pending(bot_id: str) -> bool:
    return (_area(bot_id) / "pending").exists()


def status(bot_id: str) -> dict:
    """What the dashboard shows: a restore under way, how the last one went,
    and what undoing it would bring back."""
    area = _area(bot_id)
    checked = area / "checked"
    try:
        # The rename that put it there kept the directory's own times, and the
        # manifest was the last thing written into it.
        if time.time() - (checked / "manifest.json").stat().st_mtime > CHECKED_SECONDS:
            discard(bot_id)
    except FileNotFoundError:
        pass
    try:
        result = json.loads((area / "result.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = None
    return {"pending": is_pending(bot_id), "result": result, "undo": _describe(area / "undo")}


# -------------------------------------------------------------------- applying
#
# Everything below runs in the supervisor, while the bot is stopped. It is made
# of renames within one directory, so it takes no extra space and can continue
# where it was if the machine goes down in between:
#
#     replacing/  being filled with the bot's current files
#     replaced/   complete; the backup's files are being moved in

def _move_entries(source: Path, target: Path) -> None:
    for entry in list(source.iterdir()):
        if _is_data(entry.name):
            entry.rename(target / entry.name)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _load_settings(directory: Path, backup_db: Path) -> None:
    """Replace the contents of bot.db, in one transaction.

    The file itself stays: the dashboard has it open. So does its schema, as the
    backup may be from an older version: whatever it does not have ends up empty
    or at its default, and what this version does not know is left out.
    """
    with closing(sqlite3.connect(directory / "bot.db", timeout=10, isolation_level=None)) as db:
        db.execute("ATTACH DATABASE ? AS backup", (str(backup_db),))

        def tables(schema: str) -> set[str]:
            return {name for (name,) in db.execute(
                f"SELECT name FROM {schema}.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )}

        def columns(schema: str, table: str) -> list[str]:
            return [row[1] for row in db.execute(f"PRAGMA {schema}.table_info({_quote(table)})")]

        db.execute("BEGIN IMMEDIATE")
        try:
            kept = [
                (category, key, row[0]) for category, key in KEPT_SETTINGS
                if (row := db.execute(
                    "SELECT value FROM main.settings WHERE category = ? AND key = ?", (category, key)
                ).fetchone())
            ]
            available = tables("backup")
            for table in tables("main"):
                name = _quote(table)
                db.execute(f"DELETE FROM main.{name}")
                if table not in available:
                    continue
                theirs = columns("backup", table)
                shared = ", ".join(_quote(c) for c in columns("main", table) if c in theirs)
                if shared:
                    db.execute(f"INSERT INTO main.{name} ({shared}) SELECT {shared} FROM backup.{name}")
            db.executemany("DELETE FROM main.settings WHERE category = ? AND key = ?", KEPT_SETTINGS)
            db.executemany("INSERT INTO main.settings (category, key, value) VALUES (?, ?, ?)", kept)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def _apply(directory: Path) -> None:
    area = directory / RESTORE_DIR
    pending, replacing, replaced = area / "pending", area / "replacing", area / "replaced"

    if (area / "applied").exists():
        _finish(area)  # an earlier restore was interrupted at its very end

    if not replaced.exists():
        (replacing / "files").mkdir(parents=True, exist_ok=True)
        # Written before anything moves, and complete once the manifest is there.
        if not (replacing / "manifest.json").exists():
            (replacing / "bot.db").unlink(missing_ok=True)
            _snapshot_settings(directory, replacing / "bot.db")
            _write_manifest(replacing, {
                "format": FORMAT, "version": __version__, "created_at": int(time.time()),
            })
        _move_entries(directory, replacing / "files")
        replacing.rename(replaced)

    _move_entries(pending / "files", directory)
    _load_settings(directory, pending / "bot.db")

    # From here on there is nothing left to continue, only to tidy up.
    pending.rename(area / "applied")
    _finish(area)


def _finish(area: Path) -> None:
    if (area / "replaced").exists():
        shutil.rmtree(area / "undo", ignore_errors=True)
        (area / "replaced").rename(area / "undo")
    shutil.rmtree(area / "applied", ignore_errors=True)


def _roll_back(directory: Path) -> None:
    area = directory / RESTORE_DIR
    replacing, replaced = area / "replacing", area / "replaced"
    if replaced.exists():
        # The old files were all out of the way, so these are the backup's.
        discarded = Path(tempfile.mkdtemp(dir=area, prefix="failed-"))
        _move_entries(directory, discarded)
        _move_entries(replaced / "files", directory)
        shutil.rmtree(discarded, ignore_errors=True)
    elif (replacing / "files").exists():
        _move_entries(replacing / "files", directory)
    for leftover in (replacing, replaced, area / "pending"):
        shutil.rmtree(leftover, ignore_errors=True)


def apply_pending(bot_id: str) -> bool:
    """Put a confirmed backup in place. The bot must not be running.

    If anything goes wrong the bot is left with the data it had, and the
    dashboard is told why.
    """
    directory = instances.savedata_dir(bot_id)
    error = None
    try:
        _apply(directory)
        log.info("Restored the data of bot %s from a backup.", bot_id)
    except Exception as e:
        log.exception("Restoring bot %s failed; keeping the data it had", bot_id)
        error = f"{type(e).__name__}: {e}"
        _roll_back(directory)

    (directory / RESTORE_DIR / "result.json").write_text(
        json.dumps({"ok": error is None, "error": error, "at": int(time.time())}), encoding="utf-8"
    )
    return error is None
