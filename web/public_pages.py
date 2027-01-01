"""Plugin pages for people who are not signed in: what keeps them harmless.

The routes are in app.py, and whether a page is on is decided by the bot. This is
the rest: how often a page may be loaded, the answers that are kept so that the
bot is not asked for every visitor, and the HTML around the plugin's own.
"""

import html as html_lib
import ipaddress
import json
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass

from starlette.requests import Request

# Requests a minute for one visitor. Opening a page takes one, plus one for each
# thing it reads.
VISITOR_LIMIT = 120
# Requests a minute that reach a bot, whoever they are from. Answers that are kept
# do not count, so a busy page does not run into this.
BOT_LIMIT = 300

# How long an answer is used again, and how long it may still be shown when the bot
# has had too many requests.
FRESH_SECONDS = 15
STALE_SECONDS = 300
MAX_KEPT = 300
MAX_KEPT_BYTES = 256 * 1024

# The page is the plugin's code on the dashboard's own address. The sandbox takes
# that address away from it: even opened by a signed-in owner it can neither read
# the session nor use the dashboard. It is on every answer, because data can be
# opened as a page too.
HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # They have members' names in them, which nobody agreed to have searched.
    "X-Robots-Tag": "noindex, nofollow",
}
PAGE_HEADERS = {
    **HEADERS,
    "Content-Security-Policy": "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox",
}
DATA_HEADERS = {
    **HEADERS,
    "Content-Security-Policy": "sandbox; default-src 'none'",
    # A sandboxed page has no address of its own, so to the browser this is
    # another site's data. It is public, and asked for without cookies.
    "Access-Control-Allow-Origin": "*",
}


@dataclass(frozen=True)
class Answer:
    status: int
    content: bytes
    media_type: str


class Limiter:
    """Counts requests by whom they are from, starting over every minute."""

    def __init__(self):
        self._minute = 0
        self._counts: Counter = Counter()

    def allow(self, key, limit: int) -> bool:
        minute = int(time.time() // 60)
        if minute != self._minute:
            self._minute = minute
            self._counts.clear()
        self._counts[key] += 1
        return self._counts[key] <= limit


class Kept:
    """The latest answers, by bot and address."""

    def __init__(self):
        self._answers: OrderedDict[tuple, tuple[float, Answer]] = OrderedDict()

    def get(self, key: tuple, max_age: float) -> Answer | None:
        at, answer = self._answers.get(key, (0.0, None))
        return answer if answer and time.time() - at < max_age else None

    def put(self, key: tuple, answer: Answer) -> None:
        if len(answer.content) > MAX_KEPT_BYTES:
            return
        self._answers[key] = (time.time(), answer)
        self._answers.move_to_end(key)
        while len(self._answers) > MAX_KEPT:
            self._answers.popitem(last=False)

    def forget(self, bot_id: str) -> None:
        for key in [key for key in self._answers if key[0] == bot_id]:
            del self._answers[key]


def visitor(request: Request) -> str:
    """Whom a request counts for.

    Behind a reverse proxy every request comes from the proxy, which adds the real
    address to the end of X-Forwarded-For. That is only believed from a private
    address. Someone who gets around it still meets BOT_LIMIT.
    """
    raw = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(raw)
        forwarded = request.headers.get("x-forwarded-for", "").rpartition(",")[2].strip()
        if address.is_private and forwarded:
            address = ipaddress.ip_address(forwarded)
    except ValueError:
        return raw
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        # One home gets a whole /64, so a single address means nothing.
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


_SHIM = """<script>
(function () {
    const about = %s;
    window.doppler = {
        isPublic: true,
        // Reads one of the plugin's public endpoints. There is nothing else to call.
        call: async function (method, path) {
            if (String(method).toUpperCase() !== 'GET') throw new Error('A public page can only read.');
            if (typeof path !== 'string' || !path.startsWith('/') || path.includes('..')) throw new Error('Invalid path');
            let res;
            try {
                res = await fetch(about.data + path);
            } catch (e) {
                throw new Error('Could not reach the server.');
            }
            const data = await res.json().catch(function () { return {}; });
            if (!res.ok) throw new Error(data.detail || data.message || 'HTTP ' + res.status);
            return data;
        },
        bot: async function () { return about.bot; },
        server: async function () {
            if (!about.server) throw new Error('The bot is not connected to a server yet.');
            return about.server;
        },
        user: async function () { return null; }
    };
})();
</script>"""


def build(page: dict, bot: dict, data_url: str, static_url) -> str:
    """The plugin's page with window.doppler, and the shared styles if it wants them."""
    # In a script, "</script>" and "<!--" end or change it wherever they are.
    about = json.dumps({"data": data_url, "bot": bot, "server": page["server"]}).replace("<", "\\u003c")
    head = [
        # First of all, or browsers fall back to how they drew pages in 1998. The
        # page's own doctype and <html> tag come too late to matter, or are merged.
        "<!DOCTYPE html>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        _SHIM % about,
    ]
    if "<title" not in page["html"].lower():
        head.append(f"<title>{html_lib.escape(page['title'])}</title>")
    if page["ui"]:
        head += [
            f'<link rel="stylesheet" href="{static_url("plugin-ui.css")}">',
            f'<link rel="stylesheet" href="{static_url("feedback.css")}">',
            # In the dashboard the page fills a pane; here it has the whole window.
            "<style>@layer doppler { body { max-width: 1000px; margin: 0 auto; } }</style>",
            f'<script src="{static_url("feedback.js")}"></script>',
            "<script>window.doppler.ui = DopplerUI;</script>",
        ]
    return "\n".join(head) + "\n" + page["html"]


def message(text: str) -> str:
    """A page that only says something, for when there is nothing else to show."""
    return f"""<!DOCTYPE html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_lib.escape(text)}</title>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#1e1f22;color:#dbdee1;font:16px/1.5 system-ui,sans-serif">
<p style="padding:24px;text-align:center">{html_lib.escape(text)}</p></body></html>"""
