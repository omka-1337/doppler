# Changelog

Doppler's own version. The plugin API is versioned separately — a plugin
declares the API it targets in its `plugin.json`, and that contract changes
much less often than the bot around it.

## Unreleased

### Added

- Python packages for plugins. A plugin that needs some shows a **Review packages**
  button; an owner sees every package and version first, and nothing is installed
  before they approve. Needs `./doppler update`, since both images change.
- Plugin API 2.6: `drawing.draw_text()` writes in most languages and with emoji.
  Pillow and the Noto fonts are included, which adds about 150 MB to the bot's
  image. Plugins that target an older version keep working unchanged.
- Update notices. When a plugin's source has a newer version, owners see a count next
  to Plugins and, on the plugin's card, what changed and an Update button. Sources
  describe their changes in `index.json`; see Publishing in the plugin reference.
- Updating or reloading a plugin also refreshes its page, without reloading the
  dashboard. Anyone else who has the page open is offered a Refresh button.
- Public pages, such as a leaderboard, that anyone with the link can open without
  logging in. They are read-only, limited in how often they can be loaded, and off
  until an owner turns one on under the plugin on the Plugins page. Plugins offer one
  with plugin API 2.6: `public_page` and `ctx.add_public_endpoint()`. All others keep
  working unchanged. Update the bot and the dashboard together, as `./doppler update` does.
- An Activity page, linked from the home page and each bot's sidebar, says who changed
  what in the dashboard and when. It can be filtered by person and bot, and is for
  owners only. Tokens, keys and texts are never in it, only that they changed. Plugins
  need no update: using an action on a plugin's page is recorded by its address.
- Staff accounts. Anyone can sign in with Discord and ask for access; an owner
  approves them on the new Staff page and makes them a moderator, who only opens
  chosen plugin pages, or a manager, who also changes plugin settings. Neither can
  see tokens or the log, or install plugins. The main server's owner and
  administrators keep full access and have nothing to set up. Update the bot and
  the dashboard together, as `./doppler update` does.
- A bot's name, picture, banner and description can be changed under **Settings →
  Profile**, with a preview. Discord limits how often a name can change; that is
  shown next to the name, and the other changes are still saved.
- A bot can be in several servers, each with its own plugin switches and settings.
  It is off by default, under Settings → Servers, and then nothing changes: the bot
  leaves every server but its main one. Plugins start turned off in a new server.
- Plugin API 2.6: a plugin's settings can hold several channels, categories or
  roles, a colour, and an uploaded image, and can be grouped in sections. Plugins
  have to be updated to use them; all others keep working unchanged.
- Images up to 10 MB can be uploaded to a plugin; before, the limit was 1 MB for
  the whole request. `doppler.call` in a plugin page can send a file as it is.
- A switch under Settings → Main Settings lets a bot and its plugins see members'
  online status and activity. It is off by default and also needs the Presence Intent
  in Discord's Developer Portal. That is checked first, so it cannot keep the bot
  offline.
- Plugin API 2.6: `ctx.can_see_presence` tells a plugin whether that switch is on. All
  others keep working unchanged.
- Plugin API 2.5: `ctx.request_user()` tells a plugin's endpoint who is signed in,
  and `doppler.user()` tells its page, so an action can show a name instead of
  "Dashboard". Plugins have to be updated to use it; all others keep working
  unchanged.
- Plugin API 2.4: settings per server, for plugins that declare `per_server`. All
  others keep working unchanged, in the main server only.
- The main bot can be started, stopped and restarted, on the home page and on its
  Stats page. Owners can still log in while it is stopped.
- A home page listing every bot, where bots are added, started, stopped,
  restarted and removed. One install can now run several, each with its own
  server, plugin settings, sidecar containers and log. A bot's dashboard is at
  `/bots/<id>`; an existing install keeps its data and becomes the main bot.
  Upgrading needs `./doppler update`, since the bot and broker images both change.
- Plugin API 2.3: `ctx.has_plugin()` tells a plugin whether its own bot uses
  another plugin. The installed files are shared by every bot, so looking in
  `bot.plugins.manifests` also finds what was installed for a different one.
  Plugins targeting an earlier 2.x keep loading unchanged.
- Plugin API 2.3: a plugin page can ask for the dashboard's own buttons, tables,
  forms and click feedback with `"ui": true`. Existing pages are unchanged.
- The dashboard works on phones: the menu slides out, plugin pages use the full
  screen, and forms, lists and dialogs fit and are easy to tap.
- Backup and restore, under Settings → Backup: one encrypted file with a bot's
  settings and everything its plugins store. A restore shows what is in the file
  before anything changes, and can be undone. Tokens and keys that belong to the
  install are never in the file. Needs `./doppler update`, for a new dependency.
- Plugin API 2.2: `ctx.economy`, a wallet per member shared by every plugin.
  `balance`, `add`, `take`, `transfer`, `top` and `set`, with the affordability check
  inside the write so two plugins spending at once cannot overdraw. Bots have
  no wallets. Plugins targeting an earlier 2.x keep loading unchanged.
- A currency symbol and name under **Settings → Main**, read by plugins through
  `ctx.economy.currency()`. A server emoji pasted as `<:name:id>` is previewed
  in the field, since that syntax means nothing to a browser on its own.
- `./doppler`, replacing the makefile: `start`, `stop`, `restart`, `status`,
  `logs [service]`, `update`.
- Issue forms for bug reports and feature requests, the bug form asking for the
  diagnostics report.
- Tests, run by GitHub Actions on every push and pull request: plugin
  manifests, installing from a source, wallets (including spending from two
  places at once), and shellcheck on `./doppler`. `pip install -r
  requirements-dev.txt`, then `pytest`.
- A catalogue entry may say where its plugin is with `path`, so a source can
  group plugins by author (`doppler/plugins/music`). Without it the plugin is
  expected at the root, as before.

### Changed

- A plugin whose `plugin.json` is invalid or needs a newer plugin API is no longer
  installed. Before, it replaced a working version and then failed to load.
- Someone who stops being an administrator of the main server loses access within a
  minute. Before, they kept it until they logged out.
- Navigation moved from the top bar to a sidebar on the left. Plugin pages are in
  collapsible groups named after their author, such as "Sam's Plugins". Each tab
  has its own address, so a reload stays on it and the back button works.
- Buttons show that they are working, ignore a second click, and report success
  or the error in a message on the page instead of a browser pop-up.
- Secret fields are revealed by a Show button rather than by hovering.
- The bot container runs a supervisor that keeps one process per bot, and starts
  the first one as soon as setup has saved a token.
- `YOUTUBE_OAUTH_REFRESH_TOKEN` from `.env` only reaches the main bot. It was
  copied into every bot's music settings, and came back after being cleared.
- On a fresh install the bot waits for first-run setup instead of exiting and
  being restarted every few seconds. The internal API is already listening by
  then, so the dashboard can reach it while the token is still being entered,
  and a slow setup no longer fills the log directory with one file per attempt.
- The compose project name is pinned, so renaming the directory no longer
  orphans the running containers.
- The official plugins moved to their own repository,
  [omka-1337/doppler-plugins](https://github.com/omka-1337/doppler-plugins).

### Fixed

- A bot could stay offline after the online status switch restarted it. If a plugin
  was still busy, the old process never ended, so no new one was started. A bot that
  has stopped now ends within seconds, whatever a plugin is doing.
- The broker checks who is asking. Changing sources and their trust, installing
  plugins and approving packages are only accepted from the dashboard.
- The Trusted switch and the Remove and Install buttons did nothing for a plugin
  source with an apostrophe in its name.
- Once logging in to the dashboard is set up, it stays required. `.env` remembers
  this as `DASHBOARD_LOGIN_REQUIRED`.
- The bot container no longer gets the whole project folder, only its own code and the
  plugins, read-only, and `savedata/` and `logs/`. `./doppler update` applies this; keys
  and settings stay as they are. A plugin that kept files outside `ctx.data_dir` and
  `ctx.savedata_dir` loses them when the container is recreated.
- Errors from Gemini's list of models no longer include the request's address.
- A bot invited to its first server while already running only settled there, and
  registered its commands, after a restart.
- A plugin that crashed while starting left its commands, listeners, buttons,
  endpoints, background tasks and containers behind, which could also make the
  next attempt fail. All of it is removed now. Its settings and data are kept.
- Installing a plugin that another bot had already installed left it switched off
  on the bot it was being installed for.
- Enabling a plugin twice could crash it. A plugin whose setup waits on the
  broker takes longer than the dashboard's timeout, so a second click started a
  second load while the first was still running; both passed the "already
  loaded?" check and the second died on `add_cog`. Loading, unloading and
  reloading now take a lock per plugin.
- A slow answer from the bot was reported as "Bot is not reachable", which sent
  people looking in the wrong place. A timeout now says so, and says the work
  may still be in progress.
- The bot reported itself as connected before it had ever connected, because a
  client that has not started is not "closed" either. The setup page waited on
  that flag, so it could move on too soon.
- `./doppler stop` left plugin sidecars running. They are created by the broker
  through the Docker API, so they carry no compose project label and `compose
  down` walked past them; the stale container then held the network open too.
- A plugin's sidecar could fail to start on a cold boot. The bot asked the
  broker for it the moment its plugins loaded, which was a fraction of a second
  before the broker began listening, and the music plugin came up with no
  Lavalink. The broker has a healthcheck now and the bot waits for it.
- The broker's uninstall took a plugin id as a directory name unchecked, so
  `../config` would have deleted the configuration. Ids are checked now, on
  install too, and only plugins a source's `index.json` lists can be installed
  from it.

## 0.5.0 — 2026-09-11

### Changed

- The AI provider settings show the key field for the selected provider only,
  with a short guide under it on where that key comes from. Three fields when
  two can never apply was three chances to fill in the wrong one.

### Added

- Channel, category and role settings are dropdowns of what the guild actually
  has, instead of boxes for an id copied out of Discord with developer mode on.
  A value that no longer exists stays selected and is labelled as missing.
- Plugin API 2.1: a `category` setting type, for plugins that need a category
  rather than a channel. Plugins targeting 2.0 keep loading unchanged.
- A model picker in the AI provider settings, filled from the provider itself
  rather than a list written into the dashboard, which would go stale. The model
  was hardcoded per provider until now. Leaving it on "Default" keeps the
  previous behaviour.

### Changed

- DeepSeek's default model is now `deepseek-flash`, which is what DeepSeek
  documents and currently resolves to V4.1-Flash. The old default,
  `deepseek-chat`, is absent from their own model listing, so there was no way
  to tell what it resolved to.

### Fixed

- The bot's and the operator's avatar could vanish from the dashboard until a
  restart. Every page render asked Discord for both identities, so a burst of
  renders could be rate limited, and a failed lookup was answered with a blank
  name and no avatar. They are cached now, and a failed refresh keeps the last
  good answer instead of discarding it.
- Disabling a plugin with a sidecar left its client reconnecting forever. The
  container was stopped before the plugin's teardown ran, so the library saw an
  unexpected drop and retried a host that no longer resolved. Sidecars now stop
  after the plugin has unwound.
- Channel, category and role ids reached the dashboard as JSON numbers, which a
  browser rounds: an id ending 763230 arrived as 763200. The panel showed the
  wrong id, and saving the form wrote the rounded value back. They are sent as
  strings now; plugins still read them as ints.
- Importing the bot module no longer starts a log file of its own. Any tool that
  imported it to reach a helper opened a run log and could prune a real one out
  of the way; logging is set up when the bot actually runs.

### Changed

- Music moved out of the dashboard and into the plugin's own page, the way the
  embed builder did. The worker table, the YouTube token and the Lavalink
  settings were the plugin's all along; the core no longer carries routes for
  one plugin.
- Music worker cards now show each account's Discord avatar and name, plus
  whether it is online. A column of identical token fields told the operator
  nothing about which account was which.

## 0.4.0 — 2026-09-11

### Added

- One log file per run, under `logs/`, named for when the run started. The
  newest 25 are kept and the oldest is dropped beyond that, so a restart no
  longer overwrites the log that explains why it restarted.
- Screenshots and a table of contents in the README, which is now split into
  what the bot does and what the plugins do.
- A diagnostics report on the stats tab: versions, bot state, every plugin with
  its settings, the AI provider's configuration, running sidecars, and the
  current log, in one file. Secret settings are replaced with their length,
  never their value, and each section degrades on its own — the report still
  builds when the bot is down, which is when it is wanted.

### Fixed

- The dashboard's live log stream. `websockets` reached the image only as a
  dependency of the AI SDK; when that moved to the broker, uvicorn silently lost
  WebSocket support. It is declared explicitly now.
- Enabling or disabling a plugin no longer reports "Bot is not reachable".
  Discord rate limits guild command syncs and discord.py waits the limit out, so
  the request could outlast the dashboard's timeout even though the change had
  already applied. The sync now runs in the background.
- The plugin API sidebar lists the reference's sections again, instead of the
  document title alone.
- Delete on an embed template did nothing. A plugin page's frame lacked
  `allow-modals`, which makes `confirm()` return false without asking and
  `alert()` do nothing, so the page's confirmation could never be answered and
  its errors were invisible.

## 0.3.0 — 2026-09-11

Plugin API 2.0. **Every plugin must declare `"api_version": "2.0"`** — a plugin
built for 1.x is refused, with the reason in the log. Update the bot first, then
reinstall your plugins.

### Changed

- `documentation.md` is now the single source for the plugin API reference. The
  dashboard renders that file at **/docs/plugins** instead of holding a second
  copy of the same text.

### Removed

- `ctx.translate`, the bot's `translate` module and the broker's `/translate`
  endpoint. Translation needs no credential, so nothing about it belonged in a
  general plugin API or behind the secret boundary.
- `deep-translator` from the broker. It follows the logic into the translator
  plugin, which now declares it as a requirement and calls it directly; AI
  translation goes through `ctx.ai` like any other plugin's model call.

## 0.2.0 — 2026-09-11

Plugin API 1.1.

### Added

- `/bot-info` — a slash command listing the bot version, plugin API version and
  every running plugin with its own version.
- Plugins may ship an HTML page of their own, rendered in a sandboxed frame with
  a tab in the dashboard. Trusted sources only.
- `doppler.bot()` in the page bridge, returning the bot's name and avatar so a
  page can preview a message without declaring an endpoint for it.
- The plugin API reference gained a **Pages** section documenting the bridge.
- `documentation.md` — the plugin API reference as a GitHub page.

### Changed

- The embed builder moved out of the dashboard and into the embed plugin's own
  page; the dashboard no longer carries an Embeds tab.
- A plugin's tab now appears and disappears as it is enabled, reloaded,
  installed or uninstalled, without reloading the dashboard.

### Fixed

- A failed `doppler.bot()` lookup now rejects instead of resolving with the
  error body, which had left pages silently showing a placeholder.
- The dashboard's stats endpoint no longer fails while the bot is reconnecting
  to the gateway; the latency guard only covered one of discord.py's two
  sentinel values.

### Removed

- `deepl`, `google-cloud-translate`, `google-genai` and `deep-translator` from
  the bot image's requirements. Nothing there imports them — the provider SDKs
  belong to the broker, which lists them itself.
- `ctx.translate` is gone from the documentation. It is a translation-shaped
  hole in a general API, kept for one plugin; the call still works in 0.2.0 but
  is no longer part of the documented surface.
- The undocumented `tab` field in a manifest's `page` block. It never had a
  working dashboard implementation and its handler had been deleted.

## 0.1.0 — 2026-09-09

First versioned build. The bot was rebuilt around plugins: it now ships with no
features of its own and assembles them from a plugin source.

### Plugin system

- Plugins are self-contained folders with a `plugin.json` manifest, installed
  from GitHub sources through the dashboard's **Plugins → Browse** tab.
- A plugin declares its settings in code; the dashboard generates the form.
  Settings are namespaced per plugin, and reading an undeclared key is an error
  rather than a silent miss.
- `ctx.db` gives each plugin its own SQLite database.
- `ctx.ai` and `ctx.translate` perform provider calls without handing the
  plugin an API key.
- `ctx.services` lets a plugin declare a sidecar container in its manifest.
- Plugins can be enabled, configured and reloaded from the dashboard while the
  bot stays connected.

### First-run setup

- A setup page is shown until a bot token and an OAuth2 client secret are both
  configured; nothing else in the dashboard is reachable until then, so login is
  in place before the panel ever is.
- Both values are verified against Discord — the token by identifying the
  application, the secret by performing a client-credentials grant — and saving
  re-checks them server-side rather than trusting the browser.

### Removed

- The `cogs/` package is gone. `cogmanager` managed the old module system and
  no longer worked against anything that exists; the `/web` command handed out
  the dashboard's address, which you must already have visited to configure the
  bot at all. With both gone the bot loads nothing but plugins.
- `DASHBOARD_URL` and `WEB_PORT` went with the `/web` command — nothing else
  read them.
- Prefix commands are gone entirely: the bot is slash-only, so the command
  prefix setting and discord.py's default `!help` went with them.

### Broker

- A separate `broker` container is the only component with access to the Docker
  socket; the bot, which runs plugin code, has none.
- It starts the sidecar containers plugins declare — unprivileged, memory
  capped, no published ports, no host mounts beyond the plugin's own files.
- It installs plugins, owns the trust configuration, and holds the AI and
  translation API keys, making those calls itself.

### Translation

- DeepL and Google Cloud are gone. Translation is keyless by default, and can be
  switched to the AI provider already configured for the bot — one credential
  instead of a second one to obtain and store for a job the model already does.

### Trust

- `config/` and `plugins/` are mounted read-only into the bot, so plugin code
  cannot mark its own source trusted or overwrite another plugin's files.
- A plugin from an untrusted source is refused sidecar containers.
- `.env` is no longer visible in the bot container.

### Migrated from the previous version

Existing settings move to their new homes on first start: per-plugin
namespaces, per-plugin databases, and the broker's credential store. Nothing
needs to be re-entered.
