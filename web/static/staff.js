// The staff page: who asked for access, who has it, and what they may do.

const ROLE_NAMES = { moderator: 'Moderator', manager: 'Manager' };
const STAFF_REFRESH_MS = 10000;

let staff = { members: [], bots: [], plugins: [] };
let drawn = '';
let editing = null;   // the member the dialog is about

const named = (list, ids) => ids.map(id => (list.find(item => item.id === id) || { name: id }).name);

function staffError(message) {
    $('staffError').textContent = message || '';
    $('staffError').classList.toggle('hidden', !message);
}

// ---------------------------------------------------------------------
// THE LISTS

function whatTheyMay(member) {
    if (member.status === 'pending') {
        return `Asked on ${new Date(member.asked_at * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })}`;
    }
    if (member.status === 'declined') return 'Has no access and cannot ask again';
    const parts = [ROLE_NAMES[member.role]];
    if (member.role === 'moderator') parts.push(named(staff.plugins, member.plugins).join(', ') || 'no plugin pages');
    if (staff.bots.length > 1) parts.push(named(staff.bots, member.bots).join(', '));
    return parts.join(' · ');
}

function memberButton(member, act, label, style) {
    return `<button type="button" data-act="${act}" data-id="${member.id}" data-run="staff:${member.id}"
        aria-label="${label} ${escapeHtml(member.name)}"
        class="${style} px-3 py-1.5 rounded transition text-xs font-semibold">${label}</button>`;
}

const PRIMARY = 'bg-indigo-600 hover:bg-indigo-500 text-white';
const PLAIN = 'bg-[#1e1f22] hover:bg-[#35373c] border border-[#3f4147] text-gray-300';

function renderMember(member) {
    const avatar = member.avatar_url
        ? `<img src="${escapeHtml(member.avatar_url)}" alt="" class="w-10 h-10 rounded-full shrink-0">`
        : `<div aria-hidden="true" class="w-10 h-10 rounded-full bg-[#4e5058] shrink-0 flex items-center justify-center font-bold text-white">${escapeHtml(([...member.name][0] || '?').toUpperCase())}</div>`;
    const buttons = {
        pending: [['edit', 'Approve', PRIMARY], ['decline', 'Decline', PLAIN]],
        active: [['edit', 'Change', PLAIN], ['remove', 'Remove', PLAIN]],
        declined: [['remove', 'Let them ask again', PLAIN]],
    }[member.status].map(button => memberButton(member, ...button)).join('');

    return `
    <li class="flex flex-wrap items-center gap-3 p-4">
        ${avatar}
        <div class="flex-1 min-w-[12rem]">
            <p class="font-semibold text-white break-words">${escapeHtml(member.name)}
                <span class="font-normal text-xs text-gray-400">@${escapeHtml(member.username)}</span></p>
            <p class="text-xs text-gray-400 mt-0.5 break-words">${escapeHtml(whatTheyMay(member))}</p>
            <p class="text-[11px] text-gray-400 mt-0.5 font-mono">${member.id}</p>
        </div>
        <div class="flex gap-2 ml-auto">${buttons}</div>
    </li>`;
}

const LISTS = [
    ['pending', 'Waiting for approval', 'Nobody is waiting.'],
    ['active', 'Staff', 'Nobody has been let in yet.'],
    ['declined', 'Declined', ''],
];

function render() {
    $('signupOpen').checked = staff.open;
    $('signupOpen').disabled = false;

    // Redrawing only on a change keeps the keyboard focus where it was.
    const html = LISTS.map(([status, title, empty]) => {
        const members = staff.members.filter(m => m.status === status);
        if (!members.length && !empty) return '';
        return `<section>
            <h2 class="text-xs font-bold text-gray-400 uppercase tracking-wider mb-2">${title}${members.length ? ` (${members.length})` : ''}</h2>
            ${members.length
                ? `<ul class="bg-[#2b2d31] rounded-lg border border-[#3f4147] divide-y divide-[#3f4147]">${members.map(renderMember).join('')}</ul>`
                : `<p class="text-sm text-gray-400">${empty}</p>`}
        </section>`;
    }).join('');
    if (html === drawn) return;
    drawn = html;
    $('staffLists').innerHTML = html;
    DopplerUI.restore();
}

async function loadStaff() {
    try {
        staff = await api('GET', '/api/staff');
        staffError('');
    } catch (e) {
        staffError(e.message);
        return;
    }
    render();
}

$('signupOpen').addEventListener('change', event => {
    const open = event.target.checked;
    DopplerUI.run(event.target, async () => {
        try {
            await api('POST', '/api/staff/open', { open });
        } finally {
            await loadStaff();
        }
    }, { done: open ? 'People can ask for access.' : 'Nobody new can ask for access.' });
});

$('staffLists').addEventListener('click', async event => {
    const button = event.target.closest('button[data-act]');
    if (!button) return;
    const member = staff.members.find(m => m.id === button.dataset.id);
    const { act } = button.dataset;

    if (act === 'edit') {
        openDialog(member);
        return;
    }
    if (act === 'remove' && member.status === 'active' && !await DopplerUI.confirm({
        title: `Remove ${member.name}?`,
        text: 'They lose access right away. They can ask again, and you decide again.',
        action: 'Remove',
        danger: true,
    })) return;

    DopplerUI.run(button, async () => {
        if (act === 'decline') await api('POST', `/api/staff/${member.id}/decline`);
        else await api('DELETE', `/api/staff/${member.id}`);
        await loadStaff();
    }, {
        busy: 'Working...',
        done: act === 'decline' ? `${member.name} was declined.`
            : member.status === 'active' ? `${member.name} no longer has access.`
            : `${member.name} can ask again.`,
    });
});

// ---------------------------------------------------------------------
// ROLE AND ACCESS

// What someone already has stays listed when it is gone, so that saving
// something else does not silently take it away.
function options(name, list, chosen) {
    const all = [...list, ...chosen.filter(id => !list.some(item => item.id === id)).map(id => ({ id, name: id }))];
    return all.map(item => `
        <label class="flex items-center gap-3 px-3 py-2 min-h-[2.75rem] sm:min-h-0 rounded cursor-pointer hover:bg-[#35373c]">
            <input type="checkbox" name="${name}" value="${escapeHtml(item.id)}" ${chosen.includes(item.id) ? 'checked' : ''}
                class="w-4 h-4 !min-h-0 shrink-0 accent-indigo-500">
            <span class="text-sm break-words min-w-0">${item.icon ? `${escapeHtml(item.icon)} ` : ''}${escapeHtml(item.name)}</span>
        </label>`).join('');
}

function showPluginChoice() {
    $('pluginChoice').hidden = $('accessForm').elements.role.value !== 'moderator';
}

function openDialog(member) {
    editing = member;
    const isNew = member.status !== 'active';
    $('accessTitle').textContent = isNew ? `Let ${member.name} in` : `Change what ${member.name} may do`;
    $('accessSave').textContent = isNew ? 'Approve' : 'Save';
    $('accessForm').elements.role.value = member.role || 'moderator';
    $('pluginOptions').innerHTML = options('plugins', staff.plugins, member.plugins)
        || '<p class="p-3 text-xs text-gray-400">No installed plugin has a page yet.</p>';
    // With one bot there is nothing to choose.
    const bots = isNew && staff.bots.length === 1 ? [staff.bots[0].id] : member.bots;
    $('botOptions').innerHTML = options('bots', staff.bots, bots);
    $('botChoice').hidden = staff.bots.length === 1 && bots.length === 1 && bots[0] === staff.bots[0].id;
    $('accessError').classList.add('hidden');
    showPluginChoice();
    $('accessDialog').showModal();
}

$('accessForm').addEventListener('change', showPluginChoice);
$('accessCancel').addEventListener('click', () => $('accessDialog').close());
$('accessForm').addEventListener('submit', event => {
    event.preventDefault();
    const member = editing;
    const form = new FormData(event.target);

    DopplerUI.run($('accessSave'), async () => {
        try {
            await api('POST', `/api/staff/${member.id}`, {
                role: form.get('role'), bots: form.getAll('bots'), plugins: form.getAll('plugins'),
            });
        } catch (e) {
            // A message in the corner would be behind the dialog.
            $('accessError').textContent = e.message;
            $('accessError').classList.remove('hidden');
            return;
        }
        $('accessDialog').close();
        DopplerUI.toast(member.status === 'active' ? 'Saved.' : `${member.name} can use the dashboard now.`, 'success');
        await loadStaff();
    }, { busy: 'Saving...' });
});

// ---------------------------------------------------------------------

loadStaff();
setInterval(() => { if (!document.hidden && !$('accessDialog').open) loadStaff(); }, STAFF_REFRESH_MS);
