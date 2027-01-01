// Which Discord server the dashboard shows settings for, and the list of servers
// the bot is in. Only bots allowed in several servers ever see the picker.

// '' is the main server: its settings are the plugin's ordinary ones, so
// everything works as it does for a bot with one server.
let selectedGuild = '';
let botServers = [];

const SELECTED_GUILD_KEY = `doppler.server.${document.body.dataset.botId}`;

const guildQuery = guild => guild ? `?guild=${encodeURIComponent(guild)}` : '';

function selectedServerName() {
    const server = botServers.find(s => selectedGuild ? s.id === selectedGuild : s.is_home);
    return server ? server.name : 'the main server';
}

function storedGuild() {
    try {
        return localStorage.getItem(SELECTED_GUILD_KEY) || '';
    } catch (e) {
        return '';
    }
}

let serversRetry;
let firstLoad = true;

// Answers once the selection is known, also if that is only because the bot
// cannot be asked yet.
async function loadServers() {
    clearTimeout(serversRetry);
    let data;
    try {
        data = await api('GET', BOT_BASE + '/api/servers');
    } catch (e) {
        serversRetry = setTimeout(loadServers, 5000);
        const list = $('serversList');
        if (list && !botServers.length) list.innerHTML = `<p class="text-xs text-red-400">${escapeHtml(e.message)}</p>`;
        return;
    }

    botServers = data.servers;
    renderServerPicker(data);
    if (IS_OWNER) renderServerList(data);

    // The one chosen last time, unless the bot has left it.
    const wanted = firstLoad ? storedGuild() : selectedGuild;
    firstLoad = false;
    const still = data.servers.some(s => s.id === wanted && !s.is_home);
    selectGuild(data.several && still ? wanted : '');
}

// Set when the page loads, so that nothing asks for settings before then.
let serversReady = Promise.resolve();

function selectGuild(guild) {
    $('serverPicker').value = guild;
    if (guild === selectedGuild) return;
    selectedGuild = guild;
    try {
        localStorage.setItem(SELECTED_GUILD_KEY, guild);
    } catch (e) {
        // Without storage the choice only lasts until a reload.
    }

    // Everything on screen is about the other server. It goes at once, so that
    // nothing of it can be saved under the new one's name.
    guildOptions = null;
    if ($('pluginsList')) {
        $('pluginsList').innerHTML = '<p class="text-xs text-gray-400" role="status">Loading plugins...</p>';
        if (!$('tab-plugins').classList.contains('hidden')) loadPlugins();
    }
    resetPluginPages();
    loadPluginPages();
}

function renderServerPicker(data) {
    $('serverPickerBox').hidden = !data.several || data.servers.length < 2;
    $('serverPicker').innerHTML = data.servers.map(s =>
        `<option value="${s.is_home ? '' : escapeHtml(s.id)}">${escapeHtml(s.name)}${s.is_home ? ' (main)' : ''}</option>`
    ).join('');
}

function renderServerList(data) {
    $('allowSeveral').checked = data.several;
    $('serversMore').hidden = !data.several;
    $('serverInvite').classList.toggle('hidden', !data.invite_url);
    $('serverInvite').href = data.invite_url || '#';

    // Moving the bot to another main server would hand it the settings of this one.
    $('set_home_guild_id').readOnly = data.several;
    $('homeGuildLocked').hidden = !data.several;

    $('serversList').innerHTML = data.servers.map(s => `
        <div class="flex items-center gap-3 bg-[#1e1f22] p-3 rounded-lg border border-[#3f4147]">
            ${s.icon_url
                ? `<img src="${escapeHtml(s.icon_url)}" alt="" class="w-9 h-9 rounded-full shrink-0">`
                : `<div aria-hidden="true" class="w-9 h-9 rounded-full shrink-0 bg-[#4e5058] flex items-center justify-center font-bold text-white text-sm">${escapeHtml([...s.name][0] || '?')}</div>`}
            <div class="flex-1 min-w-0">
                <p class="font-semibold text-white break-words">${escapeHtml(s.name)}</p>
                <p class="text-[11px] text-gray-400">${s.is_home ? 'Main server · ' : ''}${s.members ?? '?'} members · ${s.plugins_on} plugin${s.plugins_on === 1 ? '' : 's'} on</p>
            </div>
            ${s.is_home ? '' : `
            <button type="button" onclick="leaveServer('${escapeHtml(s.id)}', this)" data-run="server:${escapeHtml(s.id)}"
                class="shrink-0 bg-[#2b2d31] hover:bg-red-600/80 border border-[#3f4147] text-gray-300 hover:text-white px-3 py-1.5 rounded transition text-xs font-semibold">Leave</button>`}
        </div>`).join('') || '<p class="text-xs text-gray-400">The bot is not in a server yet.</p>';
}

async function toggleSeveral(control) {
    const enabled = control.checked;
    const others = botServers.filter(s => !s.is_home);
    if (!enabled && others.length) {
        control.checked = true;
        if (!await DopplerUI.confirm({
            title: 'Go back to one server?',
            text: `The bot leaves ${others.map(s => s.name).join(', ')}. The settings are kept, but to return it has to be invited again.`,
            action: 'Leave and go back',
            danger: true,
        })) return;
        control.checked = false;
    }

    DopplerUI.run(control, async () => {
        try {
            await api('POST', BOT_BASE + '/api/servers/several', { enabled });
        } finally {
            await loadServers();
        }
    }, { done: enabled ? 'The bot can now be in several servers.' : 'The bot now stays in its main server only.' });
}

async function leaveServer(guild, button) {
    const { name } = botServers.find(s => s.id === guild);
    if (!await DopplerUI.confirm({
        title: `Leave ${name}?`,
        text: 'The bot stops working there. The settings are kept, but to return it has to be invited again.',
        action: 'Leave server',
        danger: true,
    })) return;

    DopplerUI.run(button, async () => {
        await api('POST', BOT_BASE + '/api/servers/leave', { guild });
        // Discord confirms a moment later, so the bot may still list it.
        await new Promise(resolve => setTimeout(resolve, 1000));
        await loadServers();
    }, { busy: 'Leaving...', done: `The bot left ${name}.` });
}

// Back from Discord's invite page, the new server should be in the list.
document.addEventListener('visibilitychange', () => {
    if (!document.hidden && IS_OWNER && $('allowSeveral').checked) loadServers();
});
