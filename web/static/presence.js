// Settings, Main: whether the bot sees members' online status and activity.
// It is settled when the bot connects, so the bot restarts to change it.

let presenceTimer;

function renderPresence(data) {
    const refused = data.enabled && !data.active;
    $('presenceSwitch').checked = data.enabled;
    $('presenceSwitch').disabled = false;
    $('presencePortal').href = data.portal_url;
    $('presenceRetry').hidden = !refused;
    $('presenceStatus').className = `text-xs ${refused ? 'text-amber-300' : 'text-gray-400'}`;
    $('presenceStatus').textContent = refused
        ? 'Not working yet: Discord did not allow it when the bot started. Turn on Presence Intent in the Developer Portal, then try again.'
        : '';
}

async function loadPresence() {
    clearTimeout(presenceTimer);
    try {
        renderPresence(await api('GET', BOT_BASE + '/api/presence'));
    } catch (e) {
        $('presenceSwitch').disabled = true;
        $('presenceStatus').className = 'text-xs text-gray-400';
        $('presenceStatus').textContent = 'Waiting for the bot to answer...';
        presenceTimer = setTimeout(loadPresence, 5000);
    }
}

// Until the restarted bot is back on Discord.
async function presenceApplied(enabled) {
    for (let attempt = 0; attempt < 45; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 2000));
        const data = await api('GET', BOT_BASE + '/api/presence').catch(() => null);
        if (data && data.ready && data.active === enabled) return;
    }
    throw new Error('The bot has not come back yet. Its log on the Stats page says why.');
}

async function togglePresence(control) {
    const enabled = control.checked;
    // Shown as it is until it has changed.
    control.checked = !enabled;
    if (!await DopplerUI.confirm({
        title: enabled ? 'Show online status to this bot?' : 'Hide online status from this bot?',
        text: 'The bot restarts, which takes a few seconds.',
        action: enabled ? 'Turn on and restart' : 'Turn off and restart',
    })) return;
    control.checked = enabled;
    switchPresence(control, enabled);
}

async function switchPresence(control, enabled) {
    clearTimeout(presenceTimer);
    await DopplerUI.run(control, async () => {
        const answer = await api('POST', BOT_BASE + '/api/presence', { enabled });
        if (answer.restart_needed) {
            $('presenceStatus').textContent = 'The bot is restarting...';
            await presenceApplied(enabled);
        }
    }, { busy: 'Checking...', done: enabled ? 'The bot now sees online status and activity.' : 'The bot no longer sees online status.' });
    loadPresence();
}
