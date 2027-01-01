// Shared by the home page and the bot dashboard.

const $ = id => document.getElementById(id);

function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
}

// A value as an argument in an inline handler: onclick="remove(${jsArg(name)})".
// Quoting it by hand breaks the button when the value has an apostrophe.
function jsArg(value) {
    return escapeHtml(JSON.stringify(String(value ?? '')));
}

// One request to the dashboard's API. Throws an Error with something worth
// showing, whether the server refused, answered nonsense or was not there.
async function api(method, url, body) {
    const form = body instanceof FormData;
    let res;
    try {
        res = await fetch(url, {
            method,
            headers: body === undefined || form ? {} : { 'Content-Type': 'application/json' },
            body: body === undefined || form ? body : JSON.stringify(body),
        });
    } catch (e) {
        throw new Error('Could not reach the dashboard server.');
    }
    if (res.status === 401) {
        window.location.href = '/auth/login';
        throw new Error('Your session has ended.');
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        throw new Error(typeof data.detail === 'string' ? data.detail : `The server answered with HTTP ${res.status}.`);
    }
    return data;
}

// Secrets are shown by a button rather than by hovering, which a phone cannot do.
document.addEventListener('click', event => {
    const button = event.target.closest('button[data-reveal]');
    if (!button) return;
    const input = $(button.dataset.reveal);
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    button.textContent = show ? 'Hide' : 'Show';
});
