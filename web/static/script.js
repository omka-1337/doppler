// Which bot this dashboard is for. Every request below is scoped to it.
const BOT_BASE = `/bots/${document.body.dataset.botId}`;

// What the signed-in person may do: 'owner', 'manager' or 'moderator'. The server
// checks every request; this only decides what is worth showing.
const IS_OWNER = document.body.dataset.role === 'owner';

// ---------------------------------------------------------------------


// A custom server emoji is pasted as <:name:id>, which is Discord's syntax and
// means nothing to a browser. Its picture does have a URL though, so the field
// shows it — otherwise there is no way to tell a correct paste from a typo
// until the bot posts something.
function previewCurrencySymbol() {
    const field = document.getElementById('set_currency_symbol');
    const preview = document.getElementById('currencySymbolPreview');
    if (!field || !preview) return;

    const custom = /^<(a?):([A-Za-z0-9_]+):(\d+)>$/.exec(field.value.trim());
    if (!custom) {
        preview.classList.add('hidden');
        preview.removeAttribute('src');
        return;
    }

    const [, animated, name, id] = custom;
    preview.src = `https://cdn.discordapp.com/emojis/${id}.${animated ? 'gif' : 'png'}?size=32`;
    preview.alt = name;
    preview.classList.remove('hidden');
}

// Save settings via API
function saveSettings(event, category) {
    event.preventDefault();
    const settings = Object.fromEntries(new FormData(event.target));

    DopplerUI.run(event.target.querySelector('[type="submit"]'),
        () => api('POST', BOT_BASE + '/api/save-settings', { category, settings }),
        { busy: 'Saving...', done: 'Settings saved.' });
}

// ---------------------------------------------------------------------

// Loading settings from the database
async function loadSystemSettings() {
    try {
        const response = await fetch(BOT_BASE + '/api/settings/system');
        if (!response.ok) throw new Error("Unable to load settings");

        const data = await response.json();

        const tokenInput = document.getElementById('set_discord_bot_token');
        const clientSecretInput = document.getElementById('set_discord_client_secret');

        if (tokenInput) tokenInput.value = data.discord_bot_token || '';
        if (clientSecretInput) clientSecretInput.value = data.discord_client_secret || '';

    } catch (error) {
        console.error("Error loading settings:", error);
    }
}

// ---------------------------------------------------------------------

// ---------------------------------------------------------------------
// DASHBOARD STATS (uptime / CPU / RAM)

function formatUptime(totalSeconds) {
    const s = Math.floor(totalSeconds);
    const days = Math.floor(s / 86400);
    const hours = Math.floor((s % 86400) / 3600);
    const minutes = Math.floor((s % 3600) / 60);
    const seconds = s % 60;

    const parts = [];
    if (days) parts.push(`${days}d`);
    if (hours || days) parts.push(`${hours}h`);
    if (minutes || hours || days) parts.push(`${minutes}m`);
    parts.push(`${seconds}s`);
    return parts.join(' ');
}

async function refreshStats() {
    try {
        const res = await fetch(BOT_BASE + '/api/stats');
        if (!res.ok) throw new Error('Failed to fetch stats');
        const data = await res.json();

        const cpuValue = document.getElementById('statCpuValue');
        const cpuBar = document.getElementById('statCpuBar');
        if (cpuValue && cpuBar) {
            cpuValue.textContent = `${data.cpu_percent.toFixed(1)}%`;
            cpuBar.style.width = `${Math.min(data.cpu_percent, 100)}%`;
        }

        const ramValue = document.getElementById('statRamValue');
        const ramBar = document.getElementById('statRamBar');
        if (ramValue && ramBar) {
            ramValue.textContent = `${data.memory_used_mb} / ${data.memory_total_mb} MB (${data.memory_percent.toFixed(1)}%)`;
            ramBar.style.width = `${Math.min(data.memory_percent, 100)}%`;
        }

        const statusDot = document.getElementById('statStatusDot');
        const statusText = document.getElementById('statStatus');
        const uptimeEl = document.getElementById('statUptime');
        const pluginsEl = document.getElementById('statPlugins');
        const latencyEl = document.getElementById('statLatency');

        if (IS_OWNER) showPower(data.stopped);

        if (data.bot) {
            const online = data.bot.connected;
            if (statusDot) statusDot.className = `w-2.5 h-2.5 rounded-full ${online ? 'bg-green-500' : 'bg-red-500'}`;
            if (statusText) statusText.textContent = online ? 'Online' : 'Offline';
            if (uptimeEl) uptimeEl.textContent = formatUptime(data.bot.uptime_seconds);
            if (pluginsEl) pluginsEl.textContent = data.bot.plugins_running;
            if (latencyEl) latencyEl.textContent = data.bot.latency_ms !== null ? `${data.bot.latency_ms} ms` : '—';
        } else {
            if (statusDot) statusDot.className = 'w-2.5 h-2.5 rounded-full bg-red-500';
            if (statusText) statusText.textContent = data.stopped ? 'Stopped' : 'Unreachable';
            if (uptimeEl) uptimeEl.textContent = '—';
            if (pluginsEl) pluginsEl.textContent = '—';
            if (latencyEl) latencyEl.textContent = '—';
        }
    } catch (err) {
        console.error('Error fetching stats:', err);
    }
}

// Start, or restart and stop: whichever the bot can do now.
function showPower(stopped) {
    document.querySelectorAll('#botPower [data-act]').forEach(button => {
        button.hidden = (button.dataset.act === 'start') !== stopped;
    });
}

const POWER = {
    start: ['Starting...', 'The bot is starting.'],
    restart: ['Restarting...', 'The bot is restarting. That takes a few seconds.'],
    stop: ['Stopping...', 'The bot is stopped.'],
};

function powerBot(button) {
    const act = button.dataset.act;
    DopplerUI.run(button, async () => {
        if (act === 'restart') await api('POST', `/api${BOT_BASE}/restart`);
        else await api('POST', `/api${BOT_BASE}/enabled`, { enabled: act === 'start' });
        await refreshStats();
    }, { busy: POWER[act][0], done: POWER[act][1] });
}

function initStats() {
    if (!document.getElementById('statCpuValue')) return;
    refreshStats();
    setInterval(refreshStats, 3000);
}

// ---------------------------------------------------------------------
// LIVE LOGS (WebSocket; auto-follows the tail unless the user scrolled up)

const LOG_LEVEL_COLORS = {
    ERROR: 'text-red-400',
    WARNING: 'text-yellow-400',
    INFO: 'text-gray-300',
};

function appendLogLine(panel, line) {
    const div = document.createElement('div');

    let colorClass = 'text-gray-300';
    for (const [level, cls] of Object.entries(LOG_LEVEL_COLORS)) {
        if (line.includes(`[${level}]`)) {
            colorClass = cls;
            break;
        }
    }
    div.className = colorClass;
    div.textContent = line;
    panel.appendChild(div);

    // Cap the number of rendered lines so the DOM doesn't grow forever.
    while (panel.children.length > 500) {
        panel.removeChild(panel.firstChild);
    }
}

function connectLogsWebSocket() {
    const panel = document.getElementById('logsPanel');
    const dot = document.getElementById('logsConnDot');
    const label = document.getElementById('logsConnLabel');
    if (!panel) return;

    const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${protocol}//${location.host}${BOT_BASE}/ws/logs`);

    ws.onopen = () => {
        if (dot) dot.className = 'w-2 h-2 rounded-full bg-green-500';
        if (label) label.textContent = 'Live';
    };

    ws.onmessage = (event) => {
        // Near-bottom scroll means "follow the tail"; otherwise leave the user's scroll position alone.
        const wasNearBottom = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 40;

        event.data.split('\n').forEach(line => {
            if (line) appendLogLine(panel, line);
        });

        if (wasNearBottom) {
            panel.scrollTop = panel.scrollHeight;
        }
    };

    ws.onclose = () => {
        if (dot) dot.className = 'w-2 h-2 rounded-full bg-red-500';
        if (label) label.textContent = 'Disconnected — retrying...';
        setTimeout(connectLogsWebSocket, 3000);
    };

    ws.onerror = () => {
        ws.close();
    };
}

// ---------------------------------------------------------------------

document.addEventListener('DOMContentLoaded', () => {
    initNav();
    openTabFromAddress();
    if (IS_OWNER) loadSystemSettings();
    if (IS_OWNER) loadPresence();
    previewCurrencySymbol();
    initStats();
    connectLogsWebSocket();
    serversReady = loadServers();
    serversReady.then(loadPluginPages);
    watchPluginPages();
    checkForUpdates();
});

async function saveSystemSettings(event) {
    event.preventDefault();
    const form = event.target;

    if (!await DopplerUI.confirm({
        title: 'Save the new keys?',
        text: 'If you change the Discord token, the bot restarts. That takes a few seconds.',
        action: 'Save keys',
    })) return;

    DopplerUI.run(form.querySelector('[type="submit"]'), async () => {
        const res = await api('POST', BOT_BASE + '/api/settings/system', new FormData(form));
        if (res.status !== 'restarting') {
            DopplerUI.toast('Keys saved.', 'success');
            return;
        }
        DopplerUI.toast('Keys saved. The bot is restarting, and this page reloads when it is done.', 'success');
        await waitForRestart();
        window.location.reload();
    }, { busy: 'Saving...' });
}

// Changing the main bot's token restarts the dashboard as well, so reloading
// after a fixed time could land on an error page.
async function waitForRestart() {
    const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
    await pause(5000);
    for (let attempt = 0; attempt < 30; attempt++) {
        try {
            const res = await fetch(BOT_BASE + '/api/stats');
            if (res.ok || res.status === 401) return;
        } catch (e) {
            // Still restarting.
        }
        await pause(2000);
    }
    throw new Error('The dashboard has not come back after a minute. Check its container, then reload this page.');
}

function pressOnly(selector, activeId) {
    document.querySelectorAll(selector).forEach(btn =>
        btn.setAttribute('aria-pressed', String(btn.id === activeId)));
}

// Switch sub-categories inside Settings tab
function switchSettingsCategory(catName) {
    document.querySelectorAll('.settings-form').forEach(form => {
        form.classList.toggle('hidden', form.id !== `form-settings-${catName}`);
    });
    pressOnly('#tab-settings .seg-btn', `cat-btn-${catName}`);

    if (catName === 'AI') loadProviders();
    if (catName === 'Profile') loadProfile();
    if (catName === 'Backup') loadBackupStatus();
    if (catName === 'Servers') loadServers();
    if (catName === 'Main') loadPresence();
}

// ---------------------------------------------------------------------
// BACKUP AND RESTORE

const formatDate = seconds => new Date(seconds * 1000)
    .toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });

function createBackup(event) {
    event.preventDefault();
    const form = event.target;

    DopplerUI.run(form.querySelector('[type="submit"]'), async () => {
        let res;
        try {
            res = await fetch(BOT_BASE + '/api/backup', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ password: $('backupPassword').value }),
            });
        } catch (e) {
            throw new Error('Could not reach the dashboard server.');
        }
        if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            throw new Error(typeof data.detail === 'string' ? data.detail : `The server answered with HTTP ${res.status}.`);
        }

        const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '');
        const link = document.createElement('a');
        link.href = URL.createObjectURL(await res.blob());
        link.download = name ? name[1] : 'bot.doppler-backup';
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
        form.reset();
    }, { busy: 'Making the backup...', done: 'Backup made. Keep its password somewhere safe.' });
}

function restoreBackup(event) {
    event.preventDefault();
    const form = event.target;

    DopplerUI.run(form.querySelector('[type="submit"]'), async () => {
        const found = await api('POST', BOT_BASE + '/api/backup/check', new FormData(form));

        const missing = found.missing_plugins.length
            ? ` These plugins were on but are not installed here: ${found.missing_plugins.join(', ')}. Install them afterwards and they find their data again.`
            : '';
        if (!await DopplerUI.confirm({
            title: `Restore the backup of ${found.bot_name}?`,
            text: `Made on ${formatDate(found.created_at)}, with ${found.plugins.length} plugin(s) on.${missing} ` +
                'It replaces all of this bot\'s settings and plugin data, and the bot restarts. You can undo it afterwards.',
            action: 'Restore',
            danger: true,
        })) {
            await api('POST', BOT_BASE + '/api/backup/discard');
            return;
        }

        await api('POST', BOT_BASE + '/api/backup/restore');
        form.reset();
        await finishRestore('Backup restored. The bot is starting again.');
    }, { busy: 'Working...' });
}

async function undoRestore(button) {
    if (!await DopplerUI.confirm({
        title: 'Undo the last restore?',
        text: 'This brings back the settings and plugin data from just before it. Anything that changed since the restore is swapped out, and the bot restarts.',
        action: 'Undo restore',
        danger: true,
    })) return;

    DopplerUI.run(button, async () => {
        await api('POST', BOT_BASE + '/api/backup/undo');
        await finishRestore('The restore was undone. The bot is starting again.');
    }, { busy: 'Undoing...' });
}

// The bot container does the restoring, usually within a few seconds.
async function finishRestore(message) {
    for (let attempt = 0; attempt < 60; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        const status = await loadBackupStatus();
        if (status.pending) continue;
        if (status.result && !status.result.ok) {
            throw new Error('The backup could not be restored. The bot still has the data it had.');
        }
        DopplerUI.toast(message, 'success');
        // The forms on this page were filled in before the restore.
        setTimeout(() => window.location.reload(), 2500);
        return;
    }
    throw new Error('The bot container has not picked this up yet. Check that it is running; the restore starts as soon as it is.');
}

async function loadBackupStatus() {
    let status;
    try {
        status = await api('GET', BOT_BASE + '/api/backup/status');
    } catch (e) {
        // The next look at it may work; a restore keeps asking.
        return { pending: true };
    }

    const box = $('backupResult');
    const { pending, result, undo } = status;
    const failed = result && !result.ok;
    box.classList.toggle('hidden', !pending && !failed);
    box.className = box.className.replace(/ (bg|border|text)-(red|indigo)-\S+/g, '') + (failed && !pending
        ? ' bg-red-500/10 border-red-500/30 text-red-300'
        : ' bg-indigo-500/10 border-indigo-500/30 text-indigo-200');
    if (pending) box.textContent = 'A restore is waiting for the bot container.';
    else if (failed) box.textContent = `The restore on ${formatDate(result.at)} failed, and the bot kept the data it had. ${result.error}`;

    $('undoRestore').classList.toggle('hidden', !undo || pending);
    if (undo) $('undoRestoreText').textContent =
        `Brings back this bot's settings and plugin data as they were on ${formatDate(undo.created_at)}.`;
    return status;
}

// ---------------------------------------------------------------------
// SIDEBAR AND TABS
//
// The open tab is the address's #part, so the links in the sidebar are plain
// links: back works, and a reload or a bookmark opens the same tab.

const phoneLayout = window.matchMedia('(max-width: 1023px)');

function setNavOpen(open) {
    const root = document.documentElement;
    const wasOpen = root.classList.contains('nav-open');
    open = open && phoneLayout.matches;
    root.classList.toggle('nav-open', open);
    $('navOpen').setAttribute('aria-expanded', String(open));
    // Nothing behind the open drawer can be reached by keyboard either.
    $('content').inert = open;
    if (open) $('navClose').focus();
    else if (wasOpen && phoneLayout.matches) $('navOpen').focus({ preventScroll: true });
}

function initNav() {
    $('navOpen').addEventListener('click', () => setNavOpen(true));
    $('navClose').addEventListener('click', () => setNavOpen(false));
    $('navBackdrop').addEventListener('click', () => setNavOpen(false));
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape') setNavOpen(false);
    });
    // Choosing the tab that is already open changes no address.
    $('sidebar').addEventListener('click', event => {
        if (event.target.closest('a[data-tab]')) setNavOpen(false);
    });
    phoneLayout.addEventListener('change', () => setNavOpen(false));
    window.addEventListener('hashchange', openTabFromAddress);
}

// Whether the plugin pages have been listed yet: until then, an address that
// names one is not wrong, only early.
let pluginPagesKnown = false;

function openTabFromAddress() {
    const name = decodeURIComponent(location.hash.slice(1)) || 'stats';
    if ($(`tab-${name}`)) {
        switchTab(name);
    } else if (name.startsWith('plugin-') && !pluginPagesKnown) {
        switchTab('waiting');
    } else {
        history.replaceState(null, '', '#stats');
        switchTab('stats');
    }
}

function switchTab(tabName) {
    document.querySelectorAll('.tab-content').forEach(tab => {
        tab.classList.toggle('hidden', tab.id !== `tab-${tabName}`);
    });

    document.querySelectorAll('#sidebar a[data-tab]').forEach(link => {
        if (link.dataset.tab !== tabName) {
            link.removeAttribute('aria-current');
            return;
        }
        link.setAttribute('aria-current', 'page');
        $('topbarTitle').textContent = link.querySelector('.nav-icon').nextElementSibling.textContent;
        const group = link.closest('.nav-group');
        if (group) setGroupOpen(group, true);
    });

    $('content').classList.toggle('is-frame', tabName.startsWith('plugin-'));
    window.scrollTo(0, 0);

    if (tabName === 'plugins') loadPlugins();
    if (tabName.startsWith('plugin-')) openPluginPage(tabName);
}

// ---------------------------------------------------------------------
// PLUGINS
//
// Nothing here knows about any particular plugin: each one declares its
// settings in its own Python code, the bot serves that schema, and the cards
// and forms below are generated from it.

// One form row, rendered according to the field's declared type.
function renderPluginField(pluginId, field, value) {
    const inputId = `plg_${pluginId}_${field.key}`;
    const base = 'w-full bg-[#1e1f22] border border-[#3f4147] rounded p-2 text-white text-sm focus:outline-none focus:border-indigo-500 transition';
    const label = `<label for="${inputId}" class="block text-xs font-bold text-gray-400 uppercase mb-1">${escapeHtml(field.label)}</label>`;
    const hint = field.description
        ? `<p class="text-[11px] text-gray-400 mt-1">${escapeHtml(field.description)}</p>`
        : '';

    let input;
    switch (field.type) {
        case 'bool':
            return `
                <label class="flex items-center justify-between gap-4 bg-[#1e1f22] p-3 rounded-lg border border-[#3f4147] cursor-pointer">
                    <span class="min-w-0">
                        <span class="block text-xs font-bold text-gray-300 uppercase">${escapeHtml(field.label)}</span>
                        ${field.description ? `<span class="text-[10px] text-gray-400">${escapeHtml(field.description)}</span>` : ''}
                    </span>
                    <input type="checkbox" id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="bool"
                        ${value === true || value === 'true' ? 'checked' : ''} class="switch">
                </label>`;

        case 'select':
            input = `<select id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="select" class="${base}">
                ${field.choices.map(c =>
                    `<option value="${escapeHtml(c.value)}" ${String(value) === c.value ? 'selected' : ''}>${escapeHtml(c.label)}</option>`
                ).join('')}
            </select>`;
            break;

        case 'text':
            input = `<textarea id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="text" rows="4" class="${base}">${escapeHtml(value)}</textarea>`;
            break;

        case 'secret':
            input = `<div class="flex gap-2">
                <input type="password" id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="secret"
                    value="${escapeHtml(value)}" autocomplete="off"
                    class="${base.replace('w-full', 'flex-1 min-w-0')} font-mono">
                <button type="button" data-reveal="${inputId}" aria-label="Show or hide ${escapeHtml(field.label)}"
                    class="shrink-0 w-16 rounded border border-[#3f4147] bg-[#1e1f22] hover:bg-[#35373c] text-xs font-semibold text-gray-300 transition">Show</button>
            </div>`;
            break;

        case 'slider':
            input = `<div class="flex items-center gap-3">
                <input type="range" id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="slider"
                    min="${field.min}" max="${field.max}" step="${field.step ?? 0.1}" value="${escapeHtml(value)}"
                    oninput="document.getElementById('${inputId}_out').textContent = this.value"
                    class="flex-1 accent-indigo-600">
                <span id="${inputId}_out" class="text-xs text-gray-300 font-mono w-10 text-right">${escapeHtml(value)}</span>
            </div>`;
            break;

        case 'channel':
        case 'category':
        case 'role':
            input = guildPicker(inputId, field, value);
            break;

        case 'channels':
        case 'categories':
        case 'roles':
            input = guildListPicker(inputId, field, value);
            break;

        case 'color':
            input = `<div class="flex gap-2">
                <input type="color" value="${escapeHtml(value || '#000000')}" aria-label="Pick: ${escapeHtml(field.label)}"
                    oninput="$('${inputId}').value = this.value" class="color-swatch">
                <input type="text" id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="color" value="${escapeHtml(value)}"
                    maxlength="7" placeholder="${escapeHtml(field.default || '#5865f2')}" spellcheck="false" oninput="syncColor(this)"
                    class="${base.replace('w-full', 'w-32')} font-mono">
            </div>`;
            break;

        case 'image':
            input = imagePicker(pluginId, inputId, field, value);
            break;

        case 'int':
        case 'float':
            input = `<input type="number" id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="${field.type}"
                value="${escapeHtml(value)}" ${field.type === 'float' ? 'step="any"' : ''}
                ${field.min !== null && field.min !== undefined ? `min="${field.min}"` : ''}
                ${field.max !== null && field.max !== undefined ? `max="${field.max}"` : ''}
                class="${base} font-mono">`;
            break;

        default:
            input = `<input type="text" id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="string"
                value="${escapeHtml(value)}" class="${base}">`;
    }

    return `<div>${label}${input}${hint}</div>`;
}


// Settings that name a section are shown together, where the first of them is.
function renderPluginFields(plugin, values) {
    const groups = new Map();
    (plugin.settings_schema || []).forEach((field, index) => {
        const key = field.section ? `section ${field.section}` : index;
        if (!groups.has(key)) groups.set(key, { title: field.section, html: '' });
        groups.get(key).html += renderPluginField(plugin.id, field, values[field.key]);
    });
    return [...groups.values()].map(({ title, html }) => !title ? html : `
        <fieldset class="settings-section">
            <legend>${escapeHtml(title)}</legend>
            <div class="space-y-4">${html}</div>
        </fieldset>`).join('');
}

function syncColor(input) {
    const match = /^#?([0-9a-f]{6})$/i.exec(input.value.trim());
    if (match) input.previousElementSibling.value = `#${match[1]}`;
}

const SETTING_IMAGE_MAX_BYTES = 10 * 1024 * 1024;

// A chosen picture waits on its field as `picked` until the form is saved.
function imagePicker(pluginId, inputId, field, value) {
    const button = 'rounded border border-[#3f4147] bg-[#1e1f22] hover:bg-[#35373c] px-3 py-1.5 text-xs font-semibold text-gray-300 transition';
    const src = value
        ? `${BOT_BASE}/api/plugins/image/${pluginId}/${field.key}?v=${encodeURIComponent(value)}${guildQuery(selectedGuild).replace('?', '&')}`
        : '';
    return `<div class="image-setting" data-key="${escapeHtml(field.key)}" data-type="image">
        <img src="${escapeHtml(src)}" alt="Current picture" ${src ? '' : 'hidden'}>
        <div class="flex flex-wrap gap-2">
            <input type="file" id="${inputId}" accept="image/png,image/jpeg,image/gif,image/webp" class="hidden" onchange="pickSettingImage(this)">
            <button type="button" onclick="$('${inputId}').click()" class="${button}"
                aria-label="Choose an image for ${escapeHtml(field.label)}">Choose image</button>
            <button type="button" onclick="showSettingImage(this.closest('.image-setting'), '')" class="${button}" data-remove ${src ? '' : 'hidden'}
                aria-label="Remove the image of ${escapeHtml(field.label)}">Remove</button>
        </div>
        <p class="text-[11px] text-gray-400" role="status">PNG, JPEG, GIF or WebP, up to 10 MB.</p>
    </div>`;
}

function showSettingImage(box, picked) {
    box.picked = picked;
    const img = box.querySelector('img');
    img.hidden = !picked;
    if (picked) img.src = picked;
    else img.removeAttribute('src');
    box.querySelector('[data-remove]').hidden = !picked;
    box.querySelector('[role="status"]').textContent = picked ? 'Save the settings to use this image.' : 'Save the settings to remove the image.';
}

function pickSettingImage(input) {
    const file = input.files[0];
    // Cleared, so that choosing the same file again is noticed.
    input.value = '';
    if (!file) return;
    if (!/^image\/(png|jpeg|gif|webp)$/.test(file.type)) {
        DopplerUI.toast('Use a PNG, JPEG, GIF or WebP image.', 'error');
        return;
    }
    if (file.size > SETTING_IMAGE_MAX_BYTES) {
        DopplerUI.toast('This image is larger than 10 MB. Choose a smaller one.', 'error');
        return;
    }
    const reader = new FileReader();
    reader.onload = () => showSettingImage(input.closest('.image-setting'), reader.result);
    reader.onerror = () => DopplerUI.toast('This file could not be read.', 'error');
    reader.readAsDataURL(file);
}

// The selected server's channels, categories and roles. Fetched once for each: the
// settings forms are rendered synchronously from strings, so this has to be in
// hand before they are built.
let guildOptions = null;

async function ensureGuildOptions() {
    if (guildOptions) return guildOptions;
    const guild = selectedGuild;
    let options;
    try {
        const res = await fetch(BOT_BASE + '/api/guild/options' + guildQuery(guild));
        const data = await res.json();
        options = (res.ok && data.status === 'ok')
            ? data
            : { channels: [], categories: [], roles: [], unavailable: data.detail || data.message || 'unavailable' };
    } catch (e) {
        options = { channels: [], categories: [], roles: [], unavailable: 'Could not reach the bot.' };
    }
    // Another server may have been selected in the meantime.
    if (guild === selectedGuild) guildOptions = options;
    return guildOptions;
}

// What a server has of one kind, as [heading, [[id, name], ...]] groups.
function guildChoices(type) {
    if (type.startsWith('role')) return [['', guildOptions.roles.map(r => [r.id, `@${r.name}`])]];
    if (type.startsWith('categor')) return [['', guildOptions.categories.map(c => [c.id, c.name])]];

    // Channels read far better grouped the way Discord shows them.
    const named = list => list.map(ch => [ch.id, `${ch.kind === 'voice' ? '🔊' : '#'} ${ch.name}`]);
    const groups = guildOptions.categories.map(cat => [cat.name, named(guildOptions.channels.filter(ch => ch.category === cat.id))]);
    const loose = guildOptions.channels.filter(ch => !ch.category);
    if (loose.length) groups.unshift(['No category', named(loose)]);
    return groups.filter(([, list]) => list.length);
}

function guildOptionTags(groups, selected = '') {
    return groups.map(([heading, list]) => {
        const options = list
            .map(([id, name]) => `<option value="${id}" ${id === selected ? 'selected' : ''}>${escapeHtml(name)}</option>`)
            .join('');
        return heading ? `<optgroup label="${escapeHtml(heading)}">${options}</optgroup>` : options;
    }).join('');
}

// Several channels, categories or roles: what is chosen, and a list to add from.
function guildListPicker(inputId, field, value) {
    const base = 'w-full bg-[#1e1f22] border border-[#3f4147] rounded p-2 text-white text-sm focus:outline-none focus:border-indigo-500 transition';
    const ids = Array.isArray(value) ? value : [];
    const attrs = `data-key="${escapeHtml(field.key)}" data-type="${field.type}"`;

    if (!guildOptions || guildOptions.unavailable) {
        const why = guildOptions && guildOptions.unavailable ? `List unavailable (${guildOptions.unavailable}). ` : '';
        return `<input type="text" id="${inputId}" ${attrs} value="${escapeHtml(ids.join(', '))}" class="${base} font-mono">
                <p class="text-[11px] text-amber-400 mt-1">${escapeHtml(why)}Enter the ids, separated by commas.</p>`;
    }
    return `<div>
        <input type="hidden" ${attrs} value="${escapeHtml(ids.join(','))}">
        <ul class="chips">${guildChips(field.type, ids)}</ul>
        <select id="${inputId}" onchange="addGuildChoice(this)" class="${base}">${guildAddOptions(field.type, ids)}</select>
    </div>`;
}

function guildChips(type, ids) {
    const names = new Map(guildChoices(type).flatMap(([, list]) => list));
    return ids.map(id => {
        const name = names.get(id) || `${id} (no longer in the server)`;
        return `<li>${escapeHtml(name)}<button type="button" data-id="${escapeHtml(id)}" onclick="removeGuildChoice(this)"
            aria-label="Remove ${escapeHtml(name)}">×</button></li>`;
    }).join('');
}

function guildAddOptions(type, ids) {
    const left = guildChoices(type)
        .map(([heading, list]) => [heading, list.filter(([id]) => !ids.includes(id))])
        .filter(([, list]) => list.length);
    const what = { channels: 'channel', categories: 'category', roles: 'role' }[type];
    return `<option value="">${left.length ? `Add a ${what}...` : `No other ${type} to add`}</option>${guildOptionTags(left)}`;
}

function splitIds(text) {
    return text.split(/[\s,]+/).filter(Boolean);
}

function setGuildChoices(select, change) {
    const field = select.parentElement.querySelector('[data-key]');
    const ids = change(splitIds(field.value));
    field.value = ids.join(',');
    select.previousElementSibling.innerHTML = guildChips(field.dataset.type, ids);
    select.innerHTML = guildAddOptions(field.dataset.type, ids);
}

function addGuildChoice(select) {
    const added = select.value;
    if (added) setGuildChoices(select, ids => [...ids, added]);
}

function removeGuildChoice(button) {
    const select = button.closest('ul').nextElementSibling;
    setGuildChoices(select, ids => ids.filter(id => id !== button.dataset.id));
    select.focus({ preventScroll: true });
}

// An id typed by hand is a chance to get it wrong and no way to notice. These
// fields become a list of what the guild actually has.
function guildPicker(inputId, field, value) {
    const base = 'w-full bg-[#1e1f22] border border-[#3f4147] rounded p-2 text-white text-sm focus:outline-none focus:border-indigo-500 transition';
    const current = String(value ?? '');
    const attrs = `id="${inputId}" data-key="${escapeHtml(field.key)}" data-type="${field.type}" class="${base}"`;

    // Before the list arrives, or when the bot cannot be reached, the field
    // stays an id box rather than becoming an empty dropdown that would save
    // nothing over whatever is already configured.
    if (!guildOptions || guildOptions.unavailable) {
        const why = guildOptions && guildOptions.unavailable ? guildOptions.unavailable : '';
        return `<input type="number" ${attrs.replace(`class="${base}"`, `class="${base} font-mono"`)}
                    value="${escapeHtml(current)}">
                ${why ? `<p class="text-[11px] text-amber-400 mt-1">Channel list unavailable (${escapeHtml(why)}) — enter the id.</p>` : ''}`;
    }

    const groups = guildChoices(field.type);
    const known = groups.some(([, list]) => list.some(([id]) => id === current));
    const body = guildOptionTags(groups, current);

    // A channel that has since been deleted must stay visible and selected,
    // rather than the form quietly reassigning the setting to whatever is first.
    const stale = current && current !== '0' && !known
        ? `<option value="${escapeHtml(current)}" selected>${escapeHtml(current)} — no longer in the server</option>`
        : '';

    return `<select ${attrs}>
        <option value="0" ${!current || current === '0' ? 'selected' : ''}>— none —</option>
        ${stale}${body}
    </select>`;
}

// Which cards are open. Kept across re-renders so toggling or reloading a
// plugin doesn't collapse everything the user had expanded.
const expandedPlugins = new Set();

function togglePluginCard(pluginId) {
    const body = document.getElementById(`plugin-body-${pluginId}`);
    if (!body) return;

    const opening = body.classList.contains('hidden');
    body.classList.toggle('hidden', !opening);
    if (opening) {
        expandedPlugins.add(pluginId);
    } else {
        expandedPlugins.delete(pluginId);
    }

    const chevron = document.getElementById(`plugin-chevron-${pluginId}`);
    if (chevron) {
        chevron.classList.toggle('rotate-90', opening);
        chevron.setAttribute('aria-expanded', String(opening));
    }
}

function renderPluginCard(plugin) {
    const values = plugin.values || {};
    // A server besides the main one has its own switch and settings. The code is
    // the whole bot's, so reloading and removing it stay with the main server.
    const elsewhere = Boolean(selectedGuild);
    const switchedOn = elsewhere ? plugin.active : plugin.enabled;
    const statusText = elsewhere && (!plugin.active || !plugin.enabled)
        ? '<span class="text-[10px] text-gray-500 font-semibold">● OFF HERE</span>'
        : plugin.running
        ? '<span class="text-[10px] text-green-400 font-semibold">● RUNNING</span>'
        : (plugin.enabled && needsPackages(plugin)
            ? '<span class="text-[10px] text-amber-300 font-semibold">● NEEDS PACKAGES</span>'
            : plugin.enabled
            ? '<span class="text-[10px] text-red-400 font-semibold">● FAILED</span>'
            : '<span class="text-[10px] text-gray-500 font-semibold">● DISABLED</span>');

    // Shown outside the collapsible body: a plugin that failed to load should
    // say so without the user having to open it first.
    const waiting = !plugin.running && plugin.enabled && needsPackages(plugin);
    const error = plugin.error && !(waiting && plugin.error.startsWith('Needs Python packages'))
        ? `<p class="text-[11px] text-red-400 bg-red-500/10 border border-red-500/30 rounded p-2 font-mono break-words mx-4 sm:mx-5 mb-4">${escapeHtml(plugin.error)}</p>`
        : '';

    const packages = needsPackages(plugin)
        ? `<div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs text-amber-200 bg-amber-500/10 border border-amber-500/30 rounded p-3 mx-4 sm:mx-5 mb-4">
               <span class="min-w-0 break-words">Needs Python packages: <span class="font-mono">${escapeHtml(plugin.packages_needed.join(', '))}</span></span>
               ${IS_OWNER ? `<button type="button" onclick="reviewPackages('${plugin.id}', this)" data-run="plugin:${plugin.id}" data-act="packages"
                   class="shrink-0 bg-indigo-600 hover:bg-indigo-500 text-white font-bold px-4 py-2 rounded transition">Review packages</button>`
               : '<span class="shrink-0">An owner has to approve them.</span>'}
           </div>`
        : '';

    // Settings are only readable while the plugin is running, since the schema
    // lives in the plugin's own code.
    const fields = renderPluginFields(plugin, values);

    const expandable = plugin.running && fields;
    const isOpen = expandable && expandedPlugins.has(plugin.id);

    const chevron = expandable
        ? `<button type="button" id="plugin-chevron-${plugin.id}" aria-expanded="${Boolean(isOpen)}"
               aria-label="Settings of ${escapeHtml(plugin.name)}"
               class="shrink-0 self-start !min-h-0 text-gray-400 text-xs mt-1.5 transition-transform duration-200 ${isOpen ? 'rotate-90' : ''}">▶</button>`
        : '<span class="w-2"></span>';

    // A plugin with nothing to configure shouldn't look clickable.
    const hint = plugin.secrets_withheld
        ? '<span class="text-[10px] text-gray-400">· keys and passwords are only shown to an owner</span>'
        : plugin.running && !fields && !elsewhere
        ? '<span class="text-[10px] text-gray-600">· no settings</span>'
        : '';

    const header = expandable
        ? `class="flex flex-col sm:flex-row sm:items-start justify-between gap-4 p-4 sm:p-5 cursor-pointer hover:bg-[#313338] transition rounded-lg"
           onclick="togglePluginCard('${plugin.id}')"`
        : 'class="flex flex-col sm:flex-row sm:items-start justify-between gap-4 p-4 sm:p-5"';

    const body = expandable
        ? `<div id="plugin-body-${plugin.id}" class="${isOpen ? '' : 'hidden'} px-4 sm:px-5 pb-5 space-y-4 border-t border-[#3f4147] pt-4">
               ${fields}
               <button type="button" onclick="savePluginSettings('${plugin.id}', this)" data-run="settings:${plugin.id}" data-act="save"
                   class="bg-indigo-600 hover:bg-indigo-500 text-white font-bold px-6 py-2 rounded transition shadow-md text-sm">
                   💾 Save settings
               </button>
           </div>`
        : '';

    const page = plugin.public_page;
    const publicPage = !page ? '' : `
        <div class="flex items-center justify-between gap-4 px-4 sm:px-5 py-3 border-t border-[#3f4147]">
            <div class="min-w-0 text-xs text-gray-400">
                <p class="font-semibold text-gray-200">🌐 Public page: ${escapeHtml(page.title)}</p>
                ${page.on
                    ? `<p class="mt-1 break-all"><a href="${escapeHtml(page.path)}" target="_blank" rel="noopener"
                           class="text-indigo-400 hover:underline">${escapeHtml(location.origin + page.path)}</a></p>`
                    : `<p class="mt-1">Off. ${IS_OWNER ? 'When on, anyone' : 'Only an owner can turn it on. Then anyone'} with the link can see it without logging in.</p>`}
            </div>
            ${IS_OWNER ? `<input type="checkbox" ${page.on ? 'checked' : ''} class="switch shrink-0"
                data-run="public:${plugin.id}" data-act="public" aria-label="Public page of ${escapeHtml(plugin.name)}"
                onchange="togglePublicPage('${plugin.id}', this)">` : ''}
        </div>`;

    const note = !elsewhere ? ''
        : !plugin.per_server ? 'Only works in the main server.'
        : !plugin.enabled ? 'Turned off for the whole bot. Turn it on in the main server first.'
        : '';

    return `
    <div class="bg-[#2b2d31] rounded-lg border border-[#3f4147] shadow-lg">
        <div ${header}>
            <div class="flex items-start gap-3">
                ${chevron}
                <span class="text-2xl leading-none">${escapeHtml(plugin.icon)}</span>
                <div class="min-w-0">
                    <h3 class="text-white font-bold flex items-center gap-x-2 flex-wrap">
                        ${escapeHtml(plugin.name)}
                        <span class="text-[10px] text-gray-500 font-mono">v${escapeHtml(plugin.version)}</span>
                        ${statusText}
                    </h3>
                    <p class="text-xs text-gray-400 mt-1">${escapeHtml(plugin.description)}</p>
                    <p class="text-[10px] text-gray-500 mt-1 font-mono">
                        ${escapeHtml(plugin.id)}${plugin.author ? ' · ' + escapeHtml(plugin.author) : ''} · ${escapeHtml(plugin.installed_from)} ${hint}
                    </p>
                    ${note ? `<p class="text-[11px] text-amber-300 mt-1">${note}</p>` : ''}
                </div>
            </div>
            <!-- The controls sit inside the clickable header, so their clicks
                 must not also open or close the card. -->
            <div class="flex items-center justify-end gap-3 shrink-0" onclick="event.stopPropagation()">
                ${IS_OWNER && plugin.installed_from !== 'local' && !elsewhere ? `
                <button type="button" onclick="uninstallPlugin('${plugin.id}', this)" data-run="plugin:${plugin.id}" data-act="uninstall"
                    title="Remove this plugin's files" aria-label="Uninstall ${escapeHtml(plugin.name)}"
                    class="bg-[#1e1f22] hover:bg-red-600/80 border border-[#3f4147] text-gray-300 hover:text-white px-3 py-1.5 rounded transition text-xs font-semibold">
                    🗑
                </button>` : ''}
                ${elsewhere || !IS_OWNER ? '' : `<button type="button" onclick="reloadPlugin('${plugin.id}', this)" data-run="plugin:${plugin.id}" data-act="reload" title="Reload this plugin's code without restarting the bot"
                    class="bg-[#1e1f22] hover:bg-[#35373c] border border-[#3f4147] text-gray-300 px-3 py-1.5 rounded transition text-xs font-semibold">
                    ♻️ Reload
                </button>`}
                ${elsewhere && !(plugin.per_server && plugin.enabled) ? '' : `
                <input type="checkbox" ${switchedOn ? 'checked' : ''} class="switch"
                    data-run="plugin:${plugin.id}" data-act="toggle" aria-label="Enable ${escapeHtml(plugin.name)}"
                    onchange="togglePlugin('${plugin.id}', this)">`}
            </div>
        </div>
        ${packages}
        ${error}
        <div data-update-slot="${plugin.id}"></div>
        ${body}
        ${publicPage}
    </div>`;
}

async function loadPlugins() {
    const list = document.getElementById('pluginsList');
    if (!list) return;

    await serversReady;
    const guild = selectedGuild;

    // The settings forms are built from strings in one pass, so the guild's
    // channels have to be in hand before that pass starts.
    await ensureGuildOptions();

    try {
        const plugins = (await api('GET', BOT_BASE + '/api/plugins' + guildQuery(guild))).plugins || [];
        // Another server was selected meanwhile, and its list is on the way.
        if (guild !== selectedGuild) return;
        list.innerHTML = plugins.length
            ? plugins.map(renderPluginCard).join('')
            : '<p class="text-xs text-gray-400">No plugins installed yet.</p>';
        showUpdates();
        checkForUpdates();
    } catch (e) {
        if (guild !== selectedGuild) return;
        list.innerHTML = `<p class="text-xs text-red-400">${escapeHtml(e.message)}</p>`;
    }
}

function rescanPlugins(button) {
    DopplerUI.run(button, async () => {
        await api('POST', BOT_BASE + '/api/plugins/rescan');
        await loadPlugins();
    }, { busy: 'Scanning...', done: 'Plugins folder scanned.' });
}

// Sends one change about a plugin, then redraws whatever it may have altered,
// also when it failed: the list then says what state the plugin is in.
async function changePlugin(action, body) {
    let changed = false;
    try {
        const result = await api('POST', `${BOT_BASE}/api/plugins/${action}`, body);
        changed = true;
        return result;
    } finally {
        // The catalogue and the installed list both show it; redraw the open one.
        const browsing = IS_OWNER && !$('pluginBrowse').classList.contains('hidden');
        await Promise.all([browsing ? loadCatalog() : loadPlugins(), loadPluginPages()]);
        // New code can mean a new page, so an open one starts over.
        if (changed && (action === 'install' || action === 'reload')) refreshPluginPage(body.plugin);
    }
}

function togglePlugin(pluginId, control) {
    const enabled = control.checked;
    DopplerUI.run(control, () => changePlugin('toggle', { plugin: pluginId, enabled, guild: selectedGuild }),
        { done: `${pluginId} ${enabled ? 'enabled' : 'disabled'}${selectedGuild ? ` in ${selectedServerName()}` : ''}.` });
}

function togglePublicPage(pluginId, control) {
    const enabled = control.checked;
    DopplerUI.run(control, () => changePlugin('public', { plugin: pluginId, enabled, guild: selectedGuild }),
        { done: enabled ? 'The page is public. Share its link with anyone.' : 'The page is no longer public.' });
}

function reloadPlugin(pluginId, button) {
    DopplerUI.run(button, () => changePlugin('reload', { plugin: pluginId }),
        { busy: 'Reloading...', done: `${pluginId} reloaded.` });
}

function savePluginSettings(pluginId, button) {
    const values = {};
    const images = [];
    document.querySelectorAll(`#plugin-body-${pluginId} [data-key]`).forEach(el => {
        const { key, type } = el.dataset;
        if (type === 'image') {
            if (el.picked !== undefined) images.push(el);
        } else if (['channels', 'categories', 'roles'].includes(type)) {
            values[key] = splitIds(el.value);
        } else {
            values[key] = type === 'bool' ? el.checked : el.value;
        }
    });
    const guild = selectedGuild;
    const save = changed => api('POST', BOT_BASE + '/api/plugins/settings', { plugin: pluginId, values: changed, guild });

    DopplerUI.run(button, async () => {
        await save(values);
        // Each on its own: together they could be too large for one request.
        for (const box of images) {
            const picked = box.picked;
            await save({ [box.dataset.key]: picked });
            if (box.picked !== picked) continue;
            delete box.picked;
            box.querySelector('[role="status"]').textContent = picked ? 'Image saved.' : 'Image removed.';
        }
    },
        { busy: 'Saving...', done: `Settings saved${selectedGuild ? ` for ${selectedServerName()}` : ''}.` });
}

// ---------------------------------------------------------------------
// PLUGIN UPDATES
//
// The broker compares what each source offers with what was installed from it.
// An update replaces the files every bot uses, so only owners hear about it.

const UPDATE_CHECK_EVERY = 60 * 60 * 1000;
const UPDATE_CHECK_RETRY = 60 * 1000;

// plugin id -> { source, version, changes, needs_api }
let pluginUpdates = new Map();
let updateCheckTimer;

async function checkForUpdates() {
    if (!IS_OWNER) return;
    clearTimeout(updateCheckTimer);
    let next = UPDATE_CHECK_EVERY;
    try {
        noteUpdates(await api('GET', BOT_BASE + '/api/plugins/catalog?cached=1'));
    } catch (e) {
        // Usually a bot that is still starting. Browse shows what is wrong with a source.
        next = UPDATE_CHECK_RETRY;
    }
    clearTimeout(updateCheckTimer);
    updateCheckTimer = setTimeout(checkForUpdates, next);
}

function noteUpdates(catalog) {
    pluginUpdates = new Map((catalog.plugins || [])
        .filter(entry => entry.update)
        .map(entry => [entry.id, { ...entry.update, source: entry.source }]));
    showUpdates();
}

function showUpdates() {
    document.querySelectorAll('[data-update-slot]').forEach(slot => {
        const update = pluginUpdates.get(slot.dataset.updateSlot);
        slot.innerHTML = update ? updateNotice(slot.dataset.updateSlot, update) : '';
    });

    const link = document.querySelector('#sidebar a[data-tab="plugins"]');
    let badge = link.querySelector('.nav-badge');
    if (!badge) {
        badge = document.createElement('span');
        badge.className = 'nav-badge';
        link.append(badge);
    }
    const count = pluginUpdates.size;
    badge.hidden = !count;
    badge.innerHTML = count ? `${count}<span class="sr-only"> ${count === 1 ? 'update' : 'updates'} available</span>` : '';
    DopplerUI.restore();
}

function updateNotice(pluginId, update) {
    const changes = update.changes.map(entry => `
        <div>
            <p class="text-[11px] font-bold text-gray-300">Version ${escapeHtml(entry.version)}</p>
            <ul class="list-disc pl-4 text-xs text-gray-300 space-y-0.5">
                ${entry.changes.map(text => `<li class="break-words">${escapeHtml(text)}</li>`).join('')}
            </ul>
        </div>`).join('');

    const action = update.needs_api
        ? `<p class="text-xs text-amber-300">It needs plugin API ${escapeHtml(update.needs_api)}, which this Doppler does not have yet. Update Doppler first.</p>`
        : `<button type="button" onclick="updatePlugin('${pluginId}', this)" data-run="plugin:${pluginId}" data-act="update"
               title="Restarts this plugin for every bot that uses it"
               class="shrink-0 bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-1.5 rounded transition text-xs font-bold">
               ⬆ Update
           </button>`;

    return `
    <div class="mx-4 sm:mx-5 mb-4 sm:mb-5 p-3 rounded-lg border bg-indigo-500/10 border-indigo-500/30 flex flex-col sm:flex-row sm:items-start justify-between gap-3">
        <div class="min-w-0 space-y-2">
            <p class="text-sm font-bold text-indigo-200">Version ${escapeHtml(update.version)} is available</p>
            ${changes || '<p class="text-xs text-gray-400">Its source does not say what changed.</p>'}
        </div>
        ${action}
    </div>`;
}

function updatePlugin(pluginId, button) {
    const { source } = pluginUpdates.get(pluginId);
    DopplerUI.run(button, async () => {
        const data = await changePlugin('install', { source, plugin: pluginId });
        // The new version may use Python packages an owner has not approved yet.
        if (needsPackages(data)) {
            reviewPackages(pluginId);
            return data;
        }
        if (data.error) throw new Error(`${pluginId} was updated but failed to load:\n${data.error}`);
        return data;
    }, {
        busy: 'Updating...',
        done: data => `${pluginId} updated to version ${data.version}.`
            + (needsPackages(data) ? ' It needs Python packages you have to approve before it starts.' : ''),
    });
}

// ---------------------------------------------------------------------
// PLUGIN BROWSER
//
// The bot cannot install anything itself: the plugins directory and the trust
// configuration are read-only in its container. Everything here goes through
// the bot to the broker, which is the only component allowed to write them.

function switchPluginView(view) {
    const paneId = { installed: 'pluginInstalled', browse: 'pluginBrowse', sources: 'pluginSources' }[view];
    document.querySelectorAll('.plugin-view').forEach(pane => pane.classList.toggle('hidden', pane.id !== paneId));
    pressOnly('#tab-plugins .seg-btn', `plgview-btn-${view}`);

    if (view === 'browse') {
        $('pluginCatalog').innerHTML = '<p class="text-xs text-gray-400">Loading catalogue...</p>';
        loadCatalog();
    }
    if (view === 'sources') loadPluginSources();
    if (view === 'installed') loadPlugins();
}

function trustBadge(trusted) {
    return trusted
        ? '<span class="text-[10px] text-green-400 font-semibold">✓ TRUSTED</span>'
        : '<span class="text-[10px] text-amber-400 font-semibold">⚠ UNTRUSTED</span>';
}

function renderCatalogEntry(entry) {
    const services = (entry.services || []).length
        ? `<span class="text-[10px] text-amber-400" title="This plugin runs a container of its own">📦 runs ${escapeHtml((entry.services || []).join(', '))}</span>`
        : '';

    // With an update, the notice below has the button for it.
    const reinstall = entry.update ? ''
        : `<button type="button" onclick="installPlugin(${jsArg(entry.source)}, '${entry.id}', this)" data-run="plugin:${entry.id}" data-act="install:${escapeHtml(entry.source)}"
               class="bg-[#1e1f22] hover:bg-[#35373c] border border-[#3f4147] text-gray-300 px-3 py-1.5 rounded transition text-xs font-semibold">
               ⬆ Reinstall
           </button>`;

    const action = entry.installed
        ? `${reinstall}
           <button type="button" onclick="uninstallPlugin('${entry.id}', this)" data-run="plugin:${entry.id}" data-act="uninstall"
               class="bg-red-600/80 hover:bg-red-600 text-white px-3 py-1.5 rounded transition text-xs font-semibold">
               🗑 Uninstall
           </button>`
        : `<button type="button" onclick="installPlugin(${jsArg(entry.source)}, '${entry.id}', this)" data-run="plugin:${entry.id}" data-act="install:${escapeHtml(entry.source)}"
               class="bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-1.5 rounded transition text-xs font-bold">
               ⬇ Install
           </button>`;

    const installedNote = entry.installed
        ? `<span class="text-[10px] text-gray-500">installed v${escapeHtml(entry.installed_version || '?')}</span>`
        : '';

    return `
    <div class="bg-[#2b2d31] rounded-lg border border-[#3f4147] shadow-lg">
    <div class="p-4 sm:p-5 flex flex-col sm:flex-row sm:items-start justify-between gap-4">
        <div class="flex items-start gap-3">
            <span class="text-2xl leading-none">${escapeHtml(entry.icon || '🧩')}</span>
            <div class="min-w-0">
                <h3 class="text-white font-bold flex items-center gap-x-2 flex-wrap">
                    ${escapeHtml(entry.name || entry.id)}
                    <span class="text-[10px] text-gray-500 font-mono">v${escapeHtml(entry.version || '?')}</span>
                    ${trustBadge(entry.trusted)}
                    ${installedNote}
                </h3>
                <p class="text-xs text-gray-400 mt-1">${escapeHtml(entry.description || '')}</p>
                <p class="text-[10px] text-gray-500 mt-1 font-mono">
                    ${escapeHtml(entry.id)}${entry.author ? ' · ' + escapeHtml(entry.author) : ''} · from ${escapeHtml(entry.source_label || entry.source)}
                    ${services}
                </p>
            </div>
        </div>
        <div class="flex items-center justify-end gap-2 shrink-0">${action}</div>
    </div>
    ${entry.update ? `<div data-update-slot="${entry.id}"></div>` : ''}
    </div>`;
}

async function loadCatalog() {
    const list = document.getElementById('pluginCatalog');
    if (!list) return;

    try {
        const data = await api('GET', BOT_BASE + '/api/plugins/catalog');

        // A source that cannot be reached is reported rather than silently
        // dropped, so a typo in a repo name is visible.
        const errors = Object.entries(data.errors || {})
            .map(([name, message]) =>
                `<p class="text-[11px] text-red-400 bg-red-500/10 border border-red-500/30 rounded p-2 font-mono break-words">${escapeHtml(name)}: ${escapeHtml(message)}</p>`)
            .join('');

        const entries = (data.plugins || []).map(renderCatalogEntry).join('');
        list.innerHTML = errors + (entries || '<p class="text-xs text-gray-400">No plugins offered by the configured sources.</p>');
        noteUpdates(data);
    } catch (e) {
        list.innerHTML = `<p class="text-xs text-red-400">${escapeHtml(e.message)}</p>`;
    }
}

function refreshCatalog(button) {
    DopplerUI.run(button, loadCatalog, { busy: 'Refreshing...' });
}

async function installPlugin(source, pluginId, button) {
    if (!await DopplerUI.confirm({
        title: `Install ${pluginId} from ${source}?`,
        text: "This runs someone else's code inside your bot.",
        action: 'Install',
    })) return;

    DopplerUI.run(button, async () => {
        const data = await changePlugin('install', { source, plugin: pluginId });
        if (needsPackages(data)) reviewPackages(pluginId);
        else if (data.error) throw new Error(`${pluginId} was installed but failed to load:\n${data.error}`);
        return data;
    }, { busy: 'Installing...', done: data => `${pluginId} installed${needsPackages(data) ? '. It needs Python packages'
        : data.running ? ' and running' : ''}.` });
}

function needsPackages(plugin) {
    return Boolean(plugin.packages_needed && plugin.packages_needed.length);
}

// Shows which Python packages a plugin needs, and installs them if approved.
// Without a button, the messages at the top say what is going on.
async function reviewPackages(pluginId, button = null) {
    const plan = await DopplerUI.run(button,
        () => api('GET', `${BOT_BASE}/api/plugins/packages?plugin=${encodeURIComponent(pluginId)}`), { busy: 'Checking...' });
    if (!plan) return;

    if (!await DopplerUI.confirm({
        title: `Install Python packages for ${pluginId}?`,
        text: "They come from PyPI, and their code runs inside your bot like the plugin's own.\n\n"
            + plan.packages.map(p => `• ${p.name} ${p.version}${p.requested ? '' : ' (needed by the others)'}${p.summary ? `: ${p.summary}` : ''}`).join('\n'),
        action: 'Approve and install',
    })) return;

    if (!button) DopplerUI.toast(`Installing packages for ${pluginId}...`);
    await DopplerUI.run(button, async () => {
        const data = await changePlugin('packages/approve', { plugin: pluginId, fingerprint: plan.fingerprint });
        if (data.error && !data.restart_needed) throw new Error(`The packages were installed, but ${pluginId} failed to load:\n${data.error}`);
        return data;
    }, {
        busy: 'Installing...',
        done: data => data.restart_needed ? 'Packages installed. Restart the bot to use the new versions.'
            : `Packages installed${data.running ? ` and ${pluginId} is running` : ''}.`,
    });
}

async function uninstallPlugin(pluginId, button) {
    if (!await DopplerUI.confirm({
        title: `Uninstall ${pluginId}?`,
        text: 'Its files and any containers it started are removed, for every bot. Its saved settings are kept.',
        action: 'Uninstall',
        danger: true,
    })) return;

    DopplerUI.run(button, () => changePlugin('uninstall', { plugin: pluginId }),
        { busy: 'Uninstalling...', done: `${pluginId} uninstalled.` });
}

function renderSourceRow(source, installedCount) {
    return `
    <div class="bg-[#2b2d31] p-4 rounded-lg border border-[#3f4147] flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div class="min-w-0">
            <h4 class="text-white font-bold text-sm flex items-center gap-x-2 flex-wrap">
                ${escapeHtml(source.label || source.name)} ${trustBadge(source.trusted)}
            </h4>
            <p class="text-[11px] text-gray-400 mt-1 font-mono break-words">
                ${escapeHtml(source.repo)} · ${escapeHtml(source.branch)}
                ${installedCount ? `· ${installedCount} installed` : ''}
            </p>
        </div>
        <div class="flex items-center justify-between sm:justify-end gap-3 shrink-0">
            <label class="flex items-center gap-2 cursor-pointer" title="Trusted sources may run sidecar containers">
                <span class="text-[10px] text-gray-400 uppercase font-bold">Trusted</span>
                <input type="checkbox" ${source.trusted ? 'checked' : ''} class="switch"
                    data-run="source:${escapeHtml(source.name)}" data-act="trust" onchange="setSourceTrust(${jsArg(source.name)}, this)">
            </label>
            <button type="button" onclick="removePluginSource(${jsArg(source.name)}, this)" data-run="source:${escapeHtml(source.name)}" data-act="remove"
                class="bg-[#1e1f22] hover:bg-red-600/80 border border-[#3f4147] text-gray-300 hover:text-white px-3 py-1.5 rounded transition text-xs font-semibold">
                Remove
            </button>
        </div>
    </div>`;
}

async function loadPluginSources() {
    const list = document.getElementById('sourcesList');
    if (!list) return;

    try {
        const data = await api('GET', BOT_BASE + '/api/plugins/sources');
        const installed = data.installed || {};
        const counts = {};
        Object.values(installed).forEach(entry => {
            counts[entry.source] = (counts[entry.source] || 0) + 1;
        });

        const rows = (data.sources || []).map(s => renderSourceRow(s, counts[s.name] || 0)).join('');
        list.innerHTML = rows || '<p class="text-xs text-gray-400">No sources configured.</p>';
        DopplerUI.restore();
    } catch (e) {
        list.innerHTML = `<p class="text-xs text-red-400">${escapeHtml(e.message)}</p>`;
    }
}

function addPluginSource(event) {
    event.preventDefault();
    const name = $('source-name').value.trim();
    const repo = $('source-repo').value.trim();
    const branch = $('source-branch').value.trim() || 'main';

    DopplerUI.run(event.target.querySelector('[type="submit"]'), async () => {
        if (!name || !repo) throw new Error('A short name and an owner/repository are both required.');
        await api('POST', BOT_BASE + '/api/plugins/sources/add', { name, repo, branch, label: name });
        $('source-name').value = '';
        $('source-repo').value = '';
        await loadPluginSources();
    }, { busy: 'Adding...', done: `Source ${name} added.` });
}

async function setSourceTrust(name, control) {
    const trusted = control.checked;
    if (trusted && !await DopplerUI.confirm({
        title: `Trust ${name}?`,
        text: 'Plugins from a trusted source may start containers of their own and add pages to this dashboard.',
        action: 'Trust source',
    })) {
        control.checked = false;
        return;
    }

    DopplerUI.run(control, async () => {
        try {
            await api('POST', BOT_BASE + '/api/plugins/sources/trust', { name, trusted });
        } finally {
            // Trust decides whether its plugins may have pages.
            await Promise.all([loadPluginSources(), loadPluginPages()]);
        }
    }, { done: `${name} is ${trusted ? 'now' : 'no longer'} trusted.` });
}

async function removePluginSource(name, button) {
    if (!await DopplerUI.confirm({
        title: `Remove the source ${name}?`,
        text: 'Plugins already installed from it stay, but stop being trusted.',
        action: 'Remove source',
        danger: true,
    })) return;

    DopplerUI.run(button, async () => {
        await api('POST', BOT_BASE + '/api/plugins/sources/remove', { name, trusted: false });
        await Promise.all([loadPluginSources(), loadPluginPages()]);
    }, { busy: 'Removing...', done: `Source ${name} removed.` });
}

// ---------------------------------------------------------------------
// PROVIDERS (AI)
//
// The broker holds these keys in a volume the bot container cannot see, and
// never returns their values — only whether each one is set. So this form is
// built from that metadata, and an untouched field means "leave as is".
//
// Only credentials live here. A plugin that can pick between backends declares
// that choice as its own setting instead — the translator's free-or-AI switch,
// for one.

const PROVIDER_SECTIONS = [
    {
        section: 'ai',
        title: 'AI chat',
        // One entry per provider: the key it needs, and where that key comes
        // from. Only the selected provider's field is shown -- three boxes when
        // two of them can never apply is just three chances to fill in the
        // wrong one.
        providers: [
            {
                id: 'gemini',
                modelKey: 'gemini_model',
                label: 'Google Gemini',
                key: 'gemini_api_key',
                keyLabel: 'Gemini API key',
                url: 'https://aistudio.google.com/apikey',
                site: 'Google AI Studio',
                steps: [
                    'Sign in with a Google account.',
                    'Open Google AI Studio and choose "Get API key".',
                    'Create a key in a new or existing project, then copy it.',
                ],
                note: 'Has a free tier, capped at a small number of requests per day.',
            },
            {
                id: 'deepseek',
                modelKey: 'deepseek_model',
                label: 'DeepSeek',
                key: 'deepseek_api_key',
                keyLabel: 'DeepSeek API key',
                url: 'https://platform.deepseek.com/api_keys',
                site: 'the DeepSeek platform',
                steps: [
                    'Create an account and sign in.',
                    'Open API keys and create one. It is shown once, so copy it now.',
                    'Top the balance up: requests fail without credit.',
                ],
                note: 'Paid only. There is no free tier.',
            },
            {
                id: 'chatgpt',
                modelKey: 'chatgpt_model',
                label: 'ChatGPT',
                key: 'chatgpt_api_key',
                keyLabel: 'OpenAI API key',
                url: 'https://platform.openai.com/api-keys',
                site: 'the OpenAI platform',
                steps: [
                    'Create an account and sign in.',
                    'Add a payment method under Billing.',
                    'Open API keys, create a secret key and copy it. It is shown once.',
                ],
                note: 'Paid only. An account without billing set up returns quota errors.',
            },
        ],
    },
];

// The last payload from /api/providers, so changing the dropdown can redraw the
// section without asking the broker again.
let providerState = {};

function providerGuide(provider) {
    const steps = provider.steps
        .map(step => `<li>${escapeHtml(step)}</li>`)
        .join('');

    return `
        <details class="mt-2 group">
            <summary class="text-[11px] text-indigo-400 hover:text-indigo-300 cursor-pointer select-none font-semibold">
                Where do I get an API key?
            </summary>
            <div class="mt-2 p-3 bg-[#1e1f22] border border-[#3f4147] rounded-lg space-y-2">
                <ol class="list-decimal list-inside space-y-1 text-[11px] text-gray-300">${steps}</ol>
                <p class="text-[11px] text-gray-400">${escapeHtml(provider.note)}</p>
                <a href="${escapeHtml(provider.url)}" target="_blank" rel="noopener noreferrer"
                   class="inline-block text-[11px] font-semibold text-indigo-400 hover:text-indigo-300">
                    Open ${escapeHtml(provider.site)} ↗
                </a>
            </div>
        </details>`;
}


// The list comes from the provider itself rather than being hardcoded here: a
// list written into the dashboard would be out of date within a release.
async function loadProviderModels(section, providerId) {
    const select = document.getElementById(`prov_${section}_model`);
    const note = document.getElementById(`prov_${section}_model_note`);
    if (!select) return;

    const spec = PROVIDER_SECTIONS.find(s => s.section === section);
    const provider = spec && spec.providers.find(p => p.id === providerId);
    const stored = provider ? ((providerState[section] || {})[provider.modelKey] || '') : '';

    const fail = (message) => {
        select.innerHTML = `<option value="${escapeHtml(stored)}">${escapeHtml(stored || 'unavailable')}</option>`;
        select.disabled = true;
        note.textContent = message;
        note.className = 'text-[11px] text-amber-400 mt-1';
    };

    try {
        const res = await fetch(`${BOT_BASE}/api/providers/models?provider=${encodeURIComponent(providerId)}`);
        const data = await res.json();
        if (!res.ok || data.status !== 'ok') {
            fail(data.detail || data.message || 'Could not list the models.');
            return;
        }

        const models = data.models || [];
        // A model that is set but no longer listed still works often enough --
        // deepseek-chat is not in DeepSeek's own listing yet answers fine. It
        // stays selectable rather than being silently swapped out.
        const options = models.slice();
        if (stored && !options.includes(stored)) options.unshift(stored);

        select.disabled = false;
        select.innerHTML =
            `<option value="">Default (${escapeHtml(data.default || 'provider default')})</option>` +
            options.map(m =>
                `<option value="${escapeHtml(m)}" ${m === stored ? 'selected' : ''}>${escapeHtml(m)}` +
                `${m === stored && !models.includes(m) ? ' — not listed' : ''}</option>`).join('');

        note.textContent = `${models.length} model(s) offered by this key.`;
        note.className = 'text-[11px] text-gray-500 mt-1';
    } catch (e) {
        fail('Error connecting to the server.');
    }
}

function renderProviderSection(spec, state, currentId) {
    const configured = (state && state.configured) || {};
    const current = currentId || (state && state.provider) || spec.providers[0].id;
    const provider = spec.providers.find(p => p.id === current) || spec.providers[0];

    const options = spec.providers
        .map(p => `<option value="${p.id}" ${provider.id === p.id ? 'selected' : ''}>${escapeHtml(p.label)}</option>`)
        .join('');

    // Keys for the other providers stay stored; saying so stops the next switch
    // looking like the key was lost.
    const others = spec.providers
        .filter(p => p.id !== provider.id && configured[p.key])
        .map(p => p.label);
    const otherNote = others.length
        ? `<p class="text-[11px] text-gray-500">Also stored: ${escapeHtml(others.join(', '))}.</p>`
        : '';

    return `
    <div class="space-y-4 pb-5 border-b border-[#3f4147] last:border-0">
        <h4 class="text-sm font-bold text-white">${escapeHtml(spec.title)}</h4>
        <div>
            <label for="prov_${spec.section}_provider" class="block text-xs font-bold text-gray-400 uppercase mb-1.5">Provider</label>
            <select id="prov_${spec.section}_provider" onchange="switchProvider('${spec.section}')"
                class="w-full bg-[#1e1f22] border border-[#3f4147] rounded-lg p-2.5 text-white text-sm focus:outline-none focus:border-indigo-500 transition">
                ${options}
            </select>
        </div>
        <div>
            <label for="prov_${spec.section}_model" class="block text-xs font-bold text-gray-400 uppercase mb-1.5">Model</label>
            <select id="prov_${spec.section}_model"
                class="w-full bg-[#1e1f22] border border-[#3f4147] rounded-lg p-2.5 text-white text-sm focus:outline-none focus:border-indigo-500 transition">
                <option value="">Loading...</option>
            </select>
            <p id="prov_${spec.section}_model_note" class="text-[11px] text-gray-400 mt-1"></p>
        </div>
        <div>
            <label for="prov_${spec.section}_key" class="block text-xs font-bold text-gray-400 uppercase mb-1.5">
                ${escapeHtml(provider.keyLabel)}
                ${configured[provider.key]
                    ? '<span class="text-[10px] text-green-400 font-semibold ml-1">✓ set</span>'
                    : '<span class="text-[10px] text-gray-500 font-semibold ml-1">not set</span>'}
            </label>
            <input type="password" id="prov_${spec.section}_key" autocomplete="off"
                placeholder="${configured[provider.key] ? 'Saved — type to replace' : 'Not set'}"
                class="w-full bg-[#1e1f22] border border-[#3f4147] rounded-lg p-2.5 text-white font-mono text-sm focus:outline-none focus:border-indigo-500 transition">
            ${providerGuide(provider)}
        </div>
        ${otherNote}
        <button type="button" onclick="saveProviders('${spec.section}', this)"
            class="bg-indigo-600 hover:bg-indigo-500 text-white font-bold px-6 py-2 rounded transition shadow-md text-sm">
            💾 Save
        </button>
    </div>`;
}

// Redraw one section for the provider now selected, keeping anything already
// typed into the key field.
function switchProvider(section) {
    const spec = PROVIDER_SECTIONS.find(s => s.section === section);
    const host = document.getElementById('providersForm');
    if (!spec || !host) return;

    const chosen = document.getElementById(`prov_${section}_provider`).value;
    host.innerHTML = PROVIDER_SECTIONS
        .map(s => renderProviderSection(s, providerState[s.section], s.section === section ? chosen : null))
        .join('');
    PROVIDER_SECTIONS.forEach(s => {
        const sel = document.getElementById(`prov_${s.section}_provider`);
        if (sel) loadProviderModels(s.section, sel.value);
    });
}

async function loadProviders() {
    const host = document.getElementById('providersForm');
    if (!host) return;

    try {
        const res = await fetch(BOT_BASE + '/api/providers');
        const data = await res.json();
        if (!res.ok) {
            host.innerHTML = `<p class="text-xs text-red-400">${escapeHtml(data.detail || 'Could not reach the broker.')}</p>`;
            return;
        }
        providerState = data.providers || {};
        host.innerHTML = PROVIDER_SECTIONS
            .map(spec => renderProviderSection(spec, providerState[spec.section]))
            .join('');
        PROVIDER_SECTIONS.forEach(spec => {
            const chosen = document.getElementById(`prov_${spec.section}_provider`);
            if (chosen) loadProviderModels(spec.section, chosen.value);
        });
    } catch (e) {
        host.innerHTML = '<p class="text-xs text-red-400">Error connecting to the server.</p>';
    }
}

function saveProviders(section, button) {
    const spec = PROVIDER_SECTIONS.find(s => s.section === section);
    if (!spec) return;

    const chosen = document.getElementById(`prov_${section}_provider`).value;
    const provider = spec.providers.find(p => p.id === chosen) || spec.providers[0];
    const values = { provider: provider.id };

    // An empty field means "keep whatever is stored", so a saved key survives
    // saving the form without retyping it -- and the keys belonging to the
    // providers not shown are left untouched for the same reason.
    const field = document.getElementById(`prov_${section}_key`);
    if (field && field.value.trim()) values[provider.key] = field.value.trim();

    // Always sent, including empty, because empty is a real choice here: it
    // means "use whatever the provider module defaults to".
    const modelField = document.getElementById(`prov_${section}_model`);
    if (modelField && !modelField.disabled) values[provider.modelKey] = modelField.value;

    DopplerUI.run(button, async () => {
        await api('POST', BOT_BASE + '/api/providers', { section, values });
        await loadProviders();
    }, { busy: 'Saving...', done: 'Provider settings saved.' });
}

// ---------------------------------------------------------------------
// PLUGIN PAGES
//
// A plugin's own page runs in an iframe with sandbox="allow-scripts" and,
// deliberately, no allow-same-origin. The frame therefore gets an opaque
// origin: it cannot read the dashboard's DOM, cannot send its cookies, and
// cannot call the dashboard's API on the operator's behalf. Without that, a
// plugin's page could simply POST to /api/plugins/sources/trust and mark its
// own source trusted — defeating the one boundary that actually holds.
//
// Everything it needs goes through postMessage to the shim below, which only
// ever forwards to that plugin's own endpoints.

const pluginFrames = new Map();   // iframe element -> { id: plugin id, guild: server it was opened for }

// Injected ahead of the plugin's own HTML.
const PLUGIN_PAGE_SHIM = `<script>
(function () {
    let seq = 0;
    const pending = new Map();

    window.addEventListener('message', function (event) {
        const msg = event.data;
        if (!msg || msg.__doppler !== 'reply') return;
        const entry = pending.get(msg.id);
        if (!entry) return;
        pending.delete(msg.id);
        if (msg.error) entry.reject(new Error(msg.error));
        else entry.resolve(msg.result);
    });

    function request(payload) {
        const id = ++seq;
        payload.id = id;
        return new Promise(function (resolve, reject) {
            pending.set(id, { resolve: resolve, reject: reject });
            parent.postMessage(payload, '*');
        });
    }

    window.doppler = {
        // Call one of this plugin's own declared endpoints. A File or Blob as
        // the body is sent as it is, anything else as JSON.
        call: function (method, path, body) {
            return request({ __doppler: 'call', method: method, path: path, body: body });
        },
        // The bot's name and avatar. Read-only, and the same for every page, so
        // it comes from the host rather than each plugin serving its own copy.
        bot: function () {
            return request({ __doppler: 'bot' });
        },
        // The server whose settings the page is showing. Calls to the plugin's
        // endpoints are already about it.
        server: function () {
            return request({ __doppler: 'server' });
        },
        // Who is signed in to the dashboard. For showing: the plugin's endpoints
        // are told by the dashboard itself, not by the page.
        user: function () {
            return request({ __doppler: 'user' });
        }
    };
})();
<\/script>`;

window.addEventListener('message', async event => {
    const msg = event.data;
    if (!msg || !['call', 'bot', 'server', 'user'].includes(msg.__doppler)) return;

    // A sandboxed frame's origin is the string "null", so it proves nothing.
    // Identify the sender by its window instead: that cannot be forged.
    let owner = null;
    for (const [frame, entry] of pluginFrames) {
        if (frame.contentWindow === event.source) { owner = entry; break; }
    }
    if (!owner) return;

    const reply = (result, error) =>
        event.source.postMessage({ __doppler: 'reply', id: msg.id, result, error }, '*');

    if (msg.__doppler === 'server') {
        const server = botServers.find(s => owner.guild ? s.id === owner.guild : s.is_home);
        if (server) reply({ id: server.id, name: server.name, is_main: server.is_home });
        else reply(null, 'The bot is not connected to a server yet.');
        return;
    }

    if (msg.__doppler === 'user') {
        const { userId, userName, role } = document.body.dataset;
        reply(userId ? { id: userId, name: userName, role } : null);
        return;
    }

    if (msg.__doppler === 'bot') {
        try {
            const res = await fetch(BOT_BASE + '/api/bot-info');
            const data = await res.json().catch(() => ({}));
            // Without this a 404 resolves as if it were the bot's identity, and
            // the page silently renders its placeholder instead of reporting.
            if (!res.ok) reply(null, data.detail || `HTTP ${res.status}`);
            else reply(data);
        } catch (e) {
            reply(null, String(e));
        }
        return;
    }

    const path = typeof msg.path === 'string' ? msg.path : '';
    if (!path.startsWith('/') || path.includes('..')) {
        reply(null, 'Invalid path');
        return;
    }

    try {
        // Confined to this plugin's own endpoints — the frame cannot name
        // another plugin, let alone a dashboard route.
        const res = await fetch(`${BOT_BASE}/api/plugin/${owner.id}${path}`, {
            method: (msg.method || 'GET').toUpperCase(),
            headers: {
                ...(msg.body === undefined ? {}
                    : { 'Content-Type': msg.body instanceof Blob ? msg.body.type || 'application/octet-stream' : 'application/json' }),
                ...(owner.guild ? { 'X-Doppler-Guild': owner.guild } : {}),
            },
            body: msg.body === undefined || msg.body instanceof Blob ? msg.body : JSON.stringify(msg.body),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) reply(null, data.detail || data.message || `HTTP ${res.status}`);
        else reply(data);
    } catch (e) {
        reply(null, String(e));
    }
});

// Which groups the operator closed, remembered by this browser.
const CLOSED_GROUPS_KEY = 'doppler.closedGroups';

function closedGroups() {
    try {
        return new Set(JSON.parse(localStorage.getItem(CLOSED_GROUPS_KEY)) || []);
    } catch (e) {
        return new Set();
    }
}

function setGroupOpen(group, open) {
    group.firstElementChild.setAttribute('aria-expanded', String(open));
    group.lastElementChild.hidden = !open;
}

function pageGroups(pages) {
    const groups = new Map();
    pages.forEach(page => {
        const author = (page.author || '').trim();
        const name = author ? `${author}'s Plugins` : 'Other Plugins';
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(page);
    });
    return groups;
}

function renderPluginNav(pages) {
    const closed = closedGroups();
    const nav = $('pluginNav');
    nav.innerHTML = '';

    for (const [name, members] of pageGroups(pages)) {
        const group = document.createElement('div');
        group.className = 'nav-group';
        group.innerHTML = `
            <button type="button"><span>${escapeHtml(name)}</span><span class="nav-chevron" aria-hidden="true">▶</span></button>
            <div>${members.map(page => `
                <a href="#plugin-${escapeHtml(page.plugin)}" data-tab="plugin-${escapeHtml(page.plugin)}" class="nav-link">
                    <span class="nav-icon" aria-hidden="true">${escapeHtml(page.icon)}</span><span>${escapeHtml(page.title)}</span>
                </a>`).join('')}
            </div>`;
        // innerHTML leaves whitespace around these two, not other elements.
        const [button, links] = group.children;
        links.id = `nav-group-${nav.children.length}`;
        button.setAttribute('aria-controls', links.id);
        button.addEventListener('click', () => {
            const open = links.hidden;
            setGroupOpen(group, open);
            const names = closedGroups();
            if (open) names.delete(name);
            else names.add(name);
            try {
                localStorage.setItem(CLOSED_GROUPS_KEY, JSON.stringify([...names]));
            } catch (e) {
                // Without storage the group is only closed until a reload.
            }
        });
        setGroupOpen(group, !closed.has(name));
        nav.appendChild(group);
    }
}

let pluginPagesRetry;

async function loadPluginPages() {
    clearTimeout(pluginPagesRetry);
    const guild = selectedGuild;
    let pages;
    try {
        pages = (await api('GET', BOT_BASE + '/api/plugin-pages' + guildQuery(guild))).pages || [];
        if (guild !== selectedGuild) return;
    } catch (e) {
        if (guild !== selectedGuild) return;
        // Usually a bot that is still starting. Its pages appear once it answers.
        pluginPagesRetry = setTimeout(loadPluginPages, 5000);
        return;
    }

    // Disabling or uninstalling a plugin has to take its page with it, or the
    // dashboard keeps offering one that no longer answers.
    const live = new Set(pages.map(p => p.plugin));
    document.querySelectorAll('.tab-content[data-plugin]').forEach(pane => {
        if (live.has(pane.dataset.plugin)) return;
        pluginFrames.delete(pane.querySelector('iframe'));
        pane.remove();
    });

    pages.forEach(page => {
        const existing = $(`tab-plugin-${page.plugin}`);
        if (existing) {
            updatePane(existing, page);
            return;
        }
        const pane = document.createElement('div');
        pane.id = `tab-plugin-${page.plugin}`;
        pane.className = 'tab-content hidden';
        pane.dataset.plugin = page.plugin;
        updatePane(pane, page);
        $('content').appendChild(pane);
    });

    renderPluginNav(pages);
    pluginPagesKnown = true;

    // Open the page the address asked for, or leave one that is gone. A tab
    // that is already open only needs its link marked again.
    const current = document.querySelector('.tab-content:not(.hidden)');
    if (current && current.id === `tab-${location.hash.slice(1)}` && current.dataset.plugin) {
        const link = document.querySelector(`#sidebar a[data-tab="${location.hash.slice(1)}"]`);
        link.setAttribute('aria-current', 'page');
        setGroupOpen(link.closest('.nav-group'), true);
        openPluginPage(`plugin-${current.dataset.plugin}`);
    } else if (location.hash.startsWith('#plugin-')) {
        openTabFromAddress();
    }
}

function updatePane(pane, page) {
    pane.dataset.title = page.title;
    pane.dataset.ui = page.ui ? '1' : '';
    setPageAvailable(pane, page);
    if (pane.dataset.revision && page.revision && pane.dataset.revision !== page.revision) offerRefresh(pane);
}

// Someone else, or another bot's dashboard, may update a plugin while its page
// is open here. The page is not swapped by itself: it may hold unsaved work.
function offerRefresh(pane) {
    if (pane.querySelector('.page-notice') || !pane.querySelector('iframe')) return;
    const notice = document.createElement('div');
    notice.className = 'page-notice';
    notice.setAttribute('role', 'status');
    notice.innerHTML = `<p>${escapeHtml(pane.dataset.title)} was updated. Refreshing discards anything unsaved on this page.</p>
        <button type="button" class="shrink-0 bg-indigo-600 hover:bg-indigo-500 text-white font-bold px-4 py-1.5 rounded transition text-xs">Refresh</button>`;
    notice.querySelector('button').addEventListener('click', () => refreshPluginPage(pane.dataset.plugin));
    // Before the frame: moving the frame itself would load it again.
    pane.prepend(notice);
}

function refreshPluginPage(pluginId) {
    const pane = $(`tab-plugin-${pluginId}`);
    if (!pane) return;
    resetPluginPage(pane);
    if (!pane.classList.contains('hidden')) openPluginPage(`plugin-${pluginId}`);
}

function watchPluginPages() {
    const look = async () => {
        if (document.hidden || !pluginFrames.size) return;
        const guild = selectedGuild;
        try {
            const pages = (await api('GET', BOT_BASE + '/api/plugin-pages' + guildQuery(guild))).pages || [];
            if (guild !== selectedGuild) return;
            pages.forEach(page => {
                const pane = $(`tab-plugin-${page.plugin}`);
                if (pane) updatePane(pane, page);
            });
        } catch (e) {
            // Asked again in a minute.
        }
    };
    setInterval(look, 60 * 1000);
    document.addEventListener('visibilitychange', look);
}

// The shared styles and doppler.ui, for the pages that ask for them. Put into
// the page as text, because the sandboxed frame should not need the dashboard.
let sharedUi = null;

function loadSharedUi() {
    const read = async name => {
        const res = await fetch(`/static/${name}`, { cache: 'no-cache' });
        if (!res.ok) throw new Error(`Could not load the shared styles (HTTP ${res.status}).`);
        return res.text();
    };
    sharedUi = sharedUi || Promise.all(['plugin-ui.css', 'feedback.css', 'feedback.js'].map(read))
        .then(([styles, feedback, script]) =>
            `<style>${styles}\n${feedback}</style><script>${script}\nwindow.doppler.ui = DopplerUI;<\/script>`)
        .catch(error => {
            sharedUi = null;
            throw error;
        });
    return sharedUi;
}

function paneMessage(pane, html) {
    pane.innerHTML = `<div class="m-4 lg:m-0 bg-[#2b2d31] p-6 rounded-lg border border-[#3f4147] text-sm text-gray-300 space-y-4">${html}</div>`;
}

// What to say instead of the page while a server is selected that the plugin
// does nothing in; empty when the page can be shown.
function setPageAvailable(pane, page) {
    const why = page.active ? ''
        : page.per_server ? 'off' : 'main-only';
    if (pane.dataset.why === why) return;
    pane.dataset.why = why;
    resetPluginPage(pane);
}

function resetPluginPage(pane) {
    pluginFrames.delete(pane.querySelector('iframe'));
    delete pane.dataset.loaded;
    delete pane.dataset.revision;
    pane.replaceChildren();
}

// After another server is selected. The open page loads again once it is known
// whether the plugin is on there.
function resetPluginPages() {
    document.querySelectorAll('.tab-content[data-plugin]').forEach(resetPluginPage);
}

let pageLoads = 0;

// Loaded on first open rather than up front: a page nobody visits should not
// cost a request, and its scripts should not be running in the background.
async function openPluginPage(tabName) {
    const pane = $(`tab-${tabName}`);
    if (!pane || pane.dataset.loaded) return;
    if (pane.dataset.why) {
        paneMessage(pane, pane.dataset.why === 'off'
            ? `<p>${escapeHtml(pane.dataset.title)} is off in ${escapeHtml(selectedServerName())}. ${document.body.dataset.role === 'moderator' ? 'Someone who manages the plugins can turn it on.' : 'Turn it on under <a href="#plugins" class="text-indigo-400 hover:underline">Plugins</a>.'}</p>`
            : `<p>${escapeHtml(pane.dataset.title)} only works in the main server. Select that one in the menu to open it.</p>`);
        return;
    }
    const guild = selectedGuild;
    // Different for each load, so one that was reset meanwhile can tell.
    const load = String(++pageLoads);
    pane.dataset.loaded = load;
    paneMessage(pane, '<p role="status"><span class="dui-busy"></span>Loading the page...</p>');

    const pluginId = pane.dataset.plugin;
    try {
        const [data, shared] = await Promise.all([
            api('GET', `${BOT_BASE}/api/plugin-page/${pluginId}`),
            pane.dataset.ui ? loadSharedUi() : '',
        ]);

        // Another server was selected or the plugin updated meanwhile, and the
        // page loads again for that.
        if (guild !== selectedGuild || pane.dataset.loaded !== load) return;

        const frame = document.createElement('iframe');
        frame.className = 'page-frame';
        frame.title = pane.dataset.title;
        // allow-modals as well: without it confirm() silently returns false and
        // alert() does nothing, so a page's "are you sure?" never opens and its
        // error reporting disappears. Pages come from trusted sources only.
        frame.setAttribute('sandbox', 'allow-scripts allow-modals');
        frame.srcdoc = PLUGIN_PAGE_SHIM + shared + data.html;

        pluginFrames.set(frame, { id: pluginId, guild });
        pane.dataset.revision = data.revision || '';
        pane.replaceChildren(frame);
    } catch (e) {
        if (guild !== selectedGuild || pane.dataset.loaded !== load) return;
        delete pane.dataset.loaded;
        paneMessage(pane, `<p class="text-red-400">${escapeHtml(e.message)}</p>
            <button type="button" onclick="openPluginPage('${tabName}')"
                class="bg-indigo-600 hover:bg-indigo-500 text-white font-bold px-4 py-2 rounded transition text-sm">Try again</button>`);
    }
}
