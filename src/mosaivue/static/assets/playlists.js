import { api } from './api.js';
import { escapeHtml, pageHeader, toast } from './ui.js';
export async function renderPlaylists(root) {
    const [lists, layouts, status] = await Promise.all([
        api('/playlists'), api('/layouts'),
        api('/renderer/status'),
    ]);
    if (!root.isConnected)
        return;
    root.innerHTML = pageHeader('Playlists', 'Cycle through saved layouts on the HDMI wall') +
        '<div class="playlist-list"></div><form class="panel form-grid"><h2>New playlist</h2>' +
        '<label>Name<input class="input" name="name" required maxlength="100"></label>' +
        '<label>Seconds per layout<input class="input" type="number" name="seconds" value="30" min="5" max="86400" required></label>' +
        '<label><input type="checkbox" name="repeat" checked> Repeat</label>' +
        '<div class="sequence"></div><button type="button" class="button" id="append-layout">Add layout</button>' +
        '<button type="submit" class="button button-primary">Save playlist</button></form>';
    const container = root.querySelector('.playlist-list');
    const refresh = () => renderPlaylists(root);
    for (const list of lists) {
        const active = list.id === status.playlist?.id;
        const panel = document.createElement('section');
        panel.className = 'panel';
        panel.innerHTML = `<h2>${escapeHtml(list.name)}</h2><p>${list.dwell_seconds}s · ${list.layout_ids.map(id => escapeHtml(layouts.find(layout => layout.id === id)?.name || 'Missing layout')).join(' → ')}</p>`;
        const actions = active ? ['previous', status.playlist?.paused ? 'resume' : 'pause', 'next', 'stop'] : ['start', 'delete'];
        for (const action of actions) {
            const button = document.createElement('button');
            button.className = 'button';
            button.textContent = action.charAt(0).toUpperCase() + action.slice(1);
            button.onclick = async () => {
                button.disabled = true;
                try {
                    if (action === 'delete') {
                        if (!confirm('Delete this playlist?'))
                            return;
                        await api('/playlists/' + list.id, { method: 'DELETE' });
                    }
                    else
                        await api('/playlists/' + list.id + '/' + action, { method: 'POST' });
                    await refresh();
                }
                catch (error) {
                    toast(String(error), 'error');
                }
                finally {
                    button.disabled = false;
                }
            };
            panel.append(button);
        }
        container.append(panel);
    }
    const form = root.querySelector('form');
    const add = () => {
        const row = document.createElement('div');
        const select = document.createElement('select');
        select.name = 'layout';
        select.required = true;
        select.className = 'select';
        select.setAttribute('aria-label', 'Layout');
        layouts.forEach(layout => select.add(new Option(layout.name, layout.id)));
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.textContent = 'Remove';
        remove.onclick = () => row.remove();
        row.append(select, remove);
        form.querySelector('.sequence').append(row);
    };
    add();
    form.querySelector('#append-layout').onclick = add;
    form.onsubmit = async (event) => {
        event.preventDefault();
        const data = new FormData(form);
        try {
            await api('/playlists', { method: 'POST', body: JSON.stringify({
                    name: data.get('name'), layout_ids: data.getAll('layout'), repeat: data.has('repeat'), dwell_seconds: Number(data.get('seconds')),
                }) });
            await refresh();
        }
        catch (error) {
            toast(String(error), 'error');
        }
    };
}
//# sourceMappingURL=playlists.js.map