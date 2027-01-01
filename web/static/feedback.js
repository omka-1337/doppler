// What a click does before and after its request: the control shows that it is
// working, a second click is ignored, and the outcome appears as a message.
//
// Used by the dashboard's own pages, and put into plugin pages that ask for the
// shared styles, where it is doppler.ui.

const DopplerUI = (() => {
    // key -> { act, busy } for everything still running.
    const running = new Map();

    function keyOf(control) {
        return control && control.dataset.run ? control.dataset.run : control;
    }

    function lock(control, entry, origin) {
        control.dataset.duiLocked = '';
        // A disabled button drops keyboard focus, so buttons are only marked.
        if ('checked' in control || control.tagName === 'SELECT') control.disabled = true;
        else control.setAttribute('aria-disabled', 'true');

        if (!origin) return;
        control.classList.add('dui-busy');
        control.setAttribute('aria-busy', 'true');
        if (entry.busy && control.tagName === 'BUTTON') {
            control.duiLabel = control.innerHTML;
            control.textContent = entry.busy;
        }
    }

    function unlock(control) {
        if (!('duiLocked' in control.dataset)) return;
        delete control.dataset.duiLocked;
        if ('checked' in control || control.tagName === 'SELECT') control.disabled = false;
        control.removeAttribute('aria-disabled');
        control.removeAttribute('aria-busy');
        control.classList.remove('dui-busy');
        if (control.duiLabel !== undefined) {
            control.innerHTML = control.duiLabel;
            delete control.duiLabel;
        }
    }

    const sharing = key => typeof key === 'string'
        ? [...document.querySelectorAll('[data-run]')].filter(el => el.dataset.run === key)
        : [];

    // A list redrawn while a request is running gets its busy controls back.
    function restore() {
        for (const [key, entry] of running) {
            sharing(key).forEach(control => {
                if (!('duiLocked' in control.dataset)) lock(control, entry, control.dataset.act === entry.act);
            });
        }
    }

    // Controls with the same data-run lock together, so a plugin cannot be
    // removed while it is reloading; data-act tells them apart.
    async function run(control, task, { busy = '', done = '' } = {}) {
        const key = keyOf(control);
        if (key && running.has(key)) return undefined;

        const entry = { act: control ? control.dataset.act : undefined, busy };
        const hadFocus = control && document.activeElement === control;
        if (key) {
            running.set(key, entry);
            lock(control, entry, true);
            restore();
        }

        try {
            const result = await task();
            const message = typeof done === 'function' ? done(result) : done;
            if (message) toast(message, 'success');
            return result;
        } catch (error) {
            toast(error && error.message ? error.message : String(error), 'error');
            return undefined;
        } finally {
            if (key) {
                running.delete(key);
                unlock(control);
                sharing(key).forEach(unlock);
                if (hadFocus && document.activeElement === document.body) {
                    const again = control.isConnected ? control
                        : sharing(key).find(el => el.dataset.act === entry.act);
                    if (again) again.focus({ preventScroll: true });
                }
            }
        }
    }

    let host;

    // Errors stay until they are dismissed; the rest leave by themselves.
    function toast(message, kind = 'info') {
        if (!host || !host.isConnected) {
            host = document.createElement('div');
            host.className = 'dui-toasts';
            host.setAttribute('role', 'status');
            host.setAttribute('aria-live', 'polite');
            document.body.appendChild(host);
        }
        // The same message twice says no more than once.
        for (const shown of [...host.children]) {
            if (shown.firstChild.textContent === String(message)) shown.remove();
        }

        const box = document.createElement('div');
        box.className = `dui-toast ${kind}`;
        const text = document.createElement('p');
        text.textContent = message;
        const close = document.createElement('button');
        close.type = 'button';
        close.textContent = '×';
        close.setAttribute('aria-label', 'Dismiss');
        close.addEventListener('click', () => box.remove());
        box.append(text, close);
        host.append(box);
        while (host.children.length > 4) host.firstChild.remove();
        if (kind !== 'error') setTimeout(() => box.remove(), 5000);
    }

    // Resolves with true or false. Escape and the cancel button mean false.
    function confirm({ title, text = '', action = 'Continue', cancel = 'Cancel', danger = false }) {
        return new Promise(resolve => {
            const dialog = document.createElement('dialog');
            dialog.className = 'dui-dialog';
            const heading = document.createElement('h2');
            heading.id = 'dui-dialog-title';
            heading.textContent = title;
            dialog.setAttribute('aria-labelledby', heading.id);
            const body = document.createElement('p');
            body.textContent = text;

            const button = (label, className, value) => {
                const el = document.createElement('button');
                el.type = 'button';
                el.className = className;
                el.textContent = label;
                el.addEventListener('click', () => dialog.close(value));
                return el;
            };
            const no = button(cancel, '', '');
            const yes = button(action, danger ? 'danger' : 'primary', 'yes');
            const actions = document.createElement('div');
            actions.className = 'dui-actions';
            actions.append(no, yes);

            dialog.append(heading, body, actions);
            dialog.addEventListener('close', () => {
                dialog.remove();
                resolve(dialog.returnValue === 'yes');
            });
            document.body.append(dialog);
            dialog.showModal();
            // What cannot be undone should not be one stray Enter away.
            (danger ? no : yes).focus();
        });
    }

    return { run, restore, toast, confirm };
})();
