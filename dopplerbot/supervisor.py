"""Runs one bot process per configured bot.

This is what the bot container starts. It follows ``savedata/bots.json``, so a
bot added, stopped or removed on the dashboard's home page starts or stops
within a couple of seconds, without anything touching Docker.
"""

import asyncio
import logging
import os
import signal
import sqlite3
import sys
import time

import httpx

from dopplerbot import backup, instances

log = logging.getLogger("supervisor")

POLL_SECONDS = 1.0
# Compose allows a container ten seconds to stop; this has to fit inside that.
STOP_GRACE_SECONDS = 7.0
MAX_BACKOFF_SECONDS = 60.0
# A process that lasted this long was working, so its next failure starts the
# backoff over.
HEALTHY_SECONDS = 60.0

BROKER_URL = os.getenv("BROKER_URL", "http://doppler_service_broker:8002")


def has_token(bot: instances.BotInstance) -> bool:
    """Whether there is any point in starting this bot yet.

    On a fresh install the token arrives while this is already running. Waiting
    for it here means setup is picked up at once, rather than the bot being
    started over and over just to report that it has none.
    """
    if bot.is_main and os.getenv("DISCORD_BOT_TOKEN", "").strip():
        return True

    path = instances.savedata_dir(bot.id) / "bot.db"
    if not path.exists():
        return False
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            row = db.execute(
                "SELECT value FROM settings WHERE category = 'Main' AND key = 'discord_bot_token'"
            ).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return False
    return bool(row and row[0].strip())


class BotProcess:
    """Keeps one bot running until told to stop."""

    def __init__(self, bot: instances.BotInstance):
        self.bot = bot
        self.stopping = asyncio.Event()
        self.task = asyncio.create_task(self._run())

    def _environment(self) -> dict:
        env = dict(os.environ)
        env["DOPPLER_BOT_ID"] = self.bot.id
        env["DOPPLER_INTERNAL_PORT"] = str(self.bot.port)
        if not self.bot.is_main:
            # The environment carries the main bot's token. Set empty rather
            # than unset, so that reading .env does not put it back.
            env["DISCORD_BOT_TOKEN"] = ""
            # Likewise a YouTube account: it would be copied into this bot's
            # music settings, and put back whenever someone cleared it there.
            env["YOUTUBE_OAUTH_REFRESH_TOKEN"] = ""
        return env

    async def _wait(self, awaitable, timeout: float | None = None) -> bool:
        """Wait for something or for a stop request. True if it was a stop."""
        waiters = [asyncio.ensure_future(awaitable), asyncio.create_task(self.stopping.wait())]
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for waiter in waiters:
            waiter.cancel()
        return self.stopping.is_set()

    async def _run(self):
        backoff = 1.0
        while not self.stopping.is_set():
            if not has_token(self.bot):
                await self._wait(asyncio.sleep(POLL_SECONDS))
                continue

            started = time.monotonic()
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "dopplerbot.bot", env=self._environment()
            )
            log.info("Started bot %s (pid %s).", self.bot.id, process.pid)

            if await self._wait(process.wait()):
                await self._terminate(process)
                return

            if time.monotonic() - started >= HEALTHY_SECONDS:
                backoff = 1.0
            log.warning("Bot %s exited with code %s; restarting in %.0fs.",
                        self.bot.id, process.returncode, backoff)
            await self._wait(asyncio.sleep(backoff))
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)

    async def _terminate(self, process):
        if process.returncode is not None:
            return
        # SIGINT, not SIGTERM: Python turns it into KeyboardInterrupt, which
        # lets the bot leave the gateway and close its database.
        process.send_signal(signal.SIGINT)
        try:
            await asyncio.wait_for(process.wait(), STOP_GRACE_SECONDS)
        except asyncio.TimeoutError:
            log.warning("Bot %s did not stop in time; killing it.", self.bot.id)
            process.kill()
            await process.wait()
        log.info("Stopped bot %s.", self.bot.id)

    async def stop(self):
        self.stopping.set()
        await self.task


async def stop_sidecars(bot_id: str) -> None:
    """Take down a stopped bot's sidecars, which would otherwise run for no one."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{BROKER_URL}/services/stop-bot", json={"bot": bot_id}, timeout=60.0
            )
        response.raise_for_status()
    except Exception as e:
        log.warning("Could not stop the services of bot %s: %s", bot_id, e)


async def restore(bot_id: str, process: BotProcess | None) -> None:
    """Put a backup in place that was confirmed on the dashboard."""
    log.info("Restoring bot %s from a backup.", bot_id)
    if process is not None:
        await process.stop()
    # Started again by their plugins, with the settings that were restored.
    await stop_sidecars(bot_id)
    try:
        await asyncio.to_thread(backup.apply_pending, bot_id)
    except Exception:
        # Only bookkeeping can fail here, and it must not take the other bots down.
        log.exception("Could not finish restoring bot %s", bot_id)


async def supervise(shutdown: asyncio.Event) -> None:
    running: dict[str, BotProcess] = {}
    registry_error = None

    while not shutdown.is_set():
        wanted = None
        try:
            bots = instances.load_all()
            known = [b.id for b in bots]
            wanted = {b.id: b for b in bots if b.enabled}
            registry_error = None
        except Exception as e:
            # Leave the added bots exactly as they are until it can be read.
            if str(e) != registry_error:
                registry_error = str(e)
                log.error("Could not read %s: %s", instances.REGISTRY_FILE, e)
            if instances.MAIN_BOT_ID not in running:
                running[instances.MAIN_BOT_ID] = BotProcess(instances.MAIN_BOT)

        if wanted is not None:
            stopped = [i for i, p in running.items()
                       if i not in wanted or wanted[i].revision != p.bot.revision]
            await asyncio.gather(*(running.pop(i).stop() for i in stopped))
            await asyncio.gather(*(stop_sidecars(i) for i in stopped if i not in wanted))

            # Stopped bots too: their data can be restored without starting them.
            restoring = [i for i in known if backup.is_pending(i)]
            await asyncio.gather(*(restore(i, running.pop(i, None)) for i in restoring))

            for bot_id, bot in wanted.items():
                if bot_id not in running:
                    running[bot_id] = BotProcess(bot)

        try:
            await asyncio.wait_for(shutdown.wait(), POLL_SECONDS)
        except asyncio.TimeoutError:
            pass

    await asyncio.gather(*(p.stop() for p in running.values()))


async def main() -> None:
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, shutdown.set)
    await supervise(shutdown)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s]: %(message)s")
    # Its once-a-minute-at-most requests are not worth a log line each.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(main())
