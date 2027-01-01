// The Profile part of a bot's settings: its name, description, picture and
// banner. Discord holds these, so nothing here is kept in the bot's own data.

const PROFILE_MAX_BYTES = 10 * 1024 * 1024;
const PROFILE_FIELDS = ['username', 'description', 'avatar', 'banner'];

let profile = null;       // what Discord has
let profileImages = {};   // avatar/banner -> a data URI, or null to remove it

async function loadProfile() {
    // Opening the section again must not throw away what was typed.
    if (profile) return;
    const status = $('profileStatus');
    status.innerHTML = '<span class="dui-busy"></span>Loading the profile from Discord...';
    try {
        const loaded = await api('GET', BOT_BASE + '/api/profile');
        if (profile) return;
        profile = loaded;
    } catch (e) {
        status.innerHTML = `<p class="text-red-400 mb-3">${escapeHtml(e.message)}</p>
            <button type="button" onclick="loadProfile()"
                class="bg-indigo-600 hover:bg-indigo-500 text-white font-bold px-4 py-2 rounded transition text-sm">Try again</button>`;
        return;
    }
    status.replaceChildren();
    $('profileFields').classList.remove('hidden');
    resetProfile();
}

function resetProfile() {
    profileImages = {};
    $('profile_username').value = profile.username;
    $('profile_description').value = profile.description;
    PROFILE_FIELDS.forEach(field => showProfileError(field, ''));
    renderProfile();
}

function showProfileError(field, message) {
    $(`profile_${field}_error`).textContent = message;
    if (message) $(`profile_${field}`).setAttribute('aria-invalid', 'true');
    else $(`profile_${field}`).removeAttribute('aria-invalid');
}

// Only what differs is sent: Discord counts every name it is given as a change.
function profileChanges() {
    const changes = { ...profileImages };
    const username = $('profile_username').value.trim();
    const description = $('profile_description').value.trim();
    if (username !== profile.username) changes.username = username;
    if (description !== profile.description.trim()) changes.description = description;
    return changes;
}

const profileImage = kind => kind in profileImages ? profileImages[kind] : profile[`${kind}_url`];

function renderProfile() {
    const name = $('profile_username').value.trim();
    $('previewName').textContent = name;
    $('previewAbout').textContent = $('profile_description').value.trim();
    $('profileCount').textContent = `${$('profile_description').value.length} / 400`;

    for (const [kind, box] of [['avatar', $('previewAvatar')], ['banner', $('previewBanner')]]) {
        const image = profileImage(kind);
        box.style.backgroundImage = image ? `url("${image}")` : '';
        document.querySelector(`[data-remove="${kind}"]`).classList.toggle('hidden', !image);
    }
    $('previewAvatar').textContent = profileImage('avatar') ? '' : (name[0] || '?').toUpperCase();
    $('profileUndo').classList.toggle('hidden', !Object.keys(profileChanges()).length);
}

async function chooseProfileImage(kind, file) {
    showProfileError(kind, '');
    try {
        if (!['image/png', 'image/jpeg', 'image/gif'].includes(file.type)) throw new Error('Use a PNG, JPEG or GIF image.');
        if (file.size > PROFILE_MAX_BYTES) throw new Error('This image is larger than 10 MB. Choose a smaller one.');

        const data = await new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result);
            reader.onerror = () => reject(new Error('This file could not be read.'));
            reader.readAsDataURL(file);
        });
        const image = new Image();
        image.src = data;
        await image.decode().catch(() => { throw new Error('This file is not a working image.'); });

        profileImages[kind] = data;
        renderProfile();
    } catch (e) {
        showProfileError(kind, e.message);
    }
}

// The name and picture are also in the sidebar, the top bar and the page title.
function showBotIdentity() {
    document.querySelectorAll('[data-bot-name]').forEach(el => { el.textContent = profile.username; });
    document.title = `${profile.username} — Dashboard`;
    const box = document.createElement(profile.avatar_url ? 'img' : 'div');
    box.className = 'w-9 h-9 rounded-full shrink-0';
    if (profile.avatar_url) {
        box.src = profile.avatar_url;
        box.alt = '';
    } else {
        box.className += ' bg-indigo-600 flex items-center justify-center font-bold text-white text-sm';
        box.setAttribute('aria-hidden', 'true');
        box.textContent = (profile.username[0] || '?').toUpperCase();
    }
    $('navBotAvatar').replaceChildren(box);
}

function saveProfile(event) {
    event.preventDefault();
    if (!profile) return;
    const changes = profileChanges();
    if (!Object.keys(changes).length) {
        DopplerUI.toast('Nothing has changed.');
        return;
    }

    DopplerUI.run($('profileSave'), async () => {
        // Typing while this runs would be overwritten by the answer.
        $('profileFields').inert = true;
        try {
            PROFILE_FIELDS.forEach(field => showProfileError(field, ''));
            const { saved, errors } = await api('POST', BOT_BASE + '/api/profile', changes);
            Object.assign(profile, saved);

            const refused = Object.keys(errors);
            for (const field of Object.keys(changes)) {
                if (refused.includes(field)) showProfileError(field, errors[field]);
                else if (field === 'avatar' || field === 'banner') delete profileImages[field];
                else $(`profile_${field}`).value = profile[field];
            }
            showBotIdentity();
            renderProfile();

            if (!refused.length) {
                DopplerUI.toast('Profile saved.', 'success');
                return;
            }
            const rest = refused.length < Object.keys(changes).length ? '\nYour other changes were saved.' : '';
            throw new Error([...new Set(Object.values(errors))].join('\n') + rest);
        } finally {
            $('profileFields').inert = false;
        }
    }, { busy: 'Saving...' });
}

$('form-settings-Profile').addEventListener('submit', saveProfile);
$('profileUndo').addEventListener('click', resetProfile);
for (const field of ['username', 'description']) {
    $(`profile_${field}`).addEventListener('input', () => {
        showProfileError(field, '');
        renderProfile();
    });
}
document.querySelectorAll('[data-choose]').forEach(button =>
    button.addEventListener('click', () => $(`profile_${button.dataset.choose}`).click()));
document.querySelectorAll('[data-remove]').forEach(button =>
    button.addEventListener('click', () => {
        const kind = button.dataset.remove;
        // Without one on Discord there is nothing to remove, only a choice to drop.
        if (profile[`${kind}_url`]) profileImages[kind] = null;
        else delete profileImages[kind];
        showProfileError(kind, '');
        renderProfile();
        document.querySelector(`[data-choose="${kind}"]`).focus();
    }));
document.querySelectorAll('[data-image]').forEach(input =>
    input.addEventListener('change', async () => {
        const [file] = input.files;
        if (file) await chooseProfileImage(input.dataset.image, file);
        // So that choosing the same file again counts as a change.
        input.value = '';
    }));
