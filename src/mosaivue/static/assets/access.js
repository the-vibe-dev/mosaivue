import { api } from './api.js';
import { escapeHtml, openDialog, pageHeader, toast } from './ui.js';
export async function renderAccess(root, token) {
    const data = await api('/access');
    if (!root.isConnected)
        return;
    root.innerHTML = pageHeader('Access', 'Local accounts and automation') +
        (token ? '<section class="panel"><label>Copy this key now. It will only appear once.<input class="input" readonly id="issued-key"></label></section>' : '') +
        '<div class="backup-grid"><section class="panel"><h2>Accounts</h2><div id="accounts"></div>' +
        '<form class="form-grid"><label>Username<input class="input" name="username" required minlength="3" autocomplete="off"></label>' +
        '<label>Password<input class="input" type="password" name="password" minlength="12" required autocomplete="new-password"></label>' +
        '<label>Role<select class="select" name="role"><option value="viewer">Viewer · live view</option><option value="operator">Operator · live view and remote</option><option value="admin">Admin · full access</option></select></label>' +
        '<button class="button button-primary">Create account</button></form></section>' +
        '<section class="panel"><h2>Integration keys</h2><p>Use a bearer key with the local integrations API. Control also allows focus and restore.</p><div id="keys"></div>' +
        '<form class="form-grid"><label>Name<input class="input" name="name" maxlength="100" required></label>' +
        '<label>Scope<select class="select" name="scope"><option value="status">Status only</option><option value="control">Control</option></select></label>' +
        '<label>Valid for (days)<input class="input" type="number" name="days" value="30" min="1" max="365" required></label>' +
        '<button class="button button-primary">Issue key</button></form></section></div>';
    if (token) {
        const input = root.querySelector('#issued-key');
        input.value = token;
        input.select();
    }
    const change = async (path, method, body) => {
        try {
            const result = await api('/access/' + path, { method, body });
            await renderAccess(root, result?.token);
        }
        catch (error) {
            toast(String(error), 'error');
        }
    };
    function row(container, name, detail, label, path, disabled = false) {
        const element = document.createElement('p');
        element.innerHTML = `<strong>${escapeHtml(name)}</strong> · ${escapeHtml(detail)} `;
        const button = document.createElement('button');
        button.className = 'button button-secondary';
        button.disabled = disabled;
        button.textContent = label;
        button.onclick = () => {
            if (confirm(label + ' ' + name + '?'))
                void change(path, label === 'Revoke' ? 'DELETE' : 'POST');
        };
        element.append(button);
        root.querySelector(container).append(element);
        return element;
    }
    for (const user of data.users) {
        const action = user.enabled ? 'Disable' : 'Enable';
        const entry = row('#accounts', user.username, user.role, action, 'users/' + user.id + '/' + action.toLowerCase(), user.self);
        if (!user.self) {
            const edit = document.createElement('button');
            edit.className = 'button';
            edit.textContent = 'Edit';
            edit.onclick = () => {
                const dialog = openDialog({ title: 'Edit ' + user.username,
                    body: '<label>Role<select name="role" class="select"><option>viewer</option><option>operator</option><option>admin</option></select></label><label>Reset password (optional)<input name="password" class="input" type="password" autocomplete="new-password" minlength="12"></label><p>Saving signs this user out on all devices.</p>',
                    onSubmit: async (modal) => {
                        const fields = new FormData(modal.querySelector('form'));
                        await api('/access/users/' + user.id, { method: 'PATCH', body: JSON.stringify({ role: fields.get('role'), password: fields.get('password') || null }) });
                        await renderAccess(root);
                    } });
                dialog.querySelector('select').value = user.role;
            };
            entry.append(edit);
        }
    }
    for (const key of data.keys)
        row('#keys', key.name, key.scope + ' · ' + new Date(key.expires_at).toLocaleDateString(), 'Revoke', 'keys/' + key.id);
    root.querySelectorAll('form').forEach(form => {
        form.onsubmit = event => {
            event.preventDefault();
            const fields = new FormData(form);
            void change(fields.has('username') ? 'users' : 'keys', 'POST', JSON.stringify(Object.fromEntries(fields)));
        };
    });
}
//# sourceMappingURL=access.js.map