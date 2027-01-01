import asyncio
import importlib.metadata
import json
import logging
import os
import platform
import re
import secrets
from contextlib import asynccontextmanager
import tempfile
import time
import httpx
import psutil
from dataclasses import asdict
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

from pathlib import Path
from typing import Annotated, Callable
from dotenv import load_dotenv
from utils.env_editor import update_env_file
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect, WebSocketException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
import markdown
from starlette.background import BackgroundTask
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import HTTPConnection
from pydantic import BaseModel
from utils.i18n import get_translations
from web import discord_profile, public_pages

from dopplerbot import __version__ as DOPPLER_VERSION
from dopplerbot import backup, history, instances, staff
from dopplerbot.database import close_db, get_settings, get_settings_by_category, set_settings
from dopplerbot.instances import MAIN_BOT, MAIN_BOT_ID, BotInstance
from dopplerbot.plugins.api import GUILD_HEADER
from dopplerbot.plugins.images import MAX_BODY_BYTES
from dopplerbot.plugins.manifest import CURRENT_API_VERSION, PluginManifest, PluginManifestError, load_manifest
from dopplerbot.staff import FULL_ACCESS, MANAGER, MODERATOR, OWNER, USER_HEADER, Access, DashboardUser
from dopplerbot import logs as bot_logs
from discord import __version__ as discord_version

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = Path(__file__).resolve().parent

env_path = BASE_DIR / ".env"
load_dotenv(dotenv_path=env_path, override=True)

TOKEN = os.getenv("DISCORD_BOT_TOKEN")

# Persisted once on first run so sessions survive restarts, instead of everyone
# getting logged out whenever the container restarts.
SESSION_SECRET_KEY = os.getenv("SESSION_SECRET_KEY", "")
if not SESSION_SECRET_KEY:
    SESSION_SECRET_KEY = secrets.token_hex(32)
    update_env_file("SESSION_SECRET_KEY", SESSION_SECRET_KEY)
    os.environ["SESSION_SECRET_KEY"] = SESSION_SECRET_KEY

# ---------------------------------------------------------------------

# WHO MAY DO WHAT
# Every route is for owners only unless it says otherwise with one of these, so
# one that is added without a thought about staff is closed to them.

def allows(role: str):
    """Open a route to this role and the ones above it."""
    def mark(endpoint):
        endpoint.allows = role
        return endpoint
    return mark


def anyone(endpoint):
    """Open a route to people who have no access, or are not signed in."""
    endpoint.allows = None
    return endpoint


async def authorize(connection: HTTPConnection) -> Access | None:
    needed = getattr(connection.scope.get("endpoint"), "allows", OWNER)
    if needed is None:
        return None

    access = await access_of(connection)
    if access is not None and access.at_least(needed):
        return access

    if connection.scope["type"] == "websocket":
        raise WebSocketException(code=4401 if access is None else 4403)
    # Without any access AuthMiddleware has already answered.
    if _is_api_path(connection.url.path):
        raise HTTPException(status_code=403, detail="Your role does not allow this.")
    raise HTTPException(status_code=303, headers={"Location": "/"})


CurrentAccess = Annotated[Access, Depends(authorize)]

@asynccontextmanager
async def lifespan(_app):
    try:
        # Remembered from the start, not from whenever the first visitor comes.
        await is_login_configured()
    except Exception:
        logging.exception("Could not check whether logging in is required.")
    yield


app = FastAPI(title="Bot Dashboard", dependencies=[Depends(authorize)], lifespan=lifespan)

# ---------------------------------------------------------------------

# WHICH BOT A REQUEST IS ABOUT
# Everything that concerns one bot is on this router, which is mounted twice at
# the end of this file: under /bots/<id>, and without a prefix for the main bot,
# which is where all of it was before there could be more than one.
bot_router = APIRouter()


async def current_bot(connection: HTTPConnection, access: CurrentAccess) -> BotInstance:
    bot_id = connection.path_params.get("bot_id", MAIN_BOT_ID)
    if not access.may_use_bot(bot_id):
        raise HTTPException(status_code=404, detail="No such bot.")
    try:
        bot = instances.find(bot_id)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # The main bot does not need the file to be readable.
        if bot_id != MAIN_BOT_ID:
            raise
        return MAIN_BOT
    if bot is None:
        raise HTTPException(status_code=404, detail="No such bot.")
    return bot


CurrentBot = Annotated[BotInstance, Depends(current_bot)]

# ACTIVITY HISTORY
# Every route that changes something takes a `record: Record` and calls it once
# the change is made: record("Restarted the bot", bot=bot). tests/test_history.py
# fails for one that does not. Never pass it a value that could be a secret.

def recorder(request: Request, access: CurrentAccess):
    person = signed_in_person(request)
    role = access.role if person and access else ""

    def record(text: str, details: list[str] = (), bot: BotInstance | None = None, repetitive: bool = False):
        history.add(person, role, text, details, repetitive=repetitive,
                    bot_id=bot.id if bot else "", bot_name=bot.name if bot else "")
    return record


Record = Annotated[Callable[..., None], Depends(recorder)]

# Every bot runs in the one bot container, each on its own port.
BOT_HOST = os.getenv("BOT_HOST", "doppler_discord_bot")


def bot_api(bot: BotInstance) -> str:
    return f"http://{BOT_HOST}:{bot.port}"


async def bot_token(bot: BotInstance) -> str:
    # The main bot's is read from the environment at call time, not from the
    # import-time constant: on a fresh install this process starts without one,
    # and the token entered during setup would otherwise stay invisible until a
    # restart.
    if bot.is_main:
        return os.getenv("DISCORD_BOT_TOKEN", "")
    return await get_settings("discord_bot_token", "", category="Main", bot_id=bot.id) or ""



# Primes psutil's internal sample so the first /api/stats call already has a
# meaningful (non-blocking) delta to compare against.
psutil.cpu_percent()

app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")


def static_url(name: str) -> str:
    """A static file's address, which changes whenever the file does.

    Without that a browser may pair a new page with the scripts it kept from
    before an update.
    """
    try:
        version = int((WEB_DIR / "static" / name).stat().st_mtime)
    except OSError:
        version = 0
    return f"/static/{name}?v={version}"


templates.env.globals["static_url"] = static_url

# ---------------------------------------------------------------------

# DASHBOARD LOGIN (Discord OAuth2)
DISCORD_OAUTH_AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
DISCORD_OAUTH_TOKEN_URL = "https://discord.com/api/oauth2/token"
DISCORD_API_BASE = "https://discord.com/api/v10"
DISCORD_DEVELOPER_PORTAL_URL = "https://discord.com/developers/applications"

# In-memory CSRF state store: state -> expiry timestamp and the browser it was
# made for, so that nobody can be signed in through a link someone else started.
# Short-lived by design; losing it on a restart just means an in-flight login
# needs retrying.
_pending_login_states: dict[str, tuple[float, str]] = {}
LOGIN_STATE_TTL_SECONDS = 600

# Paths reachable without being logged in.
PUBLIC_PATHS = {"/auth/login", "/auth/callback", "/auth/logout", "/auth/access", "/auth/request"}
PUBLIC_PREFIXES = ("/static/", "/public/")
# Reachable without a session only while setup is unfinished — there is no
# token to log in with yet. Once it is done these fall back under the login
# check like everything else, so they cannot be used to overwrite the token.
SETUP_PREFIXES = ("/setup", "/api/setup/")

# The OAuth2 "Client ID" is the bot application's own ID, so it's looked up from
# Discord with the bot token already on hand rather than asking anyone to copy it.
# Cached because it never changes for a given bot. The Client Secret has no such
# lookup — Discord never exposes it to a bot-token-authenticated request — which
# is why that one value still has to be entered by hand.
_cached_client_id: str | None = None


async def get_discord_client_id() -> str | None:
    global _cached_client_id
    if _cached_client_id:
        return _cached_client_id

    token = os.getenv("DISCORD_BOT_TOKEN", "")
    if not token:
        return None

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{DISCORD_API_BASE}/oauth2/applications/@me",
                headers={"Authorization": f"Bot {token}"},
                timeout=10.0,
            )
            response.raise_for_status()
            _cached_client_id = response.json().get("id")
    except Exception as e:
        print(f"Failed to auto-detect the Discord Client ID: {e}")
        return None

    return _cached_client_id


# Until both of these exist the dashboard has nothing to authenticate against,
# so every request is sent to the first-run setup page. Requiring the client
# secret here — not just the token — is what makes login mandatory rather than
# optional: there is no path to a working dashboard that skips it.
def is_setup_complete() -> bool:
    return bool(os.getenv("DISCORD_BOT_TOKEN") and os.getenv("DISCORD_CLIENT_SECRET"))


# Login turns itself on — no separate switch — the moment everything it needs
# exists: a bot token, a locked home guild (so there's something to check
# ownership/Administrator against), and a Client Secret. Until then the
# dashboard stays open, so a fresh install can never lock itself out of the
# very settings page that configures this.
#
# It never opens again after that. The home guild is in the bot's database, where
# a plugin could clear it, so .env, which plugins cannot reach, remembers.
LOGIN_REQUIRED = "DASHBOARD_LOGIN_REQUIRED"


async def is_login_configured() -> bool:
    if not os.getenv("DISCORD_BOT_TOKEN") or not os.getenv("DISCORD_CLIENT_SECRET"):
        return False
    if os.getenv(LOGIN_REQUIRED):
        return True
    if not await get_settings("home_guild_id", ""):
        return False
    update_env_file(LOGIN_REQUIRED, "1")
    os.environ[LOGIN_REQUIRED] = "1"
    return True


# Whether Discord says that someone owns or administers the main server: what the
# bot answered last, and when it was asked.
_ADMIN_TTL = 60.0
_admin_cache: dict[str, tuple[float, bool]] = {}


async def ask_if_admin(user_id: str) -> bool | None:
    """None when neither the bot nor Discord can tell."""
    answer = await _ask_bot_if_admin(user_id)
    # An owner has to get in most of all while the bot is stopped or broken.
    return await _ask_discord_if_admin(user_id) if answer is None else answer


ADMINISTRATOR = 1 << 3


async def _ask_discord_if_admin(user_id: str) -> bool | None:
    """The bot's own check, see handle_check_admin() there, without the bot."""
    guild_id = await get_settings("home_guild_id", "") or ""
    token = await bot_token(MAIN_BOT)
    if not token or not guild_id.isdecimal() or not user_id.isdecimal():
        return None

    try:
        async with httpx.AsyncClient(headers={"Authorization": f"Bot {token}"}, timeout=10.0) as client:
            guild, member = await asyncio.gather(
                client.get(f"{DISCORD_API_BASE}/guilds/{guild_id}"),
                client.get(f"{DISCORD_API_BASE}/guilds/{guild_id}/members/{user_id}"),
            )
        if guild.status_code != 200:
            return None
        if member.status_code == 404:
            return False
        if member.status_code != 200:
            return None
        guild, member = guild.json(), member.json()
        # The role everyone has carries the server's own id.
        held = {guild_id, *member["roles"]}
        return guild["owner_id"] == user_id or any(
            int(role["permissions"]) & ADMINISTRATOR for role in guild["roles"] if role["id"] in held
        )
    except Exception as e:
        logging.warning("Could not ask Discord about dashboard access: %s", e)
        return None


async def _ask_bot_if_admin(user_id: str) -> bool | None:
    """None when it cannot tell, because it is down or not connected yet."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{bot_api(MAIN_BOT)}/internal/check-admin", json={"user_id": user_id}, timeout=5.0
            )
        if response.status_code != 200:
            return None
        answer = response.json()
    except Exception as e:
        logging.warning("Could not ask the bot about dashboard access: %s", e)
        return None
    return answer.get("authorized", False) if answer.get("known", True) else None


async def _still_admin(user_id: str) -> bool:
    """Whether someone who signed in as an owner still is one.

    Asked again every minute. While the bot cannot tell, the last answer holds:
    an owner has to get in most of all when the bot is down.
    """
    asked_at, value = _admin_cache.get(user_id, (0.0, True))
    if time.time() - asked_at < _ADMIN_TTL:
        return value
    answer = await ask_if_admin(user_id)
    value = value if answer is None else answer
    _admin_cache[user_id] = (time.time(), value)
    return value


async def access_of(connection: HTTPConnection) -> Access | None:
    """What the person behind a request may do; None if that is nothing."""
    if hasattr(connection.state, "access"):
        return connection.state.access

    session = connection.session
    user_id = session.get("user_id", "")
    if not await is_login_configured():
        access = FULL_ACCESS
    elif session.get("authorized") and await _still_admin(user_id):
        access = FULL_ACCESS
    else:
        session.pop("authorized", None)
        access = staff.access_for(user_id) if user_id else None
    connection.state.access = access
    return access


def _is_api_path(path: str) -> bool:
    # /bots/<id>/api/... is an API path like any other, and is answered as one.
    return re.sub(r"^/bots/[^/]+", "", path).startswith(("/api/", "/ws/"))


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        is_api = _is_api_path(path)

        if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
            return await call_next(request)

        if not is_setup_complete():
            if path.startswith(SETUP_PREFIXES):
                return await call_next(request)
            if is_api:
                return JSONResponse({"detail": "Setup required"}, status_code=503)
            return RedirectResponse("/setup")

        if await access_of(request) is None:
            if is_api:
                return JSONResponse({"detail": "Not authenticated"}, status_code=401)
            return RedirectResponse("/auth/login")

        return await call_next(request)


app.add_middleware(AuthMiddleware)
# Added last so it wraps AuthMiddleware and runs first, making request.session
# available by the time AuthMiddleware checks it.
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET_KEY, same_site="lax")

# ---------------------------------------------------------------------

# Identities come from Discord, and every dashboard render used to ask again.
# That is two API calls per page view, so a burst of renders can be rate limited
# -- and the old code answered a failure with a blank name and no avatar, which
# looks exactly like something being broken. Cached, and a failed refresh keeps
# serving the last good answer rather than throwing it away.
_IDENTITY_TTL = 600.0
_identity_cache: dict[str, tuple[float, object]] = {}

_UNKNOWN_BOT = {"username": "Discord Bot", "global_name": "Discord Bot", "avatar_url": None}


def _cached(key: str):
    entry = _identity_cache.get(key)
    if entry is None:
        return None, False
    stored_at, value = entry
    return value, (time.time() - stored_at) < _IDENTITY_TTL


def _remember(key: str, value):
    _identity_cache[key] = (time.time(), value)
    return value


def _avatar_url(user_id, avatar_hash) -> str | None:
    return f"https://cdn.discordapp.com/avatars/{user_id}/{avatar_hash}.png" if avatar_hash else None


async def _discord_user(path: str, bot: BotInstance = MAIN_BOT) -> dict | None:
    token = await bot_token(bot)
    if not token:
        return None
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{DISCORD_API_BASE}{path}",
                headers={"Authorization": f"Bot {token}"},
                timeout=10.0,
            )
    except Exception as e:
        logging.warning("Discord lookup %s failed: %s", path, e)
        return None

    if response.status_code != 200:
        # 429 is the one that matters here, and it is temporary by definition.
        logging.warning("Discord lookup %s returned %s", path, response.status_code)
        return None
    return response.json()


async def get_user_avatar(user_id: str) -> str | None:
    """The logged-in account's avatar, looked up with the bot token."""
    if not user_id:
        return None

    key = f"user:{user_id}"
    value, fresh = _cached(key)
    if fresh:
        return value

    data = await _discord_user(f"/users/{user_id}")
    if data is None:
        # Stale beats blank: an avatar from ten minutes ago is still right.
        return value

    return _remember(key, _avatar_url(user_id, data.get("avatar")))


async def get_bot_info(bot: BotInstance = MAIN_BOT) -> dict:
    unknown = {**_UNKNOWN_BOT, "username": bot.name, "global_name": bot.name} if bot.name else dict(_UNKNOWN_BOT)
    if not await bot_token(bot):
        return unknown

    key = f"bot:{bot.id}"
    value, fresh = _cached(key)
    if fresh:
        return dict(value)

    data = await _discord_user("/users/@me", bot)
    if data is None:
        return dict(value) if value else unknown

    return dict(_remember_bot(bot, data))


def _remember_bot(bot: BotInstance, user: dict) -> dict:
    return _remember(f"bot:{bot.id}", {
        "username": user.get("username", "Discord Bot"),
        "global_name": user.get("global_name") or user.get("username"),
        "avatar_url": _avatar_url(user.get("id"), user.get("avatar")),
    })


def forget_identities() -> None:
    """Drop the cache, so a new token is reflected at once."""
    _identity_cache.clear()


# ---------------------------------------------------------------------

def signed_in_person(connection: HTTPConnection) -> dict | None:
    """The id and name of whoever is behind a request; None before login is set up."""
    user_id = connection.session.get("user_id", "")
    return {"id": user_id, "name": connection.session.get("username", "")} if user_id else None


async def _signed_in(request: Request) -> dict:
    """Who is logged in, for the menu in the corner of every page."""
    return {
        "role": (await access_of(request)).role,
        "logged_in_id": request.session.get("user_id", ""),
        "logged_in_username": request.session.get("username", ""),
        "logged_in_avatar": await get_user_avatar(request.session.get("user_id", "")),
    }


@app.get("/bots/{bot_id}", response_class=HTMLResponse)
@allows(MODERATOR)
async def get_dashboard(request: Request, bot: CurrentBot, access: CurrentAccess):
    bot_info = await get_bot_info(bot)

    # Both hold keys, and the page only has a place for them when it is the owner's.
    settings_main = await get_settings_by_category("Main", bot_id=bot.id) if access.is_owner else {}
    settings_modules = await get_settings_by_category("Modules", bot_id=bot.id) if access.is_owner else {}

    t = get_translations("en")

    return templates.TemplateResponse(
        request=request, 
        name="dashboard.html", 
        context={
            "t": t,
            "bot": bot_info,
            "bot_id": bot.id,
            "is_main": bot.is_main,
            "settings_main": settings_main,
            "settings_modules": settings_modules,
            "discord_token": await bot_token(bot) if access.is_owner else "",
            "discord_client_secret": os.getenv("DISCORD_CLIENT_SECRET", "") if access.is_owner and bot.is_main else "",
            **await _signed_in(request),
        }
    )


# ---------------------------------------------------------------------

# HOME PAGE
# Every bot this install runs, and where new ones are added. The supervisor in
# the bot container follows the registry, so nothing here starts a process.

class AddBotPayload(BaseModel):
    token: str


class BotEnabledPayload(BaseModel):
    enabled: bool


@app.get("/", response_class=HTMLResponse)
@allows(MODERATOR)
async def get_home(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="home.html",
        context={
            "t": get_translations("en"),
            "version": DOPPLER_VERSION,
            "portal_url": DISCORD_DEVELOPER_PORTAL_URL,
            **await _signed_in(request),
        },
    )


@app.get("/api/bots")
@allows(MODERATOR)
async def list_bots(access: CurrentAccess):
    async def describe(bot: BotInstance) -> dict:
        info, stats = await asyncio.gather(
            get_bot_info(bot), _bot_stats(bot) if bot.enabled else asyncio.sleep(0)
        )
        stats = stats or {}
        # The internal API is up before Discord is, and latency is only known
        # once the gateway has answered.
        online = bool(stats.get("connected")) and stats.get("latency_ms") is not None
        guild_count = stats.get("guild_count", 0)
        client_id = await get_discord_client_id() if bot.is_main else bot.id
        return {
            "id": bot.id,
            "is_main": bot.is_main,
            "name": info["global_name"],
            "username": info["username"],
            "avatar_url": info["avatar_url"],
            "status": "stopped" if not bot.enabled else "online" if online else "offline",
            "server": _server_names(stats),
            "plugins_running": stats.get("plugins_running"),
            "latency_ms": stats.get("latency_ms"),
            "invite_url": _invite_url(client_id) if access.is_owner and online and not guild_count else None,
        }

    listed = [bot for bot in instances.load_all() if access.may_use_bot(bot.id)]
    answer = {"bots": await asyncio.gather(*map(describe, listed))}
    if access.is_owner:
        answer["waiting"] = sum(m.status == staff.PENDING for m in staff.load()[1])
    return JSONResponse(answer)


@app.post("/api/bots")
async def add_bot(payload: AddBotPayload, record: Record):
    token = payload.token.strip()
    check = await _verify_bot_token(token)
    if not check["valid"]:
        raise HTTPException(status_code=400, detail=check["message"])

    bot_id = check["client_id"]
    if not instances.is_valid_id(bot_id):
        raise HTTPException(status_code=502, detail="Discord returned an unexpected application id.")

    main_client_id = await get_discord_client_id()
    if not main_client_id:
        raise HTTPException(status_code=503, detail="Could not look up the main bot with Discord. Try again.")
    if bot_id == main_client_id or instances.find(bot_id):
        raise HTTPException(status_code=409, detail="This bot has already been added.")

    name = check["bot_username"] or check["application"] or "Discord Bot"
    # Token first: the supervisor starts the bot as soon as it is listed.
    await set_settings("discord_bot_token", token, "Main", bot_id=bot_id)
    try:
        instances.add(bot_id, name)
    except ValueError as e:  # added by another request in the meantime
        raise HTTPException(status_code=409, detail=str(e)) from e
    _identity_cache.pop(f"bot:{bot_id}", None)
    record("Added the bot", bot=BotInstance(bot_id, name))

    return JSONResponse({
        "id": bot_id,
        "name": name,
        "invite_url": _invite_url(bot_id),
        "missing_intents": check["missing_intents"],
    })


@app.post("/api/bots/{bot_id}/enabled")
async def set_bot_enabled(bot: CurrentBot, payload: BotEnabledPayload, record: Record):
    instances.update(bot.id, enabled=payload.enabled)
    record("Started the bot" if payload.enabled else "Stopped the bot", bot=bot)
    return JSONResponse({"status": "ok"})


@app.post("/api/bots/{bot_id}/restart")
async def restart_bot(bot: CurrentBot, record: Record):
    instances.update(bot.id, restart=True)
    record("Restarted the bot", bot=bot)
    return JSONResponse({"status": "ok"})


@app.delete("/api/bots/{bot_id}")
async def remove_bot(bot: CurrentBot, record: Record):
    """Stop a bot and forget its token. Its settings stay on disk."""
    if bot.is_main:
        # Who may log in depends on its server.
        raise HTTPException(status_code=400, detail="The main bot cannot be removed.")
    instances.remove(bot.id)
    record("Removed the bot", bot=bot)
    await set_settings("discord_bot_token", "", "Main", bot_id=bot.id)
    await asyncio.to_thread(backup.forget_requests, bot.id)
    await close_db(bot.id)
    _identity_cache.pop(f"bot:{bot.id}", None)
    return JSONResponse({"status": "ok"})


# ---------------------------------------------------------------------

# STAFF
# Who has signed up, and what an owner lets them do. See dopplerbot/staff.py.

class SignupOpenPayload(BaseModel):
    open: bool


class StaffAccessPayload(BaseModel):
    role: str
    bots: list[str]
    plugins: list[str] = []


def _staff_call(function, *args) -> JSONResponse:
    try:
        function(*args)
    except staff.StaffError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except KeyError as e:
        raise HTTPException(status_code=404, detail="This person is no longer on the list.") from e
    return JSONResponse({"status": "ok"})


def _staff_name(user_id: str) -> str:
    member = staff.find(user_id)
    return member.name if member else user_id


def _plugins_with_pages() -> list[dict]:
    """Read from the installed files, so it does not take a running bot."""
    found = []
    for manifest_file in sorted((BASE_DIR / "plugins").glob("*/plugin.json")):
        try:
            manifest = load_manifest(manifest_file.parent)
        except PluginManifestError:
            continue
        if manifest.page:
            found.append({"id": manifest.id, "name": manifest.page.title, "icon": manifest.page.icon})
    return found


@app.get("/staff", response_class=HTMLResponse)
async def staff_page(request: Request):
    return templates.TemplateResponse(
        request=request, name="staff.html", context={"t": get_translations("en"), **await _signed_in(request)}
    )


@app.get("/api/staff")
async def list_staff():
    signup_open, members = staff.load()
    bots = instances.load_all()
    infos = await asyncio.gather(*map(get_bot_info, bots))
    return JSONResponse({
        "open": signup_open,
        "members": [asdict(member) for member in members],
        "bots": [{"id": bot.id, "name": info["global_name"]} for bot, info in zip(bots, infos)],
        "plugins": _plugins_with_pages(),
    })


@app.post("/api/staff/open")
async def set_signup_open(payload: SignupOpenPayload, record: Record):
    answer = _staff_call(staff.set_open, payload.open)
    record("Let people ask for access" if payload.open else "Stopped people from asking for access")
    return answer


@app.post("/api/staff/{user_id}")
async def allow_staff(user_id: str, payload: StaffAccessPayload, record: Record):
    is_change = staff.access_for(user_id) is not None
    answer = _staff_call(staff.allow, user_id, payload.role, payload.bots, payload.plugins)

    details = [f"Role: {payload.role}"]
    if payload.role == MODERATOR:
        titles = {plugin["id"]: plugin["name"] for plugin in _plugins_with_pages()}
        details.append("Plugin pages: " + (", ".join(titles.get(p, p) for p in payload.plugins) or "none"))
    bots = {bot.id: bot for bot in instances.load_all()}
    names = [(await get_bot_info(bots[b]))["global_name"] if b in bots else b for b in payload.bots]
    details.append("Bots: " + ", ".join(names))
    name = _staff_name(user_id)
    record(f"Changed what {name} may do" if is_change else f"Gave {name} access", details)
    return answer


@app.post("/api/staff/{user_id}/decline")
async def decline_staff(user_id: str, record: Record):
    answer = _staff_call(staff.decline, user_id)
    record(f"Declined {_staff_name(user_id)}")
    return answer


@app.delete("/api/staff/{user_id}")
async def remove_staff(user_id: str, record: Record):
    member = staff.find(user_id)
    answer = _staff_call(staff.remove, user_id)
    if member:
        record(f"Let {member.name} ask for access again" if member.status == staff.DECLINED
               else f"Took {member.name} off the staff list")
    return answer


# ---------------------------------------------------------------------

# ACTIVITY HISTORY PAGE
HISTORY_PAGE_SIZE = 50


@app.get("/history", response_class=HTMLResponse)
async def history_page(request: Request):
    return templates.TemplateResponse(
        request=request, name="history.html", context={"t": get_translations("en"), **await _signed_in(request)}
    )


@app.get("/api/history")
async def list_history(user: str = "", bot: str = "", search: str = "", after: str = ""):
    """The latest changes, or the ones that come after the entry `after`."""
    entries = await asyncio.to_thread(history.load)

    # Newest first, so the first name seen for someone is their latest one.
    people, bot_names = {}, {}
    for entry in entries:
        if entry["user_id"]:
            people.setdefault(entry["user_id"], entry["user"])
        if entry["bot"]:
            bot_names.setdefault(entry["bot"], entry["bot_name"] or entry["bot"])
    bots = instances.load_all()
    infos = await asyncio.gather(*map(get_bot_info, bots))
    bot_names.update({b.id: info["global_name"] for b, info in zip(bots, infos)})

    words = search.casefold().split()

    def matches(entry: dict) -> bool:
        if (user and entry["user_id"] != user) or (bot and entry["bot"] != bot):
            return False
        text = " ".join([entry["text"], entry["user"], *entry["details"]]).casefold()
        return all(word in text for word in words)

    if after:
        ids = [entry["id"] for entry in entries]
        # One that has gone was the oldest there is, so nothing comes after it.
        entries = entries[ids.index(after) + 1:] if after in ids else []
    found = [entry for entry in entries if matches(entry)]
    return JSONResponse({
        "entries": [{**entry, "bot_name": bot_names.get(entry["bot"], "")} for entry in found[:HISTORY_PAGE_SIZE]],
        "more": len(found) > HISTORY_PAGE_SIZE,
        "people": [{"id": i, "name": name} for i, name in sorted(people.items(), key=lambda p: p[1].casefold())],
        "bots": [{"id": i, "name": name} for i, name in bot_names.items()],
    })


# ---------------------------------------------------------------------

# FIRST-RUN SETUP
# Both values are verified against Discord before they can be saved, so a typo
# cannot leave the install in a state where the dashboard is unreachable and the
# bot will not start.

# The privileged intents the bot asks Discord for. Without them Discord closes
# the connection, so a bot that lacks one never comes online. Each has two flag
# bits: one for verified applications, one for those in fewer than 100 servers.
_REQUIRED_INTENTS = (
    ("Server Members Intent", (1 << 14) | (1 << 15)),
    ("Message Content Intent", (1 << 18) | (1 << 19)),
)


def _missing_intents(flags) -> list[str]:
    if not isinstance(flags, int):
        return []
    return [name for name, bits in _REQUIRED_INTENTS if not flags & bits]


async def _verify_bot_token(token: str) -> dict:
    """Ask Discord who this token belongs to. Also yields the client id."""
    if not token.strip():
        return {"valid": False, "message": "Enter a bot token."}

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{DISCORD_API_BASE}/oauth2/applications/@me",
                headers={"Authorization": f"Bot {token.strip()}"},
                timeout=10.0,
            )
    except Exception as e:
        return {"valid": False, "message": f"Could not reach Discord: {e}"}

    if response.status_code == 401:
        return {"valid": False, "message": "Discord rejected this token."}
    if response.status_code != 200:
        return {"valid": False, "message": f"Discord returned HTTP {response.status_code}."}

    app_info = response.json()
    bot_user = app_info.get("bot") or {}
    return {
        "valid": True,
        "client_id": app_info.get("id"),
        "application": app_info.get("name", ""),
        "bot_username": bot_user.get("username", ""),
        "missing_intents": _missing_intents(app_info.get("flags")),
    }


async def _verify_client_secret(client_id: str, secret: str) -> dict:
    """Verify the secret by actually using it.

    A client-credentials grant is the only way to tell a correct secret from a
    plausible-looking one: Discord will not confirm it any other way, and a
    wrong secret would otherwise only surface as a failed login later.
    """
    if not secret.strip():
        return {"valid": False, "message": "Enter the client secret."}

    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{DISCORD_API_BASE}/oauth2/token",
                data={"grant_type": "client_credentials", "scope": "identify"},
                auth=(client_id, secret.strip()),
                timeout=10.0,
            )
    except Exception as e:
        return {"valid": False, "message": f"Could not reach Discord: {e}"}

    if response.status_code == 200:
        return {"valid": True}
    if response.status_code in (400, 401):
        return {"valid": False, "message": "Discord rejected this client secret."}
    return {"valid": False, "message": f"Discord returned HTTP {response.status_code}."}


class SetupTokenPayload(BaseModel):
    token: str


class SetupSecretPayload(BaseModel):
    token: str
    client_secret: str


@app.get("/setup", response_class=HTMLResponse)
async def setup_page(request: Request):
    if is_setup_complete():
        return RedirectResponse("/")

    return templates.TemplateResponse(
        request=request,
        name="setup.html",
        context={
            "version": DOPPLER_VERSION,
            "redirect_uri": f"{str(request.base_url).rstrip('/')}/auth/callback",
            "portal_url": DISCORD_DEVELOPER_PORTAL_URL,
        },
    )


@app.post("/api/setup/validate-token")
async def setup_validate_token(payload: SetupTokenPayload):
    return JSONResponse(await _verify_bot_token(payload.token))


@app.post("/api/setup/validate-secret")
async def setup_validate_secret(payload: SetupSecretPayload):
    token_check = await _verify_bot_token(payload.token)
    if not token_check["valid"]:
        return JSONResponse({"valid": False, "message": "Check the bot token first."})

    return JSONResponse(await _verify_client_secret(token_check["client_id"], payload.client_secret))


# Permissions the bundled plugins actually need — deliberately not Administrator:
# temporary voice channels, moderation, the verified role, and revoking invites
# during a raid lockdown.
INVITE_PERMISSIONS = 1099796925494


def _invite_url(client_id: str | None) -> str | None:
    if not client_id:
        return None
    return (
        f"{DISCORD_OAUTH_AUTHORIZE_URL}?client_id={client_id}"
        f"&scope=bot+applications.commands&permissions={INVITE_PERMISSIONS}"
    )


def _server_names(stats: dict) -> str | None:
    """The main server, and how many there are besides it."""
    name, count = stats.get("guild_name"), stats.get("guild_count", 0)
    if name and count > 1:
        return f"{name} and {count - 1} more"
    return name or (f"{count} server{'s' if count > 1 else ''}" if count else None)


async def _bot_stats(bot: BotInstance) -> dict | None:
    """What the bot says about itself, or None while it is not answering."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{bot_api(bot)}/internal/stats", timeout=3.0)
        return response.json() if response.status_code == 200 else None
    except Exception:
        return None


@app.get("/api/setup/status")
async def setup_status():
    """Whether the bot is up yet, and whether it has joined a server.

    The setup page waits on this instead of jumping straight to login: the bot
    container needs a moment to start, and login cannot authorise anyone until
    the bot is actually in a guild to check ownership against.
    """
    client_id = await get_discord_client_id()
    # Nothing yet just means it is not up; the page keeps waiting.
    stats = await _bot_stats(MAIN_BOT) or {}
    online = bool(stats.get("connected"))
    guilds = stats.get("guild_count", 0)
    invite_url = _invite_url(client_id)

    return JSONResponse({"bot_online": online, "guild_count": guilds, "invite_url": invite_url})


@app.post("/api/setup/save")
async def setup_save(payload: SetupSecretPayload, record: Record):
    # Re-verified here rather than trusting the browser: the buttons that
    # enabled saving live on the client, and this endpoint is reachable without
    # them.
    token_check = await _verify_bot_token(payload.token)
    if not token_check["valid"]:
        raise HTTPException(status_code=400, detail=token_check.get("message", "Invalid bot token."))

    secret_check = await _verify_client_secret(token_check["client_id"], payload.client_secret)
    if not secret_check["valid"]:
        raise HTTPException(status_code=400, detail=secret_check.get("message", "Invalid client secret."))

    token = payload.token.strip()
    secret = payload.client_secret.strip()

    update_env_file("DISCORD_BOT_TOKEN", token)
    update_env_file("DISCORD_CLIENT_SECRET", secret)
    os.environ["DISCORD_BOT_TOKEN"] = token
    os.environ["DISCORD_CLIENT_SECRET"] = secret
    forget_identities()

    # The bot container is not shown .env, and compose only reads it when the
    # stack comes up — so the token also goes in the database, where the bot
    # looks on its next restart.
    await set_settings("discord_bot_token", token, "Main")

    global _cached_client_id
    _cached_client_id = token_check["client_id"]
    record("Set up the main bot", bot=MAIN_BOT)

    return JSONResponse({
        "status": "ok",
        "bot_username": token_check.get("bot_username", ""),
    })

# ---------------------------------------------------------------------

# PLUGIN API REFERENCE
# Served from the dashboard rather than linked out: it then matches the version
# actually installed, and stays available on a LAN-only deployment.

# What each declared setting type renders as. Built by iterating the enum, so a
# type added to the code and not described here still shows up in the table
# instead of quietly going missing from the docs.
# The reference itself lives in documentation.md at the repo root, so GitHub and
# the dashboard render one text rather than two that drift apart. This route only
# turns it into HTML; the template carries the styling.
DOCS_SOURCE = BASE_DIR / "documentation.md"


@app.get("/docs/plugins", response_class=HTMLResponse)
@allows(MODERATOR)
async def plugin_api_docs(request: Request):
    # toc_depth 2-2 keeps the sidebar to the section headings. Without it every
    # entry nests under the document's single h1, which is not a useful menu.
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "toc", "sane_lists"],
        extension_configs={"toc": {"toc_depth": "2-2"}},
    )
    try:
        body = md.convert(DOCS_SOURCE.read_text(encoding="utf-8"))
    except OSError:
        body = "<p>The reference is missing from this install.</p>"
        md.toc = ""

    return templates.TemplateResponse(
        request=request,
        name="plugin_api.html",
        context={
            "version": DOPPLER_VERSION,
            "api_version": CURRENT_API_VERSION,
            "content": body,
            "toc": md.toc,
        },
    )


# ---------------------------------------------------------------------

# SYSTEM & API KEYS ENDPOINTS
@bot_router.get("/api/settings/system")
async def get_system_settings(bot: CurrentBot):
    if not bot.is_main:
        return {"discord_bot_token": await bot_token(bot)}

    load_dotenv(dotenv_path=env_path, override=True)
    return {
        "discord_bot_token": os.getenv("DISCORD_BOT_TOKEN", ""),
        "discord_client_secret": os.getenv("DISCORD_CLIENT_SECRET", ""),
    }

# ---------------------------------------------------------------------

async def _replace_token(bot: BotInstance, token: str, record: Callable[..., None]) -> dict:
    """Give an added bot a new token for the same Discord application."""
    if token == await bot_token(bot):
        return {"status": "ok"}

    check = await _verify_bot_token(token)
    if not check["valid"]:
        raise HTTPException(status_code=400, detail=check["message"])
    if check["client_id"] != bot.id:
        raise HTTPException(
            status_code=400,
            detail="That token belongs to a different bot. Add it from the home page instead.",
        )

    await set_settings("discord_bot_token", token, "Main", bot_id=bot.id)
    instances.update(bot.id, restart=True)
    forget_identities()
    record("Replaced the bot token", bot=bot)
    return {"status": "restarting"}


# TOKEN & API KEYS SAVE
@bot_router.post("/api/settings/system")
async def save_new_key(
    bot: CurrentBot,
    background_tasks: BackgroundTasks,
    record: Record,
    DISCORD_BOT_TOKEN: str = Form(...),
    DISCORD_CLIENT_SECRET: str = Form(""),
):
    if not bot.is_main:
        return await _replace_token(bot, DISCORD_BOT_TOKEN.strip(), record)

    current_token = os.getenv("DISCORD_BOT_TOKEN", "")
    token_changed = False

    if DISCORD_BOT_TOKEN and not DISCORD_BOT_TOKEN.startswith("****"):
        if DISCORD_BOT_TOKEN != current_token:
            update_env_file("DISCORD_BOT_TOKEN", DISCORD_BOT_TOKEN)
            token_changed = True
            record("Replaced the bot token", bot=bot)

    if DISCORD_CLIENT_SECRET and not DISCORD_CLIENT_SECRET.startswith("****"):
        if DISCORD_CLIENT_SECRET != os.getenv("DISCORD_CLIENT_SECRET", ""):
            record("Replaced the client secret", bot=bot)
        update_env_file("DISCORD_CLIENT_SECRET", DISCORD_CLIENT_SECRET)
        os.environ["DISCORD_CLIENT_SECRET"] = DISCORD_CLIENT_SECRET

    if token_changed:
        background_tasks.add_task(schedule_restart)
        return {"status": "restarting"}

    return {"status": "ok"}

# ---------------------------------------------------------------------

# CATEGORY SETTINGS ENDPOINTS
@bot_router.get("/api/settings/{category}")
async def api_get_settings(bot: CurrentBot, category: str):
    settings = await get_settings_by_category(category, bot_id=bot.id)
    return JSONResponse(settings)

# ---------------------------------------------------------------------

# THE BOT'S PROFILE ON DISCORD
class ProfilePayload(BaseModel):
    # Only what is being changed is sent. Images are data URIs, which is the form
    # Discord takes them in; null removes the one there is.
    username: str | None = None
    description: str | None = None
    avatar: str | None = None
    banner: str | None = None


async def _profile_token(bot: BotInstance) -> str:
    token = await bot_token(bot)
    if not token:
        raise HTTPException(status_code=400, detail="This bot has no token yet. Enter one under API & System.")
    return token


@bot_router.get("/api/profile")
async def get_profile(bot: CurrentBot):
    try:
        user, profile = await discord_profile.read(await _profile_token(bot))
    except discord_profile.DiscordError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    _remember_bot(bot, user)
    return JSONResponse(profile)


@bot_router.post("/api/profile")
async def save_profile(bot: CurrentBot, payload: ProfilePayload, record: Record):
    """Answers with what was saved and, field by field, what Discord refused."""
    token = await _profile_token(bot)
    changes, refused = payload.model_dump(exclude_unset=True), {}

    for field in ("username", "description"):
        if field in changes:
            changes[field] = (changes[field] or "").strip()
    for field in ("avatar", "banner"):
        problem = discord_profile.check_image(changes[field]) if changes.get(field) is not None else None
        if problem:
            refused[field] = problem
            del changes[field]

    user, saved, errors = await discord_profile.save(token, changes)
    if user is not None:
        info = _remember_bot(bot, user)
        # What the home page falls back to while Discord cannot be asked.
        if not bot.is_main:
            instances.update(bot.id, name=info["global_name"])
    done = [field for field in changes if field not in errors]
    if done:
        labels = {"username": "Name", "avatar": "Picture"}
        record("Changed the bot's profile", [labels.get(field, field.capitalize()) for field in done], bot=bot)
    return JSONResponse({"saved": saved, "errors": {**refused, **errors}})

# ---------------------------------------------------------------------

# SAVE SETTINGS
@bot_router.post("/api/save-settings")
async def save_settings(bot: CurrentBot, request: Request, record: Record):
    data = await request.json()
    category = data.get("category", "Main")
    settings = data.get("settings", {})
    current = await get_settings_by_category(category, bot_id=bot.id)

    # The main server's settings are the plugins' ordinary ones, so with several
    # servers a change here would give one server the settings of another.
    if category == "Main" and "home_guild_id" in settings:
        if (current.get("multi_server") == "true"
                and str(settings["home_guild_id"]).strip() != current.get("home_guild_id", "")):
            raise HTTPException(
                status_code=409,
                detail="The main server cannot be changed while the bot may be in several servers.",
            )

    for key, value in settings.items():
        await set_settings(key, str(value), category, bot_id=bot.id)

    # Without the values: some of these are keys.
    changed = [key for key, value in settings.items() if str(value) != str(current.get(key, ""))]
    if changed:
        labels = {"home_guild_id": "Main server"}
        record("Changed the bot's settings",
               [labels.get(key, key.replace("_", " ").capitalize()) for key in changed], bot=bot)

    return JSONResponse({"status": "ok", "message": "Settings saved successfully!"})

# ---------------------------------------------------------------------

# ------------------------------PLUGINS--------------------------------

# The bot process owns the plugin registry -- it is the one that imports the
# code and holds the running instances -- so the dashboard only proxies to it.
# Sources, installs and approvals go to the broker directly, with a token that
# plugins cannot read. It must never be sent to a bot.
BROKER_TOKEN_FILE = Path("/access/token")
BROKER_API = os.getenv("BROKER_URL", "http://doppler_service_broker:8002")


async def _call_bot(bot: BotInstance, method: str, path: str, payload: dict | None = None,
                    timeout: float = 15.0) -> dict:
    """Call the bot's internal API, turning transport errors into HTTP 503."""
    try:
        async with httpx.AsyncClient() as client:
            if method == "GET":
                response = await client.get(f"{bot_api(bot)}{path}", params=payload, timeout=10.0)
            else:
                response = await client.post(f"{bot_api(bot)}{path}", json=payload or {}, timeout=timeout)
    except httpx.TimeoutException as e:
        # Not the same thing as unreachable, and saying so sends people looking
        # in the wrong place. Starting a plugin that needs a sidecar can outlast
        # this, especially the first time, when the image still has to be pulled.
        raise HTTPException(
            status_code=504,
            detail="The bot did not answer in time. It may still be working on it "
                   "— give it a moment and check the plugin list.",
        ) from e
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Bot is not reachable: {e}") from e

    if response.status_code >= 400:
        try:
            detail = response.json().get("message", response.text)
        except Exception:
            detail = response.text
        raise HTTPException(status_code=response.status_code, detail=detail)

    return response.json()


async def _tell_other_bots(origin: BotInstance, path: str, payload: dict) -> None:
    """Pass a change to the shared plugins folder on to every other bot.

    One that is not answering is skipped: it reads the folder when it starts.
    """
    async def tell(bot: BotInstance):
        try:
            await _call_bot(bot, "POST", path, payload, timeout=60.0)
        except HTTPException as e:
            logging.warning("Could not tell bot %s about %s: %s", bot.id, path, e.detail)

    await asyncio.gather(*(
        tell(bot) for bot in instances.load_all() if bot.enabled and bot.id != origin.id
    ))


async def _call_broker(method: str, path: str, payload: dict | None = None, timeout: float = 60.0) -> dict:
    """Talk to the broker directly; see BROKER_API above for why."""
    try:
        # Read every time, because it changes when the broker restarts.
        headers = {"X-Doppler-Dashboard": BROKER_TOKEN_FILE.read_text(encoding="utf-8")}
    except OSError:
        headers = {}  # the broker says no to what needs it
    try:
        async with httpx.AsyncClient(headers=headers) as client:
            if method == "GET":
                response = await client.get(f"{BROKER_API}{path}", timeout=15.0)
            else:
                response = await client.post(f"{BROKER_API}{path}", json=payload or {}, timeout=timeout)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Broker is not reachable: {e}") from e

    if response.status_code >= 400:
        try:
            detail = response.json().get("message", response.text)
        except Exception:
            detail = response.text
        raise HTTPException(status_code=response.status_code, detail=detail)

    return response.json()


class ProviderPayload(BaseModel):
    section: str
    values: dict


@bot_router.get("/api/providers")
async def get_providers():
    """Provider settings and which keys are set. Never the keys themselves."""
    return JSONResponse(await _call_broker("GET", "/providers"))


@bot_router.get("/api/providers/models")
async def get_provider_models(provider: str = ""):
    """What the selected provider currently offers, asked of the provider."""
    path = f"/ai/models?provider={provider}" if provider else "/ai/models"
    return JSONResponse(await _call_broker("GET", path))


@bot_router.post("/api/providers")
async def set_providers(payload: ProviderPayload, record: Record):
    answer = await _call_broker("POST", "/providers", {"section": payload.section, "values": payload.values})
    # The keys go by their name alone; an empty one was left as it is.
    details = [
        f"New {key.replace('_', ' ')}" if key.endswith("_key") else f"{key.replace('_', ' ')}: {value or 'default'}"
        for key, value in payload.values.items() if value or not key.endswith("_key")
    ]
    record("Saved the AI provider, for all bots", [line[:1].upper() + line[1:] for line in details])
    return JSONResponse(answer)


# `guild` is the server a request is about, empty for the main one.
class PluginTogglePayload(BaseModel):
    plugin: str
    enabled: bool
    guild: str = ""


class PluginActionPayload(BaseModel):
    plugin: str


class PluginSettingsPayload(BaseModel):
    plugin: str
    values: dict
    guild: str = ""


def _installed(plugin_id: str) -> PluginManifest | None:
    """Read from the installed files, so it does not take a running bot."""
    if Path(plugin_id).name != plugin_id:
        return None
    try:
        return load_manifest(BASE_DIR / "plugins" / plugin_id)
    except (PluginManifestError, OSError):
        return None


def _plugin_name(plugin_id: str) -> str:
    manifest = _installed(plugin_id)
    return manifest.name if manifest else plugin_id


async def _in_server(bot: BotInstance, guild: str) -> str:
    """Names the server in a line of the history, unless it is the main one."""
    if not guild:
        return ""
    try:
        listed = (await _call_bot(bot, "GET", "/internal/servers"))["servers"]
    except HTTPException:
        listed = []
    return f" in {next((s['name'] for s in listed if s['id'] == guild), f'server {guild}')}"


async def _plugin_settings(bot: BotInstance, plugin_id: str, guild: str) -> tuple[list[dict], dict]:
    """The fields of a plugin's settings form, and what is in them."""
    plugins = (await _call_bot(bot, "GET", "/internal/plugins", {"guild": guild}))["plugins"]
    plugin = next((p for p in plugins if p["id"] == plugin_id), None)
    return (plugin["settings_schema"], plugin["values"]) if plugin else ([], {})


def _settings_changes(schema: list[dict], before: dict, values: dict) -> list[str]:
    """What saving `values` changed, as lines for the history.

    With the value itself only where it cannot be private: a text may hold a
    password or a webhook's address, whatever type its author gave it.
    """
    def show(field: dict, value) -> str:
        if field["type"] == "bool":
            return "on" if str(value).lower() in ("true", "1", "yes", "on") else "off"
        if field["type"] == "color":
            return str(value).lower() or "default"
        if field["type"] == "select":
            return next((c["label"] for c in field["choices"] if c["value"] == str(value)), str(value))
        if field["type"] in ("int", "float", "slider"):
            try:
                return f"{float(value):g}"
            except (TypeError, ValueError):
                return str(value)
        return str(value)

    lines = []
    for field in schema:
        key = field["key"]
        if key not in values:
            continue
        old, new = show(field, before.get(key, "")), show(field, "" if values[key] is None else values[key])
        if old != new:
            shown = field["type"] in ("bool", "select", "int", "float", "slider", "color")
            lines.append(f"{field.get('label') or key}: {old} → {new}" if shown else field.get("label") or key)
    return lines


@bot_router.get("/api/plugins")
@allows(MANAGER)
async def list_plugins(bot: CurrentBot, access: CurrentAccess, guild: str = ""):
    answer = await _call_bot(bot, "GET", "/internal/plugins", {"guild": guild})
    if not access.is_owner:
        for plugin in answer["plugins"]:
            _withhold_secrets(plugin)
    return JSONResponse(answer)


def _withhold_secrets(plugin: dict) -> None:
    """Leave only what a manager may see of a plugin's settings."""
    schema = [field for field in plugin["settings_schema"] if field["type"] != "secret"]
    plugin["secrets_withheld"] = len(schema) < len(plugin["settings_schema"])
    plugin["settings_schema"] = schema
    shown = {field["key"] for field in schema}
    plugin["values"] = {key: value for key, value in plugin["values"].items() if key in shown}


@bot_router.post("/api/plugins/rescan")
async def rescan_plugins(bot: CurrentBot, record: Record):
    """Re-scan the plugins directory, e.g. after a plugin was added on disk."""
    answer = await _call_bot(bot, "POST", "/internal/plugins/rescan")
    record("Rescanned the plugins folder", bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/toggle")
@allows(MANAGER)
async def toggle_plugin(bot: CurrentBot, payload: PluginTogglePayload, record: Record):
    text = (f"Turned {'on' if payload.enabled else 'off'} {_plugin_name(payload.plugin)}"
            f"{await _in_server(bot, payload.guild)}")
    try:
        answer = await _call_bot(
            bot, "POST", "/internal/plugins/toggle",
            {"plugin": payload.plugin, "enabled": payload.enabled, "guild": payload.guild},
        )
    except HTTPException as e:
        # The bot answers with this when the plugin did not start. It is switched
        # on all the same, and tried again whenever the bot starts.
        if e.status_code == 500:
            record(text, ["It did not start"], bot=bot)
        raise
    record(text, bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/public")
async def toggle_public_page(bot: CurrentBot, payload: PluginTogglePayload, record: Record):
    """Show a plugin's public page to anyone with the link, or stop doing so."""
    answer = await _call_bot(
        bot, "POST", "/internal/plugins/public",
        {"plugin": payload.plugin, "enabled": payload.enabled, "guild": payload.guild},
    )
    _public_answers.forget(bot.id)
    record(f"Turned {'on' if payload.enabled else 'off'} the public page of {_plugin_name(payload.plugin)}"
           f"{await _in_server(bot, payload.guild)}", bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/reload")
async def reload_plugin(bot: CurrentBot, payload: PluginActionPayload, record: Record):
    """Swap a plugin's code in place, without restarting the bot."""
    answer = await _call_bot(bot, "POST", "/internal/plugins/reload", {"plugin": payload.plugin})
    record(f"Reloaded {_plugin_name(payload.plugin)}", bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/settings")
@allows(MANAGER)
async def save_plugin_settings(bot: CurrentBot, payload: PluginSettingsPayload, access: CurrentAccess,
                               record: Record):
    schema, before = await _plugin_settings(bot, payload.plugin, payload.guild)
    if not access.is_owner:
        shown = {field["key"] for field in schema if field["type"] != "secret"}
        if not shown.issuperset(payload.values):
            raise HTTPException(status_code=403, detail="Only an owner can change this setting.")
    answer = await _call_bot(
        bot, "POST", "/internal/plugins/settings",
        {"plugin": payload.plugin, "values": payload.values, "guild": payload.guild},
    )
    changes = _settings_changes(schema, before, payload.values)
    if changes:
        record(f"Changed the settings of {_plugin_name(payload.plugin)}{await _in_server(bot, payload.guild)}",
               changes, bot=bot)
    return JSONResponse(answer)


@bot_router.get("/api/plugins/image/{plugin_id}/{key}")
@allows(MANAGER)
async def setting_image(bot: CurrentBot, plugin_id: str, key: str, guild: str = ""):
    """The picture in an image setting, for the preview in its form."""
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(f"{bot_api(bot)}/internal/plugins/image",
                                        params={"plugin": plugin_id, "key": key, "guild": guild}, timeout=15.0)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Bot is not reachable: {e}") from e
    if response.status_code != 200:
        raise HTTPException(status_code=404, detail="No such image.")
    return Response(content=response.content, media_type=response.headers.get("content-type"),
                    headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache"})


class SourcePayload(BaseModel):
    name: str
    repo: str = ""
    branch: str = "main"
    label: str = ""


class SourceTrustPayload(BaseModel):
    name: str
    trusted: bool


class InstallPayload(BaseModel):
    source: str
    plugin: str


@bot_router.get("/api/plugins/sources")
async def list_sources():
    return JSONResponse(await _call_broker("GET", "/sources"))


@bot_router.get("/api/plugins/catalog")
async def plugin_catalog(cached: bool = False):
    """Everything the configured sources offer, with install state, trust and updates."""
    return JSONResponse(await _call_broker("GET", "/catalog?cached=1" if cached else "/catalog"))


@bot_router.post("/api/plugins/sources/add")
async def add_source(bot: CurrentBot, payload: SourcePayload, record: Record):
    answer = await _call_broker("POST", "/sources/add", payload.model_dump())
    record(f"Added the plugin source {payload.name}", [f"{payload.repo}, branch {payload.branch}"], bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/sources/trust")
async def trust_source(bot: CurrentBot, payload: SourceTrustPayload, record: Record):
    answer = await _call_broker("POST", "/sources/trust", payload.model_dump())
    record(f"{'Trusted' if payload.trusted else 'Stopped trusting'} the plugin source {payload.name}", bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/sources/remove")
async def remove_source(bot: CurrentBot, payload: SourceTrustPayload, record: Record):
    answer = await _call_broker("POST", "/sources/remove", {"name": payload.name})
    record(f"Removed the plugin source {payload.name}", bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/plugins/install")
async def install_plugin(bot: CurrentBot, payload: InstallPayload, record: Record):
    before = _installed(payload.plugin)
    await _call_broker("POST", "/plugins/install", payload.model_dump(), timeout=300.0)
    after = _installed(payload.plugin)
    versions = [m.version for m in (before, after) if m]
    record(f"{'Updated' if before else 'Installed'} {_plugin_name(payload.plugin)}",
           [f"Version {' → '.join(dict.fromkeys(versions))}"] * bool(versions) + [f"From {payload.source}"], bot=bot)
    await _tell_other_bots(bot, "/internal/plugins/installed-elsewhere", {"plugin": payload.plugin})
    return JSONResponse(await _call_bot(
        bot, "POST", "/internal/plugins/installed", {"plugin": payload.plugin}, timeout=60.0
    ))


def _core_packages() -> dict[str, str]:
    """What the bot itself runs on. The dashboard is built from the same image."""
    found = {}
    for dist in importlib.metadata.distributions():
        found.setdefault(dist.metadata["Name"], dist.version)
    return found


@bot_router.get("/api/plugins/packages")
async def plan_packages(bot: CurrentBot, plugin: str):
    """The Python packages a plugin would get, for an owner to approve."""
    core = await asyncio.to_thread(_core_packages)
    return JSONResponse(await _call_broker("POST", "/packages/plan", {"plugin": plugin, "core": core}, timeout=200.0))


class ApprovePackagesPayload(BaseModel):
    plugin: str
    fingerprint: str


@bot_router.post("/api/plugins/packages/approve")
async def approve_packages(bot: CurrentBot, payload: ApprovePackagesPayload, record: Record):
    result = await _call_broker("POST", "/packages/approve", payload.model_dump(), timeout=660.0)
    record(f"Installed Python packages for {_plugin_name(payload.plugin)}",
           [f"{package['name']} {package['version']}" for package in result["packages"]], bot=bot)
    await _tell_other_bots(bot, "/internal/plugins/packages-changed", {"plugin": payload.plugin})
    return JSONResponse(await _call_bot(
        bot, "POST", "/internal/plugins/packages-changed", {"plugin": payload.plugin}, timeout=60.0
    ))


@bot_router.post("/api/plugins/uninstall")
async def uninstall_plugin(bot: CurrentBot, payload: PluginActionPayload, record: Record):
    name = _plugin_name(payload.plugin)
    # The files are shared, so every bot has to stop running them first.
    await _call_bot(bot, "POST", "/internal/plugins/unload", {"plugin": payload.plugin}, timeout=60.0)
    await _tell_other_bots(bot, "/internal/plugins/unload", {"plugin": payload.plugin})
    result = await _call_broker("POST", "/plugins/uninstall", {"plugin": payload.plugin})
    record(f"Uninstalled {name}", bot=bot)
    await _call_bot(bot, "POST", "/internal/plugins/rescan")
    await _tell_other_bots(bot, "/internal/plugins/rescan", {})
    return JSONResponse(result)

@bot_router.get("/api/bot-info")
@allows(MODERATOR)
async def bot_info(bot: CurrentBot):
    """The bot's name and avatar, for plugin pages to render alongside a preview."""
    return JSONResponse(await get_bot_info(bot))


@bot_router.get("/api/guild/options")
@allows(MODERATOR)
async def guild_options(bot: CurrentBot, guild: str = ""):
    """Channels, categories and roles of a server, for the pickers."""
    return JSONResponse(await _call_bot(bot, "GET", "/internal/guild/options", {"guild": guild}))


class SeveralServersPayload(BaseModel):
    enabled: bool


class LeaveServerPayload(BaseModel):
    guild: str


@bot_router.get("/api/servers")
@allows(MODERATOR)
async def list_servers(bot: CurrentBot, access: CurrentAccess):
    data = await _call_bot(bot, "GET", "/internal/servers")
    client_id = await get_discord_client_id() if bot.is_main else bot.id
    return JSONResponse({**data, "invite_url": _invite_url(client_id) if access.is_owner else None})


@bot_router.post("/api/servers/several")
async def allow_several_servers(bot: CurrentBot, payload: SeveralServersPayload, record: Record):
    """Let the bot stay in more than its main server. Off makes it leave them."""
    answer = await _call_bot(
        bot, "POST", "/internal/servers/several", {"enabled": payload.enabled}, timeout=60.0
    )
    record("Allowed several servers" if payload.enabled else "Limited the bot to its main server", bot=bot)
    return JSONResponse(answer)


@bot_router.post("/api/servers/leave")
async def leave_server(bot: CurrentBot, payload: LeaveServerPayload, record: Record):
    name = (await _in_server(bot, payload.guild)).removeprefix(" in ")
    answer = await _call_bot(bot, "POST", "/internal/servers/leave", {"guild": payload.guild})
    record(f"Made the bot leave {name}", bot=bot)
    return JSONResponse(answer)


class PresencePayload(BaseModel):
    enabled: bool


@bot_router.get("/api/presence")
async def get_presence(bot: CurrentBot):
    data = await _call_bot(bot, "GET", "/internal/presence")
    client_id = await get_discord_client_id() if bot.is_main else bot.id
    page = f"{DISCORD_DEVELOPER_PORTAL_URL}/{client_id}/bot" if client_id else DISCORD_DEVELOPER_PORTAL_URL
    return JSONResponse({**data, "portal_url": page})


@bot_router.post("/api/presence")
async def switch_presence(bot: CurrentBot, payload: PresencePayload, record: Record):
    """Let the bot see members' online status, or not. It restarts for that."""
    answer = await _call_bot(bot, "POST", "/internal/presence", {"enabled": payload.enabled})
    record(f"Turned {'on' if payload.enabled else 'off'} members' online status", bot=bot)
    if answer["restart_needed"]:
        instances.update(bot.id, restart=True)
    return JSONResponse(answer)


@bot_router.get("/api/plugin-pages")
@allows(MODERATOR)
async def list_plugin_pages(bot: CurrentBot, access: CurrentAccess, guild: str = ""):
    answer = await _call_bot(bot, "GET", "/internal/plugin-pages", {"guild": guild})
    answer["pages"] = [page for page in answer["pages"] if access.may_open_page(page["plugin"])]
    return JSONResponse(answer)


def _check_page_access(access: Access, plugin_id: str, path: str = "") -> None:
    # Dot segments are resolved on the way to the bot, and would lead out of
    # this plugin's endpoints to another's, or to the bot's own.
    if {".", ".."} & {plugin_id, *path.split("/")}:
        raise HTTPException(status_code=404, detail="No such page.")
    if not access.may_open_page(plugin_id):
        raise HTTPException(status_code=403, detail="You have no access to this plugin's page.")


@bot_router.get("/api/plugin-page/{plugin_id}")
@allows(MODERATOR)
async def get_plugin_page(bot: CurrentBot, plugin_id: str, access: CurrentAccess):
    """The plugin's own HTML, returned as text for the dashboard to sandbox.

    Deliberately not served as text/html at its own URL: that would give it the
    dashboard's origin, which is exactly what the sandbox exists to prevent.
    """
    _check_page_access(access, plugin_id)
    url = f"{bot_api(bot)}/internal/plugin-page/{quote(plugin_id, safe='')}"
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url, timeout=15.0)
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Bot is not reachable: {e}") from e

    if response.status_code != 200:
        raise HTTPException(status_code=response.status_code,
                            detail=response.json().get("message", "Page unavailable"))

    return JSONResponse({"status": "ok", "html": response.text,
                         "revision": response.headers.get("X-Doppler-Revision")})


@bot_router.get("/api/plugin-endpoints")
async def list_plugin_endpoints(bot: CurrentBot):
    """What the installed plugins expose, so a plugin's own page can find it."""
    return JSONResponse(await _call_bot(bot, "GET", "/internal/plugin-endpoints"))


async def _limited_body(request: Request) -> bytes:
    """The body, refused as soon as it is larger than the bot accepts."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="This is too large to upload. Images can be up to 10 MB.")
    return bytes(body)


# Singular "plugin" on purpose: /api/plugins/* is the plugin management API, and
# a catch-all there would shadow it.
@bot_router.api_route("/api/plugin/{plugin_id}/{path:path}",
               methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
@allows(MODERATOR)
async def call_plugin_endpoint(bot: CurrentBot, plugin_id: str, path: str, request: Request, access: CurrentAccess,
                               record: Record):
    """Forward to a plugin's own endpoint, behind the dashboard's login.

    The body is passed on untouched so a plugin can accept uploads as well as
    JSON.
    """
    _check_page_access(access, plugin_id, path)
    body = await _limited_body(request)
    url = f"{bot_api(bot)}/internal/plugin/{quote(plugin_id, safe='')}/{quote(path)}"
    headers = {
        k: v for k, v in request.headers.items()
        if k.lower() in ("content-type", "accept", "x-doppler-guild")
    }
    # From the session, never from the browser, or staff could pose as someone else.
    person = signed_in_person(request)
    if person:
        headers[USER_HEADER] = DashboardUser(int(person["id"]), person["name"], access.role).to_header()

    try:
        async with httpx.AsyncClient() as client:
            response = await client.request(
                request.method, url,
                content=body,
                params=dict(request.query_params),
                headers=headers,
                timeout=60.0,
            )
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Bot is not reachable: {e}") from e

    # What the plugin did is only known to the plugin, so this says which of its
    # actions was used. By convention a GET changes nothing.
    if request.method != "GET" and response.status_code < 400:
        record(f"Used {_plugin_name(plugin_id)}", [f"{request.method} /{path}"], bot=bot, repetitive=True)

    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type"),
    )

# ---------------------------------------------------------------------

# PUBLIC PAGES
# The only pages of a plugin that need no login: read-only, and off until an owner
# turns one on. Nothing of the visitor's is passed on to the plugin except the
# address they asked for. See web/public_pages.py.
_public_limiter = public_pages.Limiter()
_public_answers = public_pages.Kept()


async def _public_answer(request: Request, bot_id: str, plugin_id: str, guild_id: str,
                         path: str) -> public_pages.Answer:
    """What the bot says to a visitor, or said a moment ago."""
    def error(status: int, text: str) -> public_pages.Answer:
        return public_pages.Answer(status, json.dumps({"detail": text}).encode(), "application/json")

    if not _public_limiter.allow(("visitor", public_pages.visitor(request)), public_pages.VISITOR_LIMIT):
        return error(429, "Too many requests. Try again in a minute.")

    bot = MAIN_BOT if bot_id == MAIN_BOT_ID else instances.find(bot_id)
    # Dot segments are resolved on the way to the bot, and would lead elsewhere.
    if bot is None or not bot.enabled or {".", ".."} & {plugin_id, *path.split("/")} \
            or (guild_id and not re.fullmatch(r"[0-9]{15,22}", guild_id)):
        return error(404, "No such page.")
    # The page itself is the same whatever was added to its address.
    query = "" if path == "page" else request.url.query
    if len(query) + len(path) > 1000:
        return error(414, "This address is too long.")

    key = (bot.id, plugin_id, guild_id, path, query)
    kept = _public_answers.get(key, public_pages.FRESH_SECONDS)
    if kept:
        return kept
    if not _public_limiter.allow(("bot", bot.id), public_pages.BOT_LIMIT):
        return _public_answers.get(key, public_pages.STALE_SECONDS) \
            or error(429, "This page is very busy. Try again in a minute.")

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{bot_api(bot)}/internal/public/{quote(plugin_id, safe='')}/{quote(path)}",
                params=request.query_params.multi_items() if query else None,
                headers={GUILD_HEADER: guild_id} if guild_id else {},
                timeout=15.0,
            )
    except Exception as e:
        logging.warning("Could not get a public page from bot %s: %s", bot.id, e)
        return error(503, "This page is not available right now.")

    answer = public_pages.Answer(
        response.status_code, response.content, response.headers.get("content-type", "application/json")
    )
    if answer.status < 500:
        _public_answers.put(key, answer)
    return answer


def _public_response(content, status: int, headers: dict, media_type: str) -> Response:
    headers = dict(headers)
    if status == 429:
        headers["Retry-After"] = "60"
    headers["Cache-Control"] = f"public, max-age={public_pages.FRESH_SECONDS}" if status == 200 else "no-store"
    return Response(content, status, headers, media_type)


@app.get("/public/{bot_id}/{plugin_id}")
@app.get("/public/{bot_id}/{plugin_id}/server/{guild_id}")
@anyone
async def public_page(request: Request, bot_id: str, plugin_id: str, guild_id: str = ""):
    answer = await _public_answer(request, bot_id, plugin_id, guild_id, "page")
    if answer.status == 200:
        info = await get_bot_info(MAIN_BOT if bot_id == MAIN_BOT_ID else instances.find(bot_id) or MAIN_BOT)
        content = public_pages.build(json.loads(answer.content), info, f"{request.url.path}/data", static_url)
    else:
        content = public_pages.message({
            404: "There is no page here.",
            429: "Too many requests. Try again in a minute.",
        }.get(answer.status, "This page is not available right now."))
    return _public_response(content, answer.status, public_pages.PAGE_HEADERS, "text/html")


@app.get("/public/{bot_id}/{plugin_id}/data/{path:path}")
@app.get("/public/{bot_id}/{plugin_id}/server/{guild_id}/data/{path:path}")
@anyone
async def public_page_data(request: Request, bot_id: str, plugin_id: str, path: str, guild_id: str = ""):
    answer = await _public_answer(request, bot_id, plugin_id, guild_id, f"data/{path}")
    return _public_response(answer.content, answer.status, public_pages.DATA_HEADERS, answer.media_type)

# ---------------------------------------------------------------------

# BACKUP AND RESTORE
# Making and checking a backup happens here, on the files both containers share,
# so it works while the bot is down. The supervisor puts a confirmed one in
# place; see dopplerbot/backup.py.

class BackupPayload(BaseModel):
    password: str


async def _backup_call(function, *args):
    """Run one step off the event loop: they read and write a lot of files."""
    try:
        return await asyncio.to_thread(function, *args)
    except backup.BackupError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@bot_router.post("/api/backup")
async def create_backup(bot: CurrentBot, payload: BackupPayload, record: Record):
    name = (await get_bot_info(bot))["global_name"]
    handle, path = tempfile.mkstemp(suffix=".doppler-backup")
    os.close(handle)
    path = Path(path)
    try:
        await _backup_call(backup.create, bot.id, name, payload.password, path)
    except BaseException:
        path.unlink(missing_ok=True)
        raise

    record("Downloaded a backup", bot=bot)
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "bot"
    filename = f"{slug}-{datetime.now():%Y-%m-%d-%H%M}.doppler-backup"
    return FileResponse(path, filename=filename, media_type="application/octet-stream",
                        background=BackgroundTask(path.unlink, missing_ok=True))


@bot_router.get("/api/backup/status")
async def backup_status(bot: CurrentBot):
    return JSONResponse(await _backup_call(backup.status, bot.id))


@bot_router.post("/api/backup/check")
async def check_backup(bot: CurrentBot, file: UploadFile = File(...), password: str = Form(...)):
    """Unpack an uploaded backup and say what is in it. Nothing changes yet."""
    found = await _backup_call(backup.check, bot.id, file.file, password)
    # A backup says which plugins were on, but does not contain their code.
    missing = [p for p in found["plugins"] if not (BASE_DIR / "plugins" / p).is_dir()]
    return JSONResponse({**found, "missing_plugins": missing})


@bot_router.post("/api/backup/discard")
async def discard_backup(bot: CurrentBot):
    await _backup_call(backup.discard, bot.id)
    return JSONResponse({"status": "ok"})


@bot_router.post("/api/backup/restore")
async def restore_backup(bot: CurrentBot, record: Record):
    """Hand the checked backup to the supervisor, which restarts the bot on it."""
    await _backup_call(backup.confirm, bot.id)
    record("Restored a backup", bot=bot)
    return JSONResponse({"status": "ok"})


@bot_router.post("/api/backup/undo")
async def undo_restore(bot: CurrentBot, record: Record):
    await _backup_call(backup.undo, bot.id)
    record("Undid the last restore", bot=bot)
    return JSONResponse({"status": "ok"})

# ---------------------------------------------------------------------

async def schedule_restart():
    await asyncio.sleep(1)
    os._exit(0)

# ---------------------------------------------------------------------

# DASHBOARD STATS (host CPU/RAM + the bot process's own uptime/latency)
@bot_router.get("/api/stats")
@allows(MODERATOR)
async def get_stats(bot: CurrentBot):
    mem = psutil.virtual_memory()

    stats = {
        "cpu_percent": psutil.cpu_percent(),
        "memory_percent": mem.percent,
        "memory_used_mb": round(mem.used / (1024 * 1024)),
        "memory_total_mb": round(mem.total / (1024 * 1024)),
        "bot": await _bot_stats(bot) if bot.enabled else None,
        "stopped": not bot.enabled,
    }

    return JSONResponse(stats)

# ---------------------------------------------------------------------

# LIVE LOG STREAM
# Tails the bot's current log file (shared through the same bind mount) and
# pushes new lines to the browser over a WebSocket.
@bot_router.websocket("/ws/logs")
async def stream_logs(bot: CurrentBot, websocket: WebSocket):
    # AuthMiddleware doesn't run for WebSocket connections; authorize() does.
    await websocket.accept()

    try:
        path = bot_logs.current_log(bot.id)
        last_size = 0

        if path is not None and path.exists():
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-200:]
            if lines:
                await websocket.send_text("\n".join(line.rstrip("\n") for line in lines))
            last_size = path.stat().st_size

        while True:
            await asyncio.sleep(1)

            # Re-resolved every tick: restarting the bot opens a new file, and
            # the stream has to follow it rather than sit on the finished one.
            newest = bot_logs.current_log(bot.id)
            if newest is None:
                continue
            if newest != path:
                path, last_size = newest, 0

            if not path.exists():
                continue

            current_size = path.stat().st_size
            if current_size < last_size:
                last_size = 0

            if current_size > last_size:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(last_size)
                    new_content = f.read()
                last_size = current_size

                new_lines = [line for line in new_content.splitlines() if line.strip()]
                if new_lines:
                    await websocket.send_text("\n".join(new_lines))

    except WebSocketDisconnect:
        pass


# A log on its own rarely explains anything: the same traceback means different
# things depending on which versions and which plugins produced it. This bundles
# the state around the log into one file a person can read before deciding to
# send it anywhere.
def _mask(value) -> str:
    text = str(value)
    if not text:
        return "(empty)"
    return f"(set, {len(text)} chars)"


def _plugin_lines(plugins: list[dict]) -> list[str]:
    out = []
    for plugin in sorted(plugins, key=lambda p: p.get("id", "")):
        state = "running" if plugin.get("running") else ("enabled" if plugin.get("enabled") else "disabled")
        out.append(
            f"  {plugin.get('id', '?'):<16} {plugin.get('version', '?'):<10} "
            f"api {plugin.get('api_version', '?'):<5} {state:<9} from {plugin.get('installed_from', '?')}"
        )
        if plugin.get("error"):
            out.append(f"      error: {plugin['error']}")

        schema = {f["key"]: f for f in plugin.get("settings_schema", [])}
        values = plugin.get("values", {}) or {}
        for key in sorted(values):
            field = schema.get(key)
            if field is None:
                # Hidden settings carry state, not configuration, and their type
                # is not published -- named but never shown.
                out.append(f"      {key} = (hidden)")
            elif field.get("type") == "secret":
                out.append(f"      {key} = {_mask(values[key])}")
            else:
                out.append(f"      {key} = {values[key]!r}")
    return out


async def _diagnostics_report(bot: BotInstance) -> str:
    lines = [
        "Doppler diagnostics report",
        f"generated  {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        "",
        "Read this before sending it anywhere: it contains your guild's channel",
        "and role ids, and whatever your log happens to mention. Secrets are",
        "replaced with their length, never their value.",
        "",
        "=" * 72,
        "VERSIONS",
        "=" * 72,
        f"  Doppler      {DOPPLER_VERSION}",
        f"  Plugin API   {CURRENT_API_VERSION}",
        f"  Python       {platform.python_version()}",
        f"  discord.py   {discord_version}",
        f"  Host         {platform.system()} {platform.release()}",
        "",
    ]

    # Each section is optional: a report that stops at the first thing the bot
    # cannot answer is exactly the report nobody can use.
    async def section(title: str, getter):
        lines.append("=" * 72)
        lines.append(title)
        lines.append("=" * 72)
        try:
            lines.extend(await getter())
        except Exception as e:
            lines.append(f"  unavailable: {e}")
        lines.append("")

    async def bot_state():
        stats = await _call_bot(bot, "GET", "/internal/stats")
        return [
            f"  started at   {stats.get('started_at', '?')}",
            f"  uptime       {stats.get('uptime_seconds', '?')} s",
            f"  latency      {stats.get('latency_ms')} ms",
            f"  guilds       {stats.get('guild_count', '?')}",
            f"  plugins      {stats.get('plugins_running', '?')} running of {stats.get('plugins_total', '?')}",
        ]

    async def server_list():
        data = await _call_bot(bot, "GET", "/internal/servers")
        return [f"  several servers allowed: {'yes' if data['several'] else 'no'}"] + [
            f"  {s['id']:<20} {'main' if s['is_home'] else '':<5} {s['plugins_on']} plugin(s) on  {s['name']}"
            for s in data["servers"]
        ]

    # Settings of the main server; the others' are not in the report.
    async def plugins():
        return _plugin_lines((await _call_bot(bot, "GET", "/internal/plugins")).get("plugins", []))

    async def providers():
        data = (await _call_broker("GET", "/providers")).get("providers", {})
        out = []
        for section_name, fields in data.items():
            out.append(f"  [{section_name}]")
            for key, value in sorted(fields.items()):
                if key == "configured":
                    for provider, is_set in sorted(value.items()):
                        out.append(f"      {provider} = {'set' if is_set else 'not set'}")
                else:
                    out.append(f"      {key} = {value!r}")
        return out or ["  nothing configured"]

    async def services():
        running = [
            service for service in (await _call_broker("GET", "/services")).get("services", [])
            if service.get("bot", MAIN_BOT_ID) == bot.id
        ]
        out = []
        for service in running:
            out.append(
                f"  {service.get('name', '?'):<34} {service.get('status', '?'):<10} "
                f"{service.get('plugin', '?')}/{service.get('service', '?')}"
            )
            out.append(f"      image {service.get('image', '?')}")
        return out or ["  none running"]

    await section("BOT", bot_state)
    await section("SERVERS", server_list)
    await section("PLUGINS", plugins)
    await section("AI PROVIDER", providers)
    await section("SIDECAR SERVICES", services)

    lines.append("=" * 72)
    path = bot_logs.current_log(bot.id)
    lines.append(f"LOG  {path.name if path else '(none)'}")
    lines.append("=" * 72)
    if path is not None and path.exists():
        lines.append(path.read_text(encoding="utf-8", errors="replace"))
    else:
        lines.append("  no log file yet")

    return "\n".join(lines)


@bot_router.get("/api/diagnostics")
async def download_diagnostics(bot: CurrentBot):
    """One file describing this install, with the current log at the end."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
    return Response(
        content=await _diagnostics_report(bot),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="doppler-report-{stamp}.txt"'},
    )

# ---------------------------------------------------------------------

# DASHBOARD LOGIN: renders the "Login with Discord" page.
# redirect_uri is derived from whatever address the browser is actually using,
# so localhost / a LAN IP / a domain all work — but each one has to be listed
# in the application's OAuth2 redirect list, which is the single most common
# thing to get wrong, so the page spells that address out with a copy button
# and links straight to the right Developer Portal page.
@app.get("/auth/login", response_class=HTMLResponse)
@anyone
async def auth_login(request: Request):
    # Someone who is signed in already belongs on the page that says what they
    # can do next. That page has the way to another account.
    if request.session.get("user_id") and not request.query_params.get("error_message") and is_setup_complete():
        return RedirectResponse("/auth/access" if await access_of(request) is None else "/")

    redirect_uri = f"{str(request.base_url).rstrip('/')}/auth/callback"
    client_id = await get_discord_client_id()

    portal_url = (
        f"{DISCORD_DEVELOPER_PORTAL_URL}/{client_id}/oauth2"
        if client_id
        else DISCORD_DEVELOPER_PORTAL_URL
    )

    context = {
        "t": get_translations("en"),
        "redirect_uri": redirect_uri,
        "portal_url": portal_url,
        "error": request.query_params.get("error_message"),
    }

    if not client_id:
        context["error"] = context["error"] or (
            "Couldn't reach Discord with the bot token, so the login link can't be built yet."
        )
        return templates.TemplateResponse(request=request, name="login.html", context=context)

    state = secrets.token_urlsafe(24)
    now = time.time()
    for old in [s for s, (expiry, _) in _pending_login_states.items() if expiry < now]:
        del _pending_login_states[old]
    browser = request.session.setdefault("browser", secrets.token_urlsafe(16))
    _pending_login_states[state] = (now + LOGIN_STATE_TTL_SECONDS, browser)

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "identify",
        "state": state,
    }
    context["discord_auth_url"] = f"{DISCORD_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"

    return templates.TemplateResponse(request=request, name="login.html", context=context)

# ---------------------------------------------------------------------

# DASHBOARD LOGIN: OAuth2 callback — exchanges the code, then asks the bot
# container whether this Discord account owns the home guild or has
# Administrator there. Anyone else is signed in too, but has only the access an
# owner gave them; without any, all they see is the page to ask for it.
@app.get("/auth/callback", response_class=HTMLResponse)
@anyone
async def auth_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
    def deny(message: str):
        return RedirectResponse(f"/auth/login?{urlencode({'error_message': message})}")

    if error:
        return deny("Login was cancelled.")

    expiry, browser = _pending_login_states.pop(state or "", (0.0, ""))
    if expiry < time.time() or browser != request.session.get("browser"):
        return deny("That login link expired or was already used. Please try again.")

    client_id = await get_discord_client_id()
    client_secret = os.getenv("DISCORD_CLIENT_SECRET", "")
    redirect_uri = f"{str(request.base_url).rstrip('/')}/auth/callback"

    try:
        async with httpx.AsyncClient() as client:
            token_res = await client.post(
                DISCORD_OAUTH_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=10.0,
            )
            token_res.raise_for_status()
            access_token = token_res.json()["access_token"]

            user_res = await client.get(
                f"{DISCORD_API_BASE}/users/@me",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=10.0,
            )
            user_res.raise_for_status()
            user = user_res.json()
    except Exception as e:
        print(f"Dashboard login OAuth exchange failed: {e}")
        return deny("Discord rejected the login. Double-check the Client Secret and the redirect URI below.")

    user_id = user["id"]
    name = user.get("global_name") or user.get("username", "")
    profile = (user_id, name, user.get("username", ""), _avatar_url(user_id, user.get("avatar")))

    is_admin = await ask_if_admin(user_id)
    if is_admin is None and staff.access_for(user_id) is None:
        # This may well be the owner, who must not be taken for a stranger.
        return deny("Couldn't ask the bot whether you own the server. Is it running, and in its server? Try again in a moment.")

    request.session.clear()
    request.session["user_id"] = user_id
    request.session["username"] = name
    if is_admin:
        request.session["authorized"] = True
        _admin_cache[user_id] = (time.time(), True)
    else:
        staff.refresh(*profile)
        if staff.access_for(user_id) is None:
            # Kept for when they ask for access.
            request.session["profile"] = profile
            return RedirectResponse("/auth/access")

    return RedirectResponse("/")

# ---------------------------------------------------------------------

# SIGNING UP: what someone without access sees, and their request for it.
@app.get("/auth/access", response_class=HTMLResponse)
@anyone
async def access_page(request: Request):
    user_id = request.session.get("user_id", "")
    if not user_id:
        return RedirectResponse("/auth/login")
    if await access_of(request) is not None:
        return RedirectResponse("/")

    member = staff.find(user_id)
    status = member.status if member else "new" if staff.load()[0] else "closed"
    return templates.TemplateResponse(
        request=request,
        name="access.html",
        context={
            "t": get_translations("en"),
            "status": status,
            "error": request.query_params.get("error_message"),
            "username": request.session.get("username", ""),
            "avatar_url": (request.session.get("profile") or [None])[-1],
        },
    )


@app.post("/auth/request")
@anyone
async def request_access(request: Request, record: Record):
    # Missing for someone who came in as an owner and no longer is one. Signing
    # in again gets it, together with a fresh answer from Discord.
    profile = request.session.get("profile")
    if not profile:
        request.session.clear()
        return RedirectResponse("/auth/login", status_code=303)
    is_new = staff.find(profile[0]) is None
    try:
        staff.ask(*profile)
    except staff.StaffError as e:
        return RedirectResponse(f"/auth/access?{urlencode({'error_message': str(e)})}", status_code=303)
    if is_new:
        record("Asked for access")
    return RedirectResponse("/auth/access", status_code=303)

# ---------------------------------------------------------------------

@app.get("/auth/logout")
@anyone
async def auth_logout(request: Request):
    request.session.clear()
    return RedirectResponse("/auth/login")

# ---------------------------------------------------------------------

# Last, once every route is on the router.
app.include_router(bot_router, prefix="/bots/{bot_id}")
app.include_router(bot_router, include_in_schema=False)
