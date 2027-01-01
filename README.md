# Doppler

**Version 0.5.0** · [Changelog](CHANGELOG.md) · [Plugin API 2.6](documentation.md)

Doppler is a self-hosted, open-source Discord bot with a web dashboard for configuration — no code editing or redeploys needed for day-to-day settings changes.

![A bot's Stats page: Restart and Stop buttons, bot status, host load and the live log, with plugin pages in the sidebar](docs/stats-page.png)

## Contents

- [What Doppler is](#what-doppler-is) — [the bot](#the-bot) · [available plugins](#available-plugins)
- [The dashboard](#the-dashboard) — [home page](#home-page) · [a bot's pages](#a-bots-pages) · [settings](#settings) · [on a phone](#on-a-phone)
- [Plugins](#plugins) — [provider credentials](#provider-credentials) · [sources and trust](#sources-and-trust) · [sidecar containers](#sidecar-containers)
- [Requirements](#requirements)
- [Quick start (Docker)](#quick-start-docker)
- [Running several bots](#running-several-bots)
- [Staff](#staff)
- [Public pages](#public-pages)
- [Activity](#activity)
- [Backup and restore](#backup-and-restore)
- [Configuration](#configuration)
- [Common commands](#common-commands)
- [Writing a plugin](documentation.md) — the API reference
- [Changelog](CHANGELOG.md)

## What Doppler is

**Doppler ships empty.** The bot itself hosts plugins and little else: everything
you would call a feature is installed from a source through the dashboard's
**Plugins → Browse** tab, then enabled, configured and reloaded from **Plugins →
Installed**. Reloading swaps a plugin's code *without restarting the bot*.

The official plugins live in a separate repository,
[omka-1337/doppler-plugins](https://github.com/omka-1337/doppler-plugins), configured
as a trusted source out of the box.

### The bot

- 🏠 **Several bots, one install** — the home page lists every bot, and adds,
  starts, stops and removes them. Each has its own servers, settings and log; see
  [Running several bots](#running-several-bots).
- 🎨 **Bot profile** — change a bot's name, picture, banner and description under
  Settings → Profile, with a preview, instead of in the Developer Portal.
- 🧩 **Plugin host** — install, enable, configure and reload plugins while the
  bot stays connected. Each plugin declares its settings in code and the
  dashboard generates the form; see [documentation.md](documentation.md).
- 📊 **Web dashboard** — live bot stats and log, a plugin browser, and generated
  settings forms, on a computer or a phone. Channel, category and role settings
  are pickers filled from your server, not boxes for an id. See
  [The dashboard](#the-dashboard).
- 🩺 **Diagnostics report** — one file with versions, plugin state, sidecar
  containers and the current log, for attaching to a bug report. Secret values
  are replaced with their length.
- 🔐 **Dashboard login** — with a Discord account. The home server's owner and
  Administrators have full access; others can sign up and get in once approved,
  with a role that limits them. See [Staff](#staff). Set up during first run
  rather than being optional, so a fresh install is never briefly open.
- 🤖 **AI provider** — the provider, its API key and the model are the bot's
  settings, shared by every plugin that uses a model. The key is held by the
  broker, outside the process plugins run in.
- ℹ️ **`/bot-info`** — the bot's one command: bot version, plugin API version
  and every running plugin with its own version.

### Available plugins

| Plugin | What it does |
| --- | --- |
| 📻 **Music** | `/play` with a queue and on-message controls (pause, skip, stop, loop, queue). Runs on [Lavalink](https://github.com/lavalink-devs/Lavalink) via [wavelink](https://github.com/PythonistaGuild/Wavelink), started automatically as a sidecar container. Several worker bot accounts can play in different voice channels at once, managed from the plugin's own dashboard page. |
| 🤖 **AI Chat** | Mention the bot and it replies. The persona name, system prompt, language and tone are the plugin's settings; the provider and key belong to the bot. |
| 🌐 **Message Translation** | Right-click a message → Apps → Translate. Free and keyless by default, or switched to the bot's AI provider for better idiom. |
| 🔊 **Temporary Voice Channels** | Joining a hub channel creates a private voice channel for that member, with buttons to rename it, set a limit, change the bitrate, lock it and let specific people in. |
| 🛡️ **Moderation** | `/kick`, `/ban`, `/unban`, `/mute`, `/unmute`, `/warn`, with role-hierarchy checks and an optional mod-log channel. |
| 🛠️ **Embed Sender** | Build Components V2 messages visually — independent cards with text, images, thumbnails and link buttons — then send them with `/embed <name>`. The builder is the plugin's own page, rendered in a sandboxed frame. |
| 🛡️ **Server Protect** | Raid and alt mitigation. Checks each new member's account age on join, and reacts to join bursts with an admin-gated alert or an automatic lockdown. |

A plugin from a trusted source can also add its own page to the dashboard's sidebar, which
is how the music and embed pages get there.

## The dashboard

### Home page

![The home page: a card for each bot with its status, server and buttons, and links to Staff and Activity](docs/home-page.png)

The dashboard opens on a list of your bots. Each card shows whether the bot is
online, which server it is in and how many plugins are running, with buttons to
start, restart, stop or open it. Bots you added can also be removed here.

**Add a bot**, **Staff** and **Activity** are at the top, for owners only. A count
next to **Staff** says how many people are waiting for approval.

### A bot's pages

Opening a bot shows its own sidebar:

| | |
|---|---|
| **Server** | Chooses which server you are looking at. Only there when the bot is in several |
| **Stats** | Status, uptime, latency, host CPU and RAM. Owners also get Restart and Stop, the live log and the diagnostics download |
| **Plugins** | **Installed** turns plugins on and off and holds their settings, **Browse** installs new ones, and **Sources** lists where they come from |
| **Settings** | The bot itself; see [below](#settings) |
| **Activity** | The [activity history](#activity) of this bot |
| **Plugin pages** | Pages that plugins add, grouped by author, such as "Sam's Plugins". Each group can be closed |

When a plugin has a newer version, a count appears next to **Plugins**, and its card
lists what changed next to an **Update** button. Updating does not restart the bot.

Moderators and managers see only the parts their role allows; see [Staff](#staff).

### Settings

![Settings, Profile: the bot's name, description, picture and banner next to a preview](docs/profile-page.png)

| | |
|---|---|
| **Main Settings** | The main server, the currency's symbol and name, and whether the bot sees members' online status and activity |
| **Profile** | The bot's name, description, picture and banner, with a preview |
| **Servers** | Lets the bot be in several servers, and lists the ones it is in |
| **AI Provider** | The provider, its key and the model, shared by every plugin that uses one |
| **API & System** | The bot token, and for the main bot the OAuth2 client secret |
| **Backup** | Saves and restores the bot's settings and plugin data; see [Backup and restore](#backup-and-restore) |

### On a phone

The same dashboard works on a phone. The sidebar becomes a menu behind the ☰ button.

<img src="docs/phone.png" width="520" alt="The dashboard on a phone: the Stats page, and the same page with the menu open">

## Plugins

![The Plugins page: installed plugins with their version, state and a reload button, one of them with an update available](docs/plugins-page.png)

A plugin is a self-contained folder holding a `plugin.json` manifest and its Python code. Installed plugins land in `plugins/` at the repo root, which the broker writes, the bot only reads, and git ignores — so they survive an image rebuild and never end up in your commits.

```
plugins/my_plugin/          # installed plugins; the broker writes this
├── plugin.json             # id, name, version, api_version, description, icon
└── plugin.py               # a subclass of dopplerbot.plugins.api.Plugin
```

(`dopplerbot/plugins/` is the plugin *system* — the loader, the manifest parser
and the `api` module plugins import. No plugin lives there.)

Settings are key/value; a plugin that needs real tables gets its own SQLite
database at `savedata/plugins/<id>/data.db` through `ctx.db`, and creates its
schema itself. Nothing is shared with the core database or with other plugins.

```python
from dopplerbot.plugins.api import Plugin, PluginSetting, SettingType

class MyPlugin(Plugin):
    SETTINGS = (
        PluginSetting("api_key", SettingType.SECRET, label="API key"),
        PluginSetting("channel_id", SettingType.CHANNEL, default=0),
    )

    async def setup(self):
        await self.ctx.add_cog(MyCog(self))
```

A plugin declares its settings in code and the dashboard generates the form from that declaration — there is no dashboard code to write per plugin. Those settings are namespaced to the plugin's id, so two plugins can both use a key like `channel_id` without colliding, and a plugin reads and writes only its own keys: it has no path through this API to the bot token, the session secret, or another plugin's settings. Reading or writing a key the plugin didn't declare is an error, which turns a typo into a visible failure instead of a setting that silently never applies.

That last point is a namespace boundary, not a sandbox — a plugin is Python running in the bot's own process. **Installing a third-party plugin means running third-party code**, so only install plugins you trust.

Cogs and persistent views registered through `self.ctx` are removed automatically when the plugin is unloaded, which is what makes the dashboard's **Reload** button able to swap a plugin's code in place while the bot stays connected.

The full reference is in [documentation.md](documentation.md); a running dashboard serves the same thing at **/docs/plugins**, filled in with the API version that install implements.

### Provider credentials

The AI provider and its key are configured once, under **Settings → AI
Provider**, and shared by every plugin that uses a model — so a key is never
pasted into more than one place, and switching model is one change rather than
one per plugin. Translation is the translator plugin's own business: keyless by default, and
switchable to the same AI provider from the plugin's settings.

They are held by the **broker**, in a `secrets/` volume that no other container
can see, and the broker never hands a value back. The bot container is not given
the project folder either, only its own code and the plugins (read-only) and
`savedata/` and `logs/`, so a plugin cannot get at the keys by changing the
dashboard's code or anything else that runs outside the bot. A plugin asks
for the result:

```python
reply = await self.ctx.ai.complete(system_prompt, prompt)
```

The call is made on the broker's side, so the credential never enters the
process plugin code runs in. That is a real boundary, unlike the settings
namespacing, which is a convention: a plugin can read the bot's database
directly if it wants to.

**What is still reachable from a plugin**, and cannot be moved without a much
larger redesign:

- `DISCORD_BOT_TOKEN` — discord.py holds it in memory to keep the gateway open.
  A plugin can read it, and with it do anything the bot can do. This is the
  hard floor of running plugins in the bot's process.
- The music plugin's Lavalink password and YouTube refresh token, because
  `wavelink` connects from the bot's process.

So installing a plugin still means trusting it. What this buys is that the
provider keys are no longer part of what you hand over.

### Sources and trust

Plugins are installed from *sources* — a GitHub repository and branch holding
one directory per plugin plus an `index.json` catalogue that says where each one is. There is exactly one
place plugins live, `plugins/`, and only the broker writes it. `config/sources.json`
lists them:

```json
{
  "sources": [
    {
      "name": "doppler-official",
      "repo": "omka-1337/doppler-plugins",
      "branch": "main",
      "trusted": true
    }
  ]
}
```

A newly added source is **untrusted** until you say otherwise, and trust is not
decoration: the broker refuses to start sidecar containers for a plugin that
came from an untrusted source. Only a plugin the broker itself installed from a
currently-trusted source qualifies — a directory dropped into `plugins/` by hand
still loads and runs, but gets no containers, because there is no record of
where it came from.

`config/`, `plugins/` and `packages/` are mounted **read-only into the bot container** and
writable only in the broker. That is what makes the flag mean anything: plugin
code runs inside the bot's process, so if it could write `sources.json` it
could mark its own source trusted, and if it could write `plugins/` it could
overwrite a trusted plugin's code. Both are enforced by the mount, not by a
check in the code — a plugin trying it gets `Read-only file system`.

Asking the broker to do it does not work either. Adding, trusting or removing a source,
installing plugins and approving packages take a token that only the dashboard can
read. From the bot container, the broker accepts only what plugins need: generated
text, and starting and stopping sidecars.

### Sidecar containers

A plugin that needs a service of its own — the music plugin needs Lavalink —
declares it in its manifest:

```json
"services": [
  {
    "name": "lavalink",
    "image": "ghcr.io/lavalink-devs/lavalink:4",
    "port": 2333,
    "memory_mb": 700,
    "env_from_settings": { "LAVALINK_PASSWORD": "lavalink_password" },
    "files": { "lavalink.yml": "/opt/Lavalink/application.yml" }
  }
]
```

`await self.ctx.services.start("lavalink")` then brings it up and returns its
address. A separate `broker` container is the only part of the stack with
access to the Docker socket; **the bot deliberately has none**, because the bot
is where plugin code runs, and the Docker socket is equivalent to root on the
host.

The broker reads the manifests itself, from a read-only mount of the project,
and the bot can only name a service — never describe one. Everything about the
container comes from the manifest as the broker read it: the image (which must
pin a tag or digest), a memory cap, no published host ports, no capabilities,
`no-new-privileges`, and read-only file mounts that may only come from inside
the plugin's own folder. The one thing a plugin fills in is the *values* of
environment variables its manifest already declared under `env_from_settings`.

This bounds the damage; it does not make untrusted plugins safe. A plugin's
Python still runs inside the bot's process. What it buys is that "this plugin
needs a container" no longer means "this plugin gets root on the host".

**One server, unless you allow more.** The first server a bot joins becomes its main server (stored as `home_guild_id` under Settings → Main), and it leaves any other. To use it in several, turn on **Settings → Servers → Allow several servers**. A menu then selects the server, and each has its own plugin switches and settings. Plugins start turned off in a new server, and only those made for it can be turned on outside the main one. Full access to the dashboard is only ever checked against the main server; see [Staff](#staff).

## Requirements

- Docker and Docker Compose
- A Discord bot application ([Discord Developer Portal](https://discord.com/developers/applications)) with the **Message Content** privileged intent enabled (AI chat reads messages from the gateway)
- The OAuth2 **Client Secret** from the same application, and each address you open the dashboard from registered under **OAuth2 → Redirects**. Both are needed to finish first-run setup.
- Optional, depending on which plugins you install:
  - An API key for whichever AI provider you pick: [Gemini](https://aistudio.google.com/apikey), [DeepSeek](https://platform.deepseek.com/api_keys), or [OpenAI](https://platform.openai.com/api-keys). AI chat needs one; translation can use it instead of the keyless backend.
  - For plugins that show who is online: the **Presence Intent** privileged intent, and then **Settings → Main Settings → See online status and activity**. It is off by default, and without the intent the bot starts without it
  - For **Server Protect**: the **Server Members Intent** privileged intent (needed to detect joins at all)

## Quick start (Docker)

```bash
git clone https://github.com/omka-1337/doppler.git
cd doppler
./doppler start
```

`./doppler start` creates `.env` from `.env.example` (with a random `LAVALINK_PASSWORD`) if one doesn't exist yet, then builds and starts the three containers: the bot, the web dashboard, and the broker. Lavalink is not among them — the broker starts it when the music plugin asks for it.

Once it's running:

1. Open `http://localhost:8000` (or `http://<your-server-address>:8000`). Everything
   redirects to a first-run setup page until the bot is configured.
2. Paste your **bot token** and **OAuth2 client secret**. Both are verified against
   Discord before they can be saved, and the page shows the redirect URI you need to
   register under **OAuth2 → Redirects**.
3. Saving takes you to the Discord login. The bot container picks up the token on its
   own — no manual restart.
4. Invite the bot to your server using the OAuth2 URL from the Developer Portal
   (scopes: `bot`, `applications.commands`). The first server it joins becomes its home.

The client secret is required rather than optional: dashboard login is set up before
the dashboard is ever reachable, so a fresh install is never briefly open.

No `docker`/`docker compose` on the CLI required beyond the initial `./doppler start` — everything else (installing and enabling plugins, their settings, the AI provider and key, embed templates, music worker bots) is managed from the dashboard.

### Without the script

```bash
cp .env.example .env
# fill in LAVALINK_PASSWORD yourself, or leave it and set it later
docker compose up -d --build
```

## Running several bots

The dashboard opens on a home page listing every bot. **Add a bot** asks for the
token of another Discord application, checks it with Discord and starts it; no
container needs restarting. Each added bot needs the same two privileged intents
as the first: **Server Members** and **Message Content**.

| | |
|---|---|
| **Separate for each bot** | Home server, which plugins are on and their settings, plugin data, sidecar containers, log |
| **Shared by all of them** | Installed plugin files, plugin sources and their trust, the AI provider and its key, dashboard login |

- The bot from first-run setup is the **main bot**. Its server decides who has
  full access to the dashboard, and so to every bot, also while it is stopped. It
  cannot be removed. [Staff](#staff) only see the bots chosen for them.
- A plugin is installed once for everyone, but turned on only for the bot you
  installed it from. Uninstalling it removes it from all of them.
- Two bots running the music plugin each start their own Lavalink, with its own
  memory allowance.
- Removing a bot deletes its token and keeps its settings in
  `savedata/bots/<application id>/`, so adding it again restores them.
- Every bot is a separate process in the same container. That keeps them from
  affecting each other by accident, but a plugin running in one can read the
  others' data, tokens included.

## Staff

Others can use the dashboard without being an administrator of your server. They
sign in with Discord, choose **Ask for access**, and can do nothing until an owner
approves them under **Staff** on the home page, with a role and the bots it is for.

![The Staff page: one person waiting for approval, and two staff members with their roles](docs/staff-page.png)

| | Moderator | Manager | Owner |
| --- | --- | --- | --- |
| Status page | ✓ | ✓ | ✓ |
| Plugin pages, such as tickets | the chosen ones | all | all |
| Turn plugins on and off, change their settings | | ✓ | ✓ |
| Keys and passwords in plugin settings | | | ✓ |
| Turn public pages on and off | | | ✓ |
| Install plugins, bot settings, tokens, AI keys, log, backups | | | ✓ |
| Add bots, approve staff, see the activity history | | | ✓ |

- **Owners** are the owner and the Administrators of the main bot's main server.
  That comes from Discord, is checked again every minute, and is not on the list.
- A role covers every server a bot is in.
- A plugin's own page shows whatever the plugin put on it, its settings included,
  to everyone who may open it. Choose a moderator's pages with that in mind.
- Changing or removing someone takes effect right away. Someone declined cannot
  ask again until you allow it, and **Let people ask for access** turns sign-up
  off altogether.
- The list is in `savedata/staff.json` and not part of a backup.

## Public pages

A plugin can offer a page that anyone can open without logging in, such as a
leaderboard. It is off until an owner turns it on under the plugin on the
**Plugins** page, which then shows the link to share.

- Each server has its own page, link and switch. Turning the plugin off, or
  uninstalling it, takes its page away too.
- Visitors can only read. The page cannot use the dashboard, even when a signed-in
  owner opens it, and only plugins from a trusted source can have one.
- One visitor gets 120 requests a minute, and answers are reused for 15 seconds, so
  a busy page does not slow the bot down.
- Search engines are asked not to list it. Anyone who has the link can still pass it
  on, and it shows whatever the plugin puts on it, such as members' names.
- The link has the address of your dashboard in it. People outside your network can
  only open it if they can reach that address. A reverse proxy may let through just
  `/public/` and `/static/`.
- Which pages are on is part of a backup, so restoring one can turn them on again.

## Activity

**Activity** on the home page lists who changed what in the dashboard, and when: bots,
plugins and their settings, servers, staff, tokens, sources and backups. Only owners
can open it.

![The Activity page: changes listed by time with who made them, and filters for person and bot](docs/activity-page.png)

- For switches, numbers and menus it has the old and the new value. For anything else,
  such as texts, channels and keys, it only says that it changed.
- Actions on a plugin's own page appear as "Used Tickets" with the address of the
  action, because only the plugin knows what it did. The same action by the same
  person is listed once a minute at most.
- What people do in Discord itself, such as using a command, is not in it.
- It is in `savedata/history.jsonl`, not part of a backup, and cannot be cleared from
  the dashboard. The oldest entries go once there are many thousands, at 4 MB.

## Backup and restore

Each bot has a **Backup** section under Settings.

- A backup is one file with the bot's settings, which plugins are on, and all of
  its plugins' databases and files. It can be made while the bot is running.
- Plugins can store keys of their own, such as music worker tokens, so the whole
  file is encrypted with a password you choose. There is no way to open it
  without that password.
- Not in the file: the Discord bot token, the client secret, the AI provider
  keys, the staff list, the activity history, which servers the bot may stay in, and the plugins'
  code. A plugin that is missing after a restore finds its data again once it is
  installed.
- Restoring replaces everything a backup covers and restarts the bot. What was
  there before is kept until the next restore, so the last one can be undone.
  That copy takes up disk space, in `savedata/restore/`.
- A backup can be restored onto a different bot or install, for example to move
  to another server. Channel and role settings still name the old Discord
  server's channels and roles unless the bot is in the same one.

## Configuration

| `.env` variable | Required | Notes |
|---|---|---|
| `DISCORD_BOT_TOKEN` | Yes | Normally entered during first-run setup rather than by hand |
| `GEMINI_API_KEY` | No | Seeded into the broker's credential store on first run; after that the dashboard owns it |
| `LAVALINK_PASSWORD` | For music | Auto-generated by `./doppler start`, then seeded into the music plugin's settings, which is what the Lavalink container is started with |
| `YOUTUBE_OAUTH_REFRESH_TOKEN` | No | Optional, for YouTube playback on the main bot; fill in via the dashboard's Music settings, separately for each added bot |
| `DISCORD_CLIENT_SECRET` | Yes | From the Developer Portal application's OAuth2 page. Normally entered during first-run setup rather than by hand |
| `SESSION_SECRET_KEY` | No | Generated and saved automatically on first run; don't set it yourself |
| `DASHBOARD_LOGIN_REQUIRED` | No | Saved automatically once logging in to the dashboard is set up, so that it stays required; don't set it yourself |

Everything else — which plugins are installed and enabled, their settings, the AI provider and its key, music worker bot tokens — lives in the SQLite database (`savedata/bot.db`, or `savedata/bots/<application id>/bot.db` for an added bot) and the broker's store, and is edited entirely through the web dashboard. Embed templates and their uploaded images are stored in `savedata/embeds/`.

## Common commands

```bash
./doppler start     # first run / start the stack
./doppler stop      # stop all containers
./doppler restart   # restart all containers
./doppler update    # pull the latest release, rebuild, restart
./doppler status    # show container status
./doppler logs      # follow all logs (./doppler logs bot for just one service)
```

## Disclaimer

The project was created with significant help from an AI assistant (Claude Code). However, the concept itself, as well as the entire design and functionality were conceived and tested by me.

## License

[GNU AGPL v3](LICENSE)
