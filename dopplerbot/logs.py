"""Where the bot's log files live, and which one is current.

Both containers need to agree on this: the bot writes, the dashboard tails and
serves. Keeping it in one module means the answer cannot drift between them.
"""

from datetime import datetime
from pathlib import Path

from dopplerbot.instances import CURRENT_BOT_ID, log_dir

# Timestamped so a restart never overwrites the previous run's log, and so that
# sorting by name is the same as sorting by time.
_STAMP = "%Y-%m-%d_%H-%M-%S"
_PATTERN = "doppler-*.log"

# Old runs are worth keeping to compare against, but not without a ceiling.
MAX_LOG_FILES = 25


def all_logs(bot_id: str = CURRENT_BOT_ID) -> list[Path]:
    """Every log file of one bot, newest first.

    Not links: plugins can write here, and the dashboard would follow one to a
    file that only the dashboard can read, such as .env.
    """
    return sorted((p for p in log_dir(bot_id).glob(_PATTERN) if not p.is_symlink()), reverse=True)


def current_log(bot_id: str = CURRENT_BOT_ID) -> Path | None:
    """The run that is being written now, or the most recent one."""
    logs = all_logs(bot_id)
    return logs[0] if logs else None


def prune(keep: int = MAX_LOG_FILES) -> list[Path]:
    """Delete all but the newest `keep` logs. Returns what was removed."""
    removed = []
    for path in all_logs()[keep:]:
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            # A log we cannot delete is not worth failing a startup over.
            pass
    return removed


def start_new_log(now: datetime | None = None) -> Path:
    """Open a file for this run and drop the oldest once there are too many."""
    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime(_STAMP)
    path = directory / f"doppler-{stamp}.log"
    # Appending rather than truncating: two starts inside the same second would
    # otherwise lose the first one's lines.
    path.touch(exist_ok=True)
    prune()
    return path
