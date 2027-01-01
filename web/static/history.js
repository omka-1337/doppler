// The activity page: who changed what, and when.

const HISTORY_REFRESH_MS = 15000;

let entries = [];
let drawn = '';
let gettingOlder = false;
let request = 0;   // answers to anything but the latest one are ignored

function historyError(message) {
    $('historyError').textContent = message || '';
    $('historyError').classList.toggle('hidden', !message);
}

// ---------------------------------------------------------------------
// THE LIST

function renderEntry(entry) {
    const time = new Date(entry.at * 1000).toLocaleTimeString([], { timeStyle: 'short' });
    const who = entry.user_id
        ? `${escapeHtml(entry.user)}${entry.role && entry.role !== 'owner' ? ` <span class="font-normal text-xs text-gray-400">${escapeHtml(entry.role)}</span>` : ''}`
        : '<span class="text-gray-400">Not signed in</span>';
    const details = entry.details.length
        ? `<ul class="mt-1 text-xs text-gray-400 space-y-0.5">${entry.details.map(line => `<li class="break-words">${escapeHtml(line)}</li>`).join('')}</ul>`
        : '';
    return `
    <li class="flex gap-3 sm:gap-4 p-4">
        <time datetime="${new Date(entry.at * 1000).toISOString()}" class="shrink-0 w-16 text-xs text-gray-400 pt-0.5">${time}</time>
        <div class="min-w-0 flex-1">
            <p class="text-sm font-semibold text-white break-words">${who}</p>
            <p class="text-sm text-gray-200 break-words">${escapeHtml(entry.text)}</p>
            ${details}
            ${entry.bot_name ? `<p class="mt-1 text-xs text-gray-400 break-words">Bot: ${escapeHtml(entry.bot_name)}</p>` : ''}
        </div>
    </li>`;
}

function render() {
    const days = new Map();
    for (const entry of entries) {
        const day = new Date(entry.at * 1000).toLocaleDateString([], { dateStyle: 'full' });
        days.set(day, [...(days.get(day) || []), entry]);
    }
    const filtered = [...new FormData($('filters')).values()].some(Boolean);
    const html = [...days].map(([day, list]) => `
        <section>
            <h2 class="text-xs font-bold text-gray-400 uppercase tracking-wider mb-2">${day}</h2>
            <ul class="bg-[#2b2d31] rounded-lg border border-[#3f4147] divide-y divide-[#3f4147]">${list.map(renderEntry).join('')}</ul>
        </section>`).join('')
        || `<p class="text-sm text-gray-400">${filtered ? 'Nothing matches.' : 'Nothing has been changed yet.'}</p>`;
    if (html === drawn) return;
    drawn = html;
    $('historyList').innerHTML = html;
}

// What is selected stays listed, also when nothing by them is left.
function fillFilter(select, items) {
    const chosen = select.value;
    const all = items.some(i => i.id === chosen) || !chosen
        ? items : [...items, { id: chosen, name: select.selectedOptions[0].textContent }];
    const html = select.options[0].outerHTML
        + all.map(i => `<option value="${escapeHtml(i.id)}">${escapeHtml(i.name)}</option>`).join('');
    if (select.innerHTML === html) return;
    select.innerHTML = html;
    select.value = chosen;
}

async function loadHistory(after = '') {
    const mine = ++request;
    gettingOlder = Boolean(after);
    const query = new URLSearchParams(new FormData($('filters')));
    if (after) query.set('after', after);

    let answer;
    try {
        answer = await api('GET', `/api/history?${query}`);
    } catch (e) {
        if (mine === request) {
            gettingOlder = false;
            historyError(e.message);
        }
        return;
    }
    if (mine !== request) return;
    gettingOlder = false;
    historyError('');
    entries = after ? [...entries, ...answer.entries] : answer.entries;
    $('showOlder').hidden = !answer.more;
    fillFilter($('filterUser'), answer.people);
    fillFilter($('filterBot'), answer.bots);
    render();
}

// ---------------------------------------------------------------------

let typing;
$('filters').addEventListener('input', event => {
    clearTimeout(typing);
    typing = setTimeout(loadHistory, event.target.id === 'filterSearch' ? 250 : 0);
});
$('filters').addEventListener('submit', event => event.preventDefault());

$('showOlder').addEventListener('click', event =>
    DopplerUI.run(event.target, () => loadHistory(entries.at(-1).id), { busy: 'Loading...' }));

// The link in a bot's sidebar comes with that bot selected.
const wanted = new URLSearchParams(location.search).get('bot');
if (wanted) {
    $('filterBot').add(new Option(wanted, wanted));
    $('filterBot').value = wanted;
}

loadHistory();
// Not while someone is reading further down, which would throw them back.
setInterval(() => { if (!document.hidden && !gettingOlder && entries.length <= 50) loadHistory(); }, HISTORY_REFRESH_MS);
