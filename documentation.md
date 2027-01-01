# Doppler Plugin API

Reference for writing a Doppler plugin. This file is the reference itself: a
running dashboard renders it at `/docs/plugins`, with the API version that
install actually implements shown in the header.

**Plugin API 2.6**

- [Overview](#overview)
- [Quick start](#quick-start)
- [plugin.json](#pluginjson)
- [The Plugin class](#the-plugin-class)
- [Settings](#settings)
- [The context](#the-context)
- [Drawing images](#drawing-images)
- [Python packages](#python-packages)
- [Several servers](#several-servers)
- [Several bots](#several-bots)
- [Pages](#pages)
- [Public pages](#public-pages)
- [Sidecar services](#sidecar-services)
- [Publishing](#publishing)
- [What plugins may do](#what-plugins-may-do)

## Overview

A plugin is a folder with a `plugin.json` manifest and a Python module defining
one subclass of `Plugin`. Doppler ships with no features of its own: everything
is installed from a source through **Plugins → Browse**.

Installed plugins live in `plugins/`, which the broker writes and the bot only
reads. Each is imported under a synthetic package, so a plugin's own files can
import each other with relative imports, and unloading it is a matter of
dropping that one module prefix. That is what lets the dashboard's **Reload**
button swap a plugin's code while the bot stays connected.

```
plugins/my_plugin/
├── plugin.json      # identity and declarations — read without importing anything
├── plugin.py        # entrypoint: one subclass of Plugin
└── helpers.py       # anything else; import it with "from .helpers import ..."
```

## Quick start

A complete, working plugin.

**plugin.json**

```json
{
    "id": "hello",
    "name": "Hello",
    "version": "1.0.0",
    "api_version": "2.2",
    "description": "Replies to /hello.",
    "author": "you",
    "icon": "👋"
}
```

**plugin.py**

```python
import discord
from discord import app_commands
from discord.ext import commands

from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType


class HelloCog(commands.Cog):
    def __init__(self, plugin):
        self.plugin = plugin
        self.bot = plugin.bot

    @app_commands.command(name="hello", description="Say hello")
    async def hello(self, interaction: discord.Interaction):
        greeting = await self.plugin.settings.get("greeting")
        await interaction.response.send_message(f"{greeting}, {interaction.user.mention}!")


class HelloPlugin(Plugin):
    SETTINGS = (
        PluginSetting("greeting", SettingType.STRING, default="Hello",
                      label="Greeting", description="How the bot opens."),
    )

    async def setup(self):
        await self.ctx.add_cog(HelloCog(self))
```

That is the whole plugin. The settings form, the enable/disable switch and the
reload button appear in the dashboard on their own.

## plugin.json

Plain data, deliberately: the dashboard's browser lists and describes a plugin
without importing its Python.

| Field | Required | Notes |
| --- | --- | --- |
| `id` | yes | 2–32 chars, lowercase letters, digits, underscores. Must equal the folder name, and becomes the settings namespace. |
| `name` | yes | Shown on the plugin card. |
| `version` | yes | Your plugin's version; free-form. |
| `api_version` | yes | The plugin API you wrote against. A plugin targeting a newer minor, or a different major, is refused rather than loaded. |
| `entrypoint` | no | Defaults to `plugin.py`. |
| `description` | no | One sentence, shown on the card and in the browser. |
| `author` | no | |
| `icon` | no | One emoji. Defaults to 🧩. |
| `homepage` | no | |
| `requirements` | no | pip packages you need. Installed once the operator approves them — see [Python packages](#python-packages). |
| `default_enabled` | no | Whether it starts the first time it is seen. Defaults to true. |
| `per_server` | no | Whether the plugin can serve several servers, each with its own settings. Defaults to false, which keeps it in the main server — see [Several servers](#several-servers). Since API 2.4. |
| `page` | no | A settings page of your own — see [Pages](#pages). An object with `title`, `entry` (an `.html` file in your folder), and optionally `icon` and `ui`. |
| `public_page` | no | A page anyone may open without logging in, once an owner turns it on — see [Public pages](#public-pages). Same fields as `page`. Since API 2.6. |
| `services` | no | Sidecar containers — see [Sidecar services](#sidecar-services). |

### Version compatibility

A plugin loads when its `api_version` has the **same major** as the API the bot
implements and a **minor no newer** than it. Growing the API is therefore safe:
a plugin written against 2.0 keeps loading on a bot implementing 2.6. Asking for
more than the bot has is refused outright rather than failing halfway through,
and a major bump refuses every plugin built for the previous one — which is what
2.0 does to plugins written for 1.x.

| Version | Added |
| --- | --- |
| 2.6 | Text on images in any language: `drawing`. Python packages from `requirements`, once approved |
| 2.6 | `changes` in a source's catalogue, shown with the update notice — see [Updates](#updates) |
| 2.6 | Pages without a login: `public_page`, `ctx.add_public_endpoint()` |
| 2.6 | Settings: `channels`, `categories`, `roles`, `color` and `image` types, and `section`. Uploads up to 15 MB, and files in `doppler.call()` |
| 2.6 | Members' online status and activity: `ctx.can_see_presence` |
| 2.5 | Who is signed in to the dashboard: `ctx.request_user()`, `doppler.user()` |
| 2.4 | Settings per server: `per_server`, `settings.for_guild()`, `ctx.guilds`, `ctx.active_in()`, `ctx.request_guild()`, `shared` settings, `doppler.server()` |
| 2.3 | `ctx.has_plugin()`, and cleaning up after a failed `setup()` |
| 2.2 | A wallet per member, shared by every plugin: `ctx.economy` |
| 2.1 | The `category` setting type |

## The Plugin class

The entrypoint must define exactly one subclass of `Plugin`. If you have several
for some reason, set `PLUGIN = YourClass` to pick one. Identity lives in the
manifest, so the class carries only behaviour.

```python
class MyPlugin(Plugin):
    SETTINGS = (...)          # the form the dashboard generates

    async def setup(self):    # called when enabled or reloaded
        ...

    async def teardown(self): # called when disabled or reloaded
        ...
```

Cogs and views registered through `self.ctx` are removed automatically on
unload — you do not need to undo them in `teardown()`. Use it for what the
context does not know about: background tasks to cancel, connections to close.
Anything you leave running will still be running after a reload.

### When `setup()` fails

If `setup()` raises, the plugin is shown as failed and everything it did up to
then is undone: cogs, views, endpoints, listeners and commands are removed, the
database is closed, sidecars are stopped, and every asyncio task started during
`setup()` is cancelled. Pressing **Reload** starts from a clean slate.

- `teardown()` is **not** called, since it could not rely on what `setup()` had
  got to. Close anything that is not in the list above, such as an HTTP session,
  before raising.
- Settings and files are kept. Create tables so that a second attempt works,
  with `CREATE TABLE IF NOT EXISTS` for example.

Bots before API 2.3 undid nothing. Calling `ctx._unregister()` yourself and
raising again was the way around that; it still works, and is no longer needed.

`self.bot`, `self.settings` and `self.log` are shortcuts to the matching
attributes on `self.ctx`.

## Settings

Declare them once in `SETTINGS`. That single declaration is the form the
dashboard renders, the defaults seeded on first load, and the only keys the
plugin may read or write. Asking for a key you did not declare raises
`PluginSettingError`, so a typo fails loudly instead of quietly reading nothing
forever.

```python
PluginSetting(
    "channel_id",                 # key: lowercase, snake_case
    SettingType.CHANNEL,
    default=0,
    label="Log channel",          # defaults to a prettified key
    description="Where entries are posted.",
    choices=(("a", "Option A"),), # SELECT only
    min=0, max=100, step=1,       # numeric types
    hidden=False,                 # persisted, but not shown in the panel
    shared=False,                 # one value for all servers; API 2.4
    section="Logging",            # heading to show it under; API 2.6
)
```

Values come back coerced to the declared type — `BOOL` as a real `bool`,
`CHANNEL` and `INT` as `int`.

```python
channel_id = await self.settings.get("channel_id")   # int
everything = await self.settings.all()               # dict, all coerced
await self.settings.set("channel_id", 123456789)
```

Use `hidden=True` for state that should survive a restart but that nobody
should edit — a "lockdown is currently active" flag, say.

`channel`, `category` and `role` render as dropdowns filled from the server
selected in the dashboard, so nobody has to turn on developer mode and copy ids. A value
that no longer exists in the guild stays selected and is labelled as missing,
rather than being quietly replaced. If the bot cannot be reached the field falls
back to a plain id box.

Settings with the same `section` are shown together under that heading, at the
place of the first one. The others stay where you declared them.

### SettingType

| Type | Renders as |
| --- | --- |
| `string` | Single-line text input. |
| `text` | Multi-line textarea — for a system prompt or a long template. |
| `secret` | Password-style input, masked in the panel and revealed on hover. |
| `int` | Whole number. Honours `min` and `max`. |
| `float` | Decimal number. |
| `bool` | Toggle switch. Coerced to a real `bool` when read. |
| `select` | Dropdown. Requires `choices=((value, label), ...)`. |
| `slider` | Range slider. Requires `min` and `max`; `step` defaults to 0.1. |
| `channel` | A channel of the server, picked from a list grouped by category. Read back as an `int`. |
| `category` | A category of the server, picked from a list. Read back as an `int`. |
| `role` | A role of the server, picked from a list. Read back as an `int`. |
| `channels`, `categories`, `roles` | Several of them, picked one after another. Read back as a `list[int]`, in the order they were added. `set` also takes the Discord objects. Since API 2.6. |
| `color` | A colour picker with a box for the code. Read back as `"#rrggbb"`, which `discord.Colour.from_str` and Pillow take. Left empty, it is your default, or `""` without one. Since API 2.6. |
| `image` | An uploaded PNG, JPEG, GIF or WebP of up to 10 MB, with a preview. Read back as the `Path` of the file, or `None`. Since API 2.6. |

A `channel`, `category` or `role` setting can become its plural under the same
key: what was chosen is kept, as a list of one. The default is then a list too,
such as `default=()`.

An image has no `default`; use `await self.settings.get("banner") or MY_OWN_FILE`.
Read the path each time you need it, because the file is deleted when another one
is uploaded. `set` takes the image as `bytes` or a `Path`, and `None` removes it.
The file name says which of the four formats it is, but only its first bytes were
checked: it can still be damaged, so handle errors when you open it.

## The context

`self.ctx` is everything a plugin is handed. Registering through it is what
makes unloading complete.

### `ctx.add_cog(cog)` · `ctx.add_view(view)`

Register a cog or a persistent view. Both are removed when the plugin unloads,
which is what lets **Reload** take a plugin's new code without leaving the old
commands behind. `add_cog` is a coroutine and must be awaited; `add_view` is
not.

### `ctx.settings`

Your namespaced settings store: `get`, `set`, `all`. Only declared keys.

### `ctx.db`

This plugin's own SQLite database, opened lazily and closed on unload. Nothing
is shared with another plugin or another bot.

### `ctx.ai`

Text generation using whichever provider the operator configured. The key is not
yours and never reaches you — the call is made elsewhere and you get the text.
Raises `AIError`.

```python
if await self.ctx.ai.is_configured():
    reply = await self.ctx.ai.complete("You are terse.", "Say hello.")
```

### `ctx.economy`

One wallet per member, shared by every plugin. Currency lives in the bot's
database rather than a plugin's, because the point of it is to be shared: a shop
and a game have to see one balance between them. Amounts are whole numbers.
A wallet belongs to one bot. If that bot is in several servers, they share it.

```python
balance = await self.ctx.economy.balance(member)
await self.ctx.economy.add(member, 100)

try:
    left = await self.ctx.economy.take(member, 250)
except InsufficientFunds:
    await interaction.response.send_message("You cannot afford that.")

await self.ctx.economy.transfer(sender, recipient, 50)
```

`balance`, `add`, `take`, `transfer` and `set` all accept a member, a user, or a
plain id. `take` and `transfer` raise `InsufficientFunds` rather than letting a
balance go negative, and the check happens inside the write, so two plugins
spending at the same moment cannot both succeed against the same coins.

Bots have no wallets: passing one raises `EconomyError`. An id for an account
the bot has never seen cannot be checked, and is allowed rather than guessed at.

`set` overwrites a balance outright. It is there for putting a mistake right,
not for gameplay.

`top()` is the leaderboard. It returns `{"user_id": ..., "balance": ...}`,
richest first, skipping wallets that hold nothing. Pass `limit=None` for the
whole table if the plugin wants to rank things its own way. Ids rather than
members, because resolving a member may need a request and which of them to
show is the plugin's business.

```python
for place, row in enumerate(await self.ctx.economy.top(limit=10), start=1):
    member = guild.get_member(row["user_id"])
    ...
```

`currency()` returns what the operator calls the money, set once under
**Settings → Main** and shared by every plugin so a shop and a game do not
invent two different names for the same coins.

```python
money = await self.ctx.economy.currency()
f"{money['symbol']} {balance} {money['name']}".strip()   # "🪙 250 coins"
```

`symbol` may be a plain emoji, a server one in Discord's `<:name:id>` form, or
empty. `name` always has something in it, falling back to "coins".

### `ctx.services`

Start and address a sidecar container you declared in the manifest. See
[Sidecar services](#sidecar-services).

### `ctx.add_endpoint(method, path, handler)`

Expose an HTTP endpoint at `/api/plugin/<id><path>`, behind the dashboard's
login. For settings a generated form cannot express. The handler takes an
`aiohttp.web.Request`; returning a dict is shorthand for a JSON response.
Removed automatically when the plugin unloads.

On a bot added from the home page the address starts with `/bots/<bot id>`.
`add_endpoint` returns the right one, and `doppler.call` in a plugin page uses it.

Everyone who may open your page can call all of your endpoints: owners, managers,
and the moderators an owner chose it for. Do not return keys or passwords from
one; say whether they are set instead.

```python
async def list_items(self, request):
    return {"items": [...]}

self.ctx.add_endpoint("GET", "/items", self.list_items)
```

> **Trusted sources only.** The endpoint answers on the dashboard's own origin
> with the operator's session attached, so it is not granted to code whose
> author has not been vouched for. Raises `PermissionError` otherwise — catch it
> and carry on if the rest of your plugin works without the page.

### `ctx.add_public_endpoint(path, handler)`

*Since plugin API 2.6.* Something your public page can read, without a login. See
[Public pages](#public-pages).

### `ctx.request_user(request)`

*Since plugin API 2.5.* Who is signed in to the dashboard, inside an endpoint's
handler. Use it to record who did something, instead of "Dashboard".

| Field | |
| --- | --- |
| `id` | Their Discord user id, an `int`. |
| `name` | Their display name as of their last login. |
| `role` | `"owner"`, `"manager"` or `"moderator"`. |

It is `None` while login has not been set up, so keep a fallback:

```python
async def close_ticket(self, request):
    user = self.ctx.request_user(request)
    closed_by = user.name if user else "Dashboard"
    ...
```

To change an existing plugin, set `api_version` to `2.5` and do this in each
endpoint that writes "Dashboard" somewhere. Pages need no changes: the dashboard
adds the person to every `doppler.call` itself, and a page cannot alter it. A
plugin that does nothing keeps working as before.

- **Store the id, not only the name.** Names change, and two people can share one.
- **The name is free text.** Escape it in HTML, and in Discord messages use
  `discord.utils.escape_markdown(user.name)`, or mention them with `<@id>`.
- **They may not be in the selected server.** `guild.get_member(user.id)` can be
  `None`.
- **Check `role` to keep an action from moderators.** Everyone who may open your
  page can call all of its endpoints.

### `ctx.data_dir` · `ctx.savedata_dir`

`data_dir` is a private folder for your files, created on first use. Each bot
running your plugin has its own.
`savedata_dir` is the folder all of this bot's plugins share — only for data you
deliberately share with the dashboard. The main bot's also contains the other
bots' folders, under `bots/`, so do not walk it.

Everything in both, `ctx.db` included, is part of the bot's backup. A restore
swaps it while the bot is stopped, so a plugin only ever sees it change between
two starts. Databases are copied safely while in use, but other files are copied
as they are at that moment: write a new file and rename it over the old one. Put
downloads and caches in a temporary folder instead, or they end up in the backup.

### `ctx.has_plugin(plugin_id, guild=None)`

Whether this bot uses another plugin. True from the first time it is turned on
for this bot until it is uninstalled, so also while it is reloading or switched
off. Since API 2.3.

With a guild (API 2.4), whether it is used in that server. Apart from the main
server, that means switched on there.

```python
if self.ctx.has_plugin("verifier"):
    ...  # leave unverified members alone
```

### `ctx.can_see_presence`

*Since plugin API 2.6.* Whether the bot sees who is online and what they are doing.
That is off unless the operator turns on **Settings → Main Settings → See online
status and activity**, and Discord allows it. While it is off nothing fails: every
member looks offline with no activities, and `on_presence_update` is never called.
So check before relying on it, and say what is missing:

```python
if not self.ctx.can_see_presence:
    return {"error": "Turn on online status for this bot under Settings."}
online = [m for m in guild.members if m.status is not discord.Status.offline]
```

It does not change while your plugin runs, because the bot restarts for it. Discord
sends a presence update for every change of every member, so keep the listener short,
and store no more of it than your plugin needs.

### `ctx.bot` · `ctx.log` · `ctx.manifest`

The `commands.Bot` instance, a logger named `plugin.<id>` that writes to the
dashboard's live log, and your own parsed manifest.

## Drawing images

*Since plugin API 2.6.* Pillow is included, and so are the Noto fonts for most
languages, Chinese, Japanese and Korean, and colour emoji. Do not list Pillow in
`requirements`.

A font only draws the characters it has, and Pillow shows a box for the rest.
`drawing.draw_text` picks a font for each part of the text instead, so use it for
anything a member wrote:

```python
import asyncio
import io

from PIL import Image
from dopplerbot.plugins.api import drawing

def welcome_card(name: str) -> io.BytesIO:
    card = Image.new("RGBA", (800, 240), "#2b2d31")
    drawing.draw_text(card, (400, 120), name, 48, "white", bold=True, anchor="mm", max_width=720)
    file = io.BytesIO()
    card.save(file, "PNG")
    file.seek(0)
    return file

# Drawing takes a while, and the bot waits for it unless it runs in a thread.
file = await asyncio.to_thread(welcome_card, member.display_name)
```

| | |
| --- | --- |
| `drawing.draw_text(image, xy, text, size, fill="white", *, bold=False, anchor="la", max_width=None)` | Draws one line and returns its width. Text wider than `max_width` ends in "…". The anchor is Pillow's: `l`, `m` or `r`, then `a`, `m`, `s` or `d`. |
| `drawing.text_width(text, size, *, bold=False)` | The width it would have. |
| `drawing.font(size, bold=False)` | The main font, for Pillow's own functions. Latin, Greek and Cyrillic only. |

The image has to be `RGB` or `RGBA` for emoji in colour. Line breaks become spaces.

## Python packages

List what you need in `requirements`, the way pip writes it:

```json
"requirements": ["python-slugify>=8", "numpy>=2,<3"]
```

After your plugin is installed, its card has a **Review packages** button. It shows
an owner every package with its version, including what yours depend on, and
installs exactly those once they approve. This is done once for all bots. An
update that needs something new asks again.

- With `api_version` 2.6 or later, your plugin does not start until everything
  is approved, so you can import at the top of `plugin.py`. Older plugins start
  regardless, as before.
- Only packages from PyPI, by name. Links, paths and pip options are refused.
- Only packages with a ready-made build (a wheel) for the bot's Python. Building
  one would run its code during the installation.
- **There is one version of each package**, shared with the bot and all plugins.
  Yours is refused if it needs a different one, so ask for a range rather than an
  exact version.
- What the bot already has is not installed again, but list it if you import it.
- After an update to a package that is in use, the bot has to be restarted. The
  dashboard says so.

## Several servers

*Since plugin API 2.4.* A bot has one main server, and stays out of all others
unless the operator allows several. **A plugin that does nothing about this keeps
working as it always did, in the main server only:** it hears no events from
other servers, its commands are not registered there, and `bot.guilds` contains
just the main one.

To work in every server, set `api_version` to `2.4` and `"per_server": true` in
`plugin.json`, then change these things:

1. **Read settings for the server you are acting in.** `for_guild()` takes a guild
   or its id, and has the same `get`, `set` and `all`.

   ```python
   settings = self.settings.for_guild(member.guild)
   channel_id = await settings.get("channel_id")
   ```

   A value never set in a server is the default you declared, not the main
   server's, whose channels and roles do not exist there. That includes `hidden`
   settings. `for_guild(None)`, and `self.settings` itself, are the main server's.
2. **Mark what belongs to the whole bot as `shared=True`**: API keys, and every
   setting a sidecar reads through `env_from_settings`. It has one value and is
   edited with the main server selected.
3. **Replace `bot.guilds[0]`.** Use the guild of the event. In background tasks go
   through `ctx.guilds`, the servers your plugin is on in, each time the task runs.
4. **Key your data by server.** `ctx.db` and `ctx.data_dir` are the same for all
   servers of a bot, so tables need a `guild_id` column, and existing rows belong
   to the main server. The same goes for anything you keep in memory: caches,
   cooldowns, locks.
5. **Ask for the server in endpoints.** `ctx.request_guild(request)` is the one
   selected in the dashboard, or `None` while the bot is not connected to it.

   ```python
   async def list_items(self, request):
       guild = self.ctx.request_guild(request)
       return {"channel": str(await self.settings.for_guild(guild).get("channel_id"))}
   ```

A plugin is switched on for each server separately and starts out off in a new
one. Where it is off, the bot holds back its events, its commands and the buttons
of views added with `ctx.add_view`. Two things it cannot see, so check
`ctx.active_in(guild)` in them: background tasks, and dynamic items or views you
attach to a message without registering them. `setup()` still runs once per bot,
and switching a server on or off does not call it.

Turning the plugin off with the main server selected stops it everywhere.

## Several bots

One install can run several bots. Each is a process of its own that loads its own
copy of your plugin, with its own settings, `ctx.db`, `ctx.data_dir` and
sidecars. A plugin that keeps everything in those needs no changes. Three things
do mix bots up:

- **Paths of your own.** `savedata/...`, or a file next to your code, is the same
  file for every bot. Use `ctx.data_dir`.
- **`bot.plugins.manifests`.** Plugin files are installed once for all bots, so it
  also lists plugins that only another bot uses. Ask `ctx.has_plugin()` instead.
- **Data you keep elsewhere**, in an online service for example. Include the
  bot's id in the key: `ctx.bot.user.id`, which is known once it has connected.

## Pages

When a generated settings form cannot express your UI, ship an HTML file and
declare it in the manifest. It gets its own link in the dashboard's sidebar,
which appears when the plugin starts and disappears when it stops. Links are
grouped by the manifest's `author`: every page by `Sam` is under "Sam's
Plugins".

```json
"page": {
    "title": "Embed Builder",
    "entry": "page.html",
    "icon": "🛠️"
}
```

The file is served into an iframe with `sandbox="allow-scripts allow-modals"`
and no `allow-same-origin`, so the page runs on an opaque origin. It cannot read
the dashboard's cookies, its DOM, or any dashboard route. Everything it needs
comes through `window.doppler`, injected ahead of your own markup.

`confirm()`, `alert()` and `prompt()` work. Most other things a page cannot do
fail loudly, but these three are the exception worth knowing: without
`allow-modals` a browser makes `confirm()` return `false` and `alert()` do
nothing, with no error either way.

### `doppler.call(method, path, body)`

Calls one of **your** endpoints, declared with `ctx.add_endpoint`. The host
prefixes your plugin id, so a page cannot name another plugin's endpoint or a
dashboard route. Resolves with the decoded JSON, and rejects on any error
response.

```js
const data = await doppler.call('POST', '/save', payload);
```

Since API 2.6 the body can also be a `File` or `Blob`, which is sent as it is
instead of as JSON. Your endpoint gets it with `await request.read()`, and its
type in `request.content_type`. Add anything else it needs to the path, as in
`/image?name=banner`.

```js
await doppler.call('POST', '/image', fileInput.files[0]);
```

A request can be up to 15 MB, which is enough for a 10 MB image inside JSON as
base64. Before API 2.6 it was 1 MB. Check what you receive: the type is whatever
the browser said.

### `doppler.bot()`

The bot's own identity, for pages that preview what a message will look like.
Read-only, and identical for every page, so it comes from the host rather than
each plugin serving its own copy. Resolves with `username`, `global_name` and
`avatar_url` — the last is `null` when the bot has no avatar set.

```js
const bot = await doppler.bot();
nameEl.textContent = bot.global_name || bot.username;
if (bot.avatar_url) avatarEl.src = bot.avatar_url;
```

### `doppler.server()`

The server selected in the dashboard, as `id`, `name` and `is_main`. For showing:
`doppler.call` already passes it to your endpoints. The page is loaded again when
another server is selected. Since API 2.4.

### `doppler.user()`

Who is signed in, as `id` (a string), `name` and `role`, or `null` while login has
not been set up. Only for showing, such as hiding a button from moderators: decide
what is allowed in the endpoint, with `ctx.request_user`. Since API 2.5.

These calls reject rather than resolving with an error body, so
wrap them and keep a sensible placeholder for when they fail.

### Shared styles

*Since plugin API 2.3.* Add `"ui": true` to `page`, and set `api_version` to
`2.3`, to get the dashboard's look and click feedback without writing any CSS.
A page that does not ask for it is left exactly as it is.

```json
"page": { "title": "My Page", "entry": "page.html", "ui": true }
```

Plain `button`, `input`, `select`, `textarea`, `label`, `table` and `fieldset`
elements are styled as they are, and grow to a comfortable size on phones. These
classes do the rest:

| Class | For |
| --- | --- |
| `card`, `head` | A panel, and the title row inside it. |
| `bar`, `actions` | A row of controls: spread to both ends, or side by side. |
| `columns` | Equal columns that stack when there is no room. |
| `tabs` | A row of tab buttons; the one with `aria-selected="true"` is lit. |
| `primary`, `danger` | On a button: the main action, and one that destroys something. `button` makes a link look like one. |
| `field`, `check`, `hint` | A label with its control, a checkbox inside its label, and small print. |
| `table` | A wrapper that lets a wide table scroll sideways. |
| `stack` | On the `<table>`: rows become blocks on phones, labelled by each cell's `data-label`. |
| `badge`, `notice` | A short status and a longer message. Add `good`, `warning` or `error`. |
| `empty` | The text of a list with nothing in it. |

The styles are in a cascade layer, so any rule of your own wins over them.

The page also gets `doppler.ui`:

```js
// Shows a spinner, ignores further clicks until the task ends, then reports the
// outcome. An error the task throws is shown and does not need catching.
saveButton.addEventListener('click', () =>
    doppler.ui.run(saveButton, () => doppler.call('POST', '/save', form), {
        busy: 'Saving...',
        done: 'Settings saved.',   // or a function given the task's result
    }));

doppler.ui.toast('Copied.', 'success');   // 'success', 'error' or 'info'

if (await doppler.ui.confirm({
    title: 'Delete this panel?',
    text: 'Its messages stay in Discord.',
    action: 'Delete',
    danger: true,
})) { /* ... */ }
```

`run` resolves with the task's result, or `undefined` when it failed or was
ignored. Buttons with the same `data-run` value lock together, for example the
save and delete buttons of one item. If you redraw them during a task, call
`doppler.ui.restore()` afterwards so the new ones are locked as well; give each
its own `data-act` so the spinner returns to the right one.

> **Trusted sources only**, for the same reason as `ctx.add_endpoint`: the page
> is rendered by the dashboard for a logged-in operator. A plugin from an
> untrusted source keeps its settings form and simply gets no page.

## Public pages

*Since plugin API 2.6.* A page for people who are not signed in, such as a
leaderboard. Declare it in the manifest, with the same fields as `page`:

```json
"api_version": "2.6",
"public_page": { "title": "Leaderboard", "entry": "public.html", "icon": "🏆", "ui": true }
```

Declaring it publishes nothing. An owner turns it on under your plugin on the
Plugins page, for each server separately, and gets the link to share. It goes away
while the plugin is off.

The page reads its data from endpoints of its own:

```python
async def setup(self):
    self.ctx.add_public_endpoint("/leaderboard", self.leaderboard)

async def leaderboard(self, request):
    guild = self.ctx.request_guild(request)
    if guild is None:
        return {"members": []}
    return {"members": await self.top_members(guild.id)}
```

```js
const { members } = await doppler.call('GET', '/leaderboard?page=1');
```

What you registered with `ctx.add_endpoint` is **not** reachable from it. If both
pages need the same data, register the handler with both.

- **Everyone can read what a public endpoint returns**, also without your page. Pick
  each field on purpose, and leave out what members would not expect to be public.
- **Only read.** Requests are always `GET`, without a body, and a handler must not
  change anything. `ctx.request_user(request)` is always `None`, which does not mean
  that login is not set up, so never decide on it what someone may do.
- **Do not trust the query.** `request.query` comes from strangers. Check numbers and
  limit how much one request can ask for.
- **Answers are reused for 15 seconds** for everyone who asks for the same address.
  A visitor who asks too often gets an error, which `doppler.call` rejects with.
- An error in a handler goes to the log. The visitor only sees "Something went wrong."

In the page, `doppler.bot()`, `doppler.server()` and, with `"ui": true`, `doppler.ui`
work as they do in a dashboard page. `doppler.user()` is always `null`, and
`doppler.isPublic` is `true`, so one file can serve as both pages. The page opens in a
tab of its own, on an opaque origin: no cookies, no `localStorage`, and no form
submits or `confirm()`. Use a button's click event instead of a form's submit.
Names are free text, so put them in the page with `textContent`.

> **Trusted sources only**, as for `ctx.add_endpoint`.

## Sidecar services

A plugin that needs a service of its own declares it in the manifest. The
broker — the only component with access to Docker — reads that declaration
itself and starts the container. Your code only ever names a service; it cannot
describe one.

```json
"services": [
    {
        "name": "lavalink",
        "image": "ghcr.io/lavalink-devs/lavalink:4",
        "port": 2333,
        "memory_mb": 700,
        "env": { "_JAVA_OPTIONS": "-Xmx500m" },
        "env_from_settings": { "LAVALINK_PASSWORD": "lavalink_password" },
        "files": { "lavalink.yml": "/opt/Lavalink/application.yml" }
    }
]
```

`image` must pin a tag or digest, and `port` is reachable inside the bot's
network only.

```python
service = await self.ctx.services.start("lavalink")
service["uri"]   # http://doppler_plg_<plugin>_<service>:<port>, plus the bot's id for an added bot
await self.ctx.services.wait_until_ready("lavalink")   # the port takes time to open
```

The broker fixes everything else, and a manifest cannot ask otherwise:

- never privileged, all capabilities dropped, `no-new-privileges`
- no ports published to the host — reachable only from the bot
- the only mounts are read-only files from inside your own plugin folder
- a memory cap, and an image that must pin a tag or digest

> **Trust gate.** Sidecars start only for a plugin the broker installed from a
> source the operator marked trusted. A plugin copied in by hand still loads and
> runs, but gets no containers — there is no record of where it came from.

## Publishing

A source is a GitHub repository and branch holding one folder per plugin,
plus an `index.json` at the root that the browser reads. Add it under
**Plugins → Sources**; it starts untrusted.

```
index.json
me/plugins/
    my_plugin/
        plugin.json
        plugin.py
```

```json
{
    "name": "My plugins",
    "plugins": [
        {
            "id": "my_plugin",
            "path": "me/plugins/my_plugin",
            "name": "My Plugin",
            "version": "1.1.0",
            "api_version": "2.5",
            "description": "...",
            "icon": "🧩",
            "services": [],
            "changes": {
                "1.1.0": ["Added a button to close all tickets.", "Fixed the date in reminders."],
                "1.0.1": "Fixed a crash when a channel was deleted."
            }
        }
    ]
}
```

`path` says where the plugin's folder is, and the folder must be named after
its id. Leave `path` out and the folder is expected at the root, `my_plugin/`.
Only plugins listed in `index.json` can be installed.

### Updates

When `index.json` offers a newer `version` than the one installed from that source,
owners see it on the plugin's card, with a button to update. Raise the version in
`plugin.json` and `index.json` together: the notice compares the installed
`plugin.json` with `index.json`, so if only one is raised it never shows, or never
goes away.

Versions made of numbers, such as `1.10.2`, are compared as numbers. For anything
else, any difference counts as an update.

- `changes` is optional, and says what is new: for each version a text, or a list of
  texts. Everything after the installed version is shown, so keep the older entries.
  It is plain text. A Doppler before API 2.6 ignores it.
- `api_version` in `index.json` is optional too. With it, someone whose Doppler is too
  old for the update is told so instead of being offered the button.

An update is only put in place if its `plugin.json` is valid and fits the bot's plugin
API. Otherwise the installed version stays. After an update or a reload, the plugin's
[page](#pages) loads again by itself for whoever did it, and anyone else who has it
open gets a Refresh button within a minute.

## What plugins may do

Worth stating plainly, because the API's shape suggests more separation than
actually exists.

**Actually enforced**

- No access to Docker: the bot container has no socket.
- `config/`, `plugins/` and `packages/` are read-only, so a plugin cannot mark its own source
  trusted or rewrite another plugin's files.
- The broker adds and trusts sources, installs plugins and approves packages only
  for the dashboard, not for anything in the bot container.
- Sidecars are refused to plugins from untrusted sources.
- The AI provider's key is held outside this process; you get generated text,
  never the credential.
- Of the project folder, the bot container only has its own code, `config/`,
  `plugins/` and `packages/`, all read-only, and `savedata/` and `logs/`. Keep files
  in `ctx.data_dir`: what is written anywhere else is lost with the container.
- The dashboard's session secret and OAuth client secret are not in the bot
  container.

**Not enforced**

- Plugin code runs in the bot's own process. Settings namespacing is a
  convention, not a barrier — the database can be opened directly.
- The Discord bot token is readable, because discord.py holds it to keep the
  gateway open.
- Arbitrary code, files and network access, as the bot's own user.
- The bot tells the dashboard who administers the main server. A plugin could change
  that answer, so that its author can log in with their own Discord account as an owner.

So installing a plugin means trusting its author, the same way installing a
package does. The trust flag decides whether a plugin may additionally run
containers; **it is not a sandbox.**
