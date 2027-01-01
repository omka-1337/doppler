"""Who may ask the broker for what.

Plugin code runs in the bot, so a request from the bot's container may come from
a plugin. The bot gets the few things it needs. Everything else, such as trusting
a source or installing from one, takes a token that only the dashboard can read:
it is in a volume that the bot does not have.
"""

import hmac
import logging
import secrets
from pathlib import Path

from aiohttp import web

log = logging.getLogger("broker.access")

TOKEN_FILE = Path("/access/token")
HEADER = "X-Doppler-Dashboard"

# Adding one here gives it to every plugin.
OPEN_TO_THE_BOT = {
    ("GET", "/health"),
    ("GET", "/providers"),
    ("POST", "/ai/complete"),
    ("POST", "/services/start"),
    ("POST", "/services/stop"),
    ("POST", "/services/stop-bot"),
}


def create_token() -> str:
    """A new one on every start. The dashboard reads the file for each request."""
    token = secrets.token_urlsafe(32)
    staging = TOKEN_FILE.with_suffix(".tmp")
    staging.write_text(token, encoding="utf-8")
    staging.chmod(0o600)
    staging.replace(TOKEN_FILE)
    return token


def only_dashboard(token: str):
    @web.middleware
    async def check(request, handler):
        offered = request.headers.get(HEADER, "")
        if (request.method, request.path) not in OPEN_TO_THE_BOT and not hmac.compare_digest(
                offered.encode(errors="replace"), token.encode()):
            log.warning("Refused %s %s from %s: only the dashboard may do this.",
                        request.method, request.path, request.remote)
            return web.json_response(
                {"status": "error", "message": "Only the dashboard may do this."}, status=403)
        return await handler(request)
    return check
