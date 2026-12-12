import { api } from './api.js';
import { escapeHtml, openDialog, toast } from './ui.js';
export function onvifDialog(refresh) {
    let inspectedCredentials = '';
    const dialog = openDialog({
        title: 'Import an ONVIF camera', wide: true, submitLabel: 'Inspect profiles',
        body: `<div class="form-grid two">
      <div class="span-two"><button class="button button-secondary" type="button" id="listen-onvif">Listen for cameras</button><div id="announcements" role="status"></div></div>
      <label><span>Media service</span><select class="select" name="media"><option value="auto">Automatic</option><option value="media1">Media1</option><option value="media2">Media2</option></select></label>
      <label class="span-two"><span>Device service URL</span><input class="input mono" type="url" name="device_url" required placeholder="http://192.168.1.20/onvif/device_service" /></label>
      <label><span>Camera name</span><input class="input" name="name" maxlength="255" required placeholder="Front door" /></label>
      <label><span>ONVIF username</span><input class="input" name="username" autocomplete="off" /></label>
      <label class="span-two"><span>ONVIF password</span><input class="input" name="password" type="password" autocomplete="new-password" /></label>
    </div><p class="form-help">Enter the camera's ONVIF device address. Media1 and Media2 profile inspection can import RTSP streams; enable ONVIF on the camera first. Some cameras use a separate ONVIF account.</p><div id="onvif-profiles" aria-live="polite"></div>`,
        onSubmit: async (modal) => {
            const value = (name) => modal.querySelector(`[name="${name}"]`).value;
            const credentials = { media: value('media'), device_url: value('device_url').trim(), username: value('username').trim(), password: value('password') };
            const fingerprint = JSON.stringify(credentials);
            const results = modal.querySelector('#onvif-profiles');
            const submit = modal.querySelector('button[type="submit"]');
            try {
                if (fingerprint !== inspectedCredentials) {
                    results.innerHTML = '<p class="form-help">Inspecting camera profiles…</p>';
                    const response = await api('/onvif/profiles', { method: 'POST', body: JSON.stringify(credentials) });
                    if (!modal.isConnected)
                        return false;
                    results.innerHTML = `${response.warnings.map((warning) => `<p class="form-help">${escapeHtml(warning)}</p>`).join('')}<fieldset><legend>Profiles to import</legend><div class="camera-check-list">${response.profiles.map((profile) => `<label><input type="checkbox" name="onvif_profile" value="${escapeHtml(profile.token)}" checked /><span><strong>${escapeHtml(profile.name)}</strong><small>${escapeHtml(profile.codec ?? 'Unknown codec')} · ${profile.width && profile.height ? `${profile.width} × ${profile.height}` : 'Resolution not reported'}${profile.fps ? ` · ${profile.fps} fps` : ''}</small></span></label>`).join('')}</div></fieldset>`;
                    if (!response.profiles.length) {
                        results.innerHTML += '<p>No supported RTSP profiles were returned. Try a different media service or enter the stream manually.</p>';
                        return false;
                    }
                    results.insertAdjacentHTML('beforeend', '<details><summary>PTZ and presets · experimental</summary><p>Commands affect the physical camera. Use the first checked profile. Hardware verification is pending.</p><div id="ptz"></div><div id="presets"></div></details>');
                    const send = async (command, preset) => {
                        const profile_token = modal.querySelector('[name="onvif_profile"]:checked')?.value;
                        if (!profile_token) {
                            toast('Choose a profile', 'warning');
                            return;
                        }
                        try {
                            const reply = await api('/onvif/ptz', { method: 'POST', body: JSON.stringify({ ...credentials, profile_token, command, preset }) });
                            if (command === 'presets') {
                                const list = results.querySelector('#presets');
                                list.replaceChildren();
                                for (const entry of reply.presets)
                                    addControl(list, entry.name, 'goto', entry.token);
                                if (!reply.presets.length)
                                    list.textContent = 'No presets available';
                            }
                        }
                        catch (error) {
                            toast(String(error), 'error');
                        }
                    };
                    function addControl(host, name, command, preset) {
                        const button = document.createElement('button');
                        button.type = 'button';
                        button.textContent = name;
                        button.className = 'button button-secondary';
                        button.onclick = () => void send(command, preset);
                        host.append(button);
                    }
                    for (const command of ['left', 'up', 'right', 'down', 'in', 'out', 'stop', 'presets'])
                        addControl(results.querySelector('#ptz'), command, command);
                    inspectedCredentials = fingerprint;
                    submit.textContent = 'Import selected profiles';
                    return false;
                }
                const tokens = [...modal.querySelectorAll('[name="onvif_profile"]:checked')].map((input) => input.value);
                if (!tokens.length) {
                    toast('Select at least one profile', 'warning');
                    return false;
                }
                await api('/onvif/import', { method: 'POST', body: JSON.stringify({ ...credentials, name: value('name').trim(), profile_tokens: tokens }) });
                toast('ONVIF camera imported', 'success');
                await refresh();
                return true;
            }
            catch (error) {
                toast(error instanceof Error ? error.message : 'ONVIF request failed', 'error');
                if (fingerprint !== inspectedCredentials)
                    results.textContent = 'Inspection did not complete. Check the device address, credentials, and ONVIF setting.';
                return false;
            }
        },
    });
    const field = dialog.querySelector('[name="device_url"]');
    const listen = dialog.querySelector('#listen-onvif');
    const hint = dialog.querySelector('#announcements');
    listen.onclick = async () => {
        listen.disabled = true;
        hint.textContent = 'Listening for ONVIF startup announcements for six seconds…';
        try {
            const urls = await api('/onvif/announcements', { method: 'POST' });
            hint.textContent = urls.length ? 'Verify the camera address before signing in.' : 'No startup announcements heard. Enter the device address manually.';
            for (const url of urls) {
                const choose = document.createElement('button');
                choose.type = 'button';
                choose.textContent = url;
                choose.onclick = () => {
                    field.value = url;
                    dialog.querySelector('[name="password"]').value = '';
                    dialog.querySelector('#onvif-profiles').replaceChildren();
                    inspectedCredentials = '';
                };
                hint.append(choose);
            }
        }
        catch (error) {
            hint.textContent = String(error);
        }
        finally {
            listen.disabled = false;
        }
    };
    field.focus();
}
//# sourceMappingURL=onvif.js.map