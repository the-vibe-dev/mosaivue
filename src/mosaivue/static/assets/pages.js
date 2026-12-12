import { api, download, layoutRevisionConflict } from './api.js';
import { renderBackup } from './backup.js';
import { LayoutEditor } from './editor.js';
import { renderDisplay } from './display.js';
import { featureDescription, featureSupport, layoutDisplayState, raspberryPiRendererHelp, rendererFeatures, rendererPerformanceFields } from './display-state.js';
import { renderAccess } from './access.js';
import { renderLive } from './live.js';
import { newId } from './ids.js';
import { bindLayoutOutputFields, layoutOutputFields, resolveLayoutOutput } from './layout-output.js';
import { credentialEdit, filterCameras, mergeProfileEdit, rotationEntries } from './forms.js';
import { onvifDialog } from './onvif.js';
import { renderPlaylists } from './playlists.js';
import { renderSchedules } from './schedules.js';
import { gridGeometry, templateGeometry } from './templates.js';
import { navigate } from './router.js';
import { badge, emptyState, escapeHtml, formatBytes, formatDuration, icon, openDialog, pageHeader, skeleton, toast } from './ui.js';
// Each route owns its render target; an older request cannot overwrite a newer page.
const content = () => {
    const host = document.querySelector('#page-content');
    const root = document.createElement('div');
    host.replaceChildren(root);
    return root;
};
let activeEditor = null;
function cleanEditor() {
    activeEditor?.destroy();
    activeEditor = null;
    document.body.classList.remove('editor-mode');
}
function errorMessage(error) {
    return error instanceof Error ? error.message : String(error);
}
const reapplyHelp = '<p class="display-notice">Saving camera or rotation settings does not rebuild the current wall. <a href="/layouts" data-route>Apply or reapply a layout</a> to load all saved settings. Reapplying restarts its streams and ends camera focus.</p>';
function streamCounts(stream) {
    const hint = stream.last_restart_reason
        ? `Last restart: ${stream.last_restart_reason}`
        : 'Counts since renderer start; planned camera changes are switches';
    const switches = stream.switch_count ?? 0;
    return `<span class="restart-count" title="${escapeHtml(hint)}">${stream.restart_count} restarts${switches ? ` · ${switches} switches` : ''}</span>`;
}
export async function playlistsPage() {
    cleanEditor();
    const root = content();
    try {
        await renderPlaylists(root);
    }
    catch (error) {
        root.textContent = errorMessage(error);
    }
}
export async function activityPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Activity', 'Playback, resource use and recent actions');
    try {
        const [history, events, renderer] = await Promise.all([
            api('/health/history'), api('/activity'),
            api('/renderer/status'),
        ]);
        const op = renderer.operation;
        const table = (name, columns, rows) => {
            const section = document.createElement('section');
            section.className = 'panel';
            section.innerHTML = `<h2>${name}</h2><div class="data-table-wrap"><table class="data-table"><thead><tr>${columns.map(c => '<th>' + c + '</th>').join('')}</tr></thead><tbody>${rows.map(row => '<tr>' + row.map(v => '<td>' + escapeHtml(v) + '</td>').join('') + '</tr>').join('')}</tbody></table></div>`;
            root.append(section);
        };
        const summary = document.createElement('p');
        summary.textContent = (op?.state ? `Last layout operation · ${op.state} · ${op.confirmed}/${op.expected} confirmed. ` : '') + (renderer.pending_changes ? 'Saved changes are pending.' : '');
        root.append(summary);
        table('Performance · latest minute samples', ['Time', 'CPU', 'Available RAM', 'Live tiles', 'Browser feeds'], history.reverse().filter((_, i) => i % 12 === 0).map(h => [new Date(h.timestamp).toLocaleTimeString(), h.cpu_percent + '%', h.available_mb + ' MiB', String(h.live), h.live_workers + ' / ' + h.live_limit]));
        table('Recent activity', ['Time', 'Account', 'Event', 'State'], events.map(e => [new Date(e.time).toLocaleString(), e.user || 'System', e.action, [e.details.state, e.details.camera_id].filter(Boolean).join(' · ')]));
    }
    catch (error) {
        root.textContent = errorMessage(error);
    }
}
export async function accessPage() {
    cleanEditor();
    const root = content();
    try {
        await renderAccess(root);
    }
    catch (error) {
        root.textContent = errorMessage(error);
    }
}
export async function livePage() {
    cleanEditor();
    const root = content();
    try {
        await renderLive(root);
    }
    catch (error) {
        root.textContent = errorMessage(error);
    }
}
export async function dashboardPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Dashboard', 'Live health and appliance overview', `<a class="button button-primary" href="/layouts" data-route>${icon('layout')} Open layouts</a>`) + skeleton(5);
    try {
        const [status, layouts, cameras, rendererConfig, displayProfiles] = await Promise.all([
            api('/system/status'),
            api('/layouts'),
            api('/cameras'),
            api('/renderer/config'),
            api('/display/profiles'),
        ]);
        const backendLabels = { auto: 'Automatic', omxplayer: 'OMXPlayer (legacy Pi)', gstreamer: 'GStreamer (modern)' };
        const backendOptions = rendererConfig.options.map((option) => `<option value="${escapeHtml(option.name)}" ${option.name === rendererConfig.selected ? 'selected' : ''} ${!option.available ? 'disabled' : ''}>${escapeHtml(backendLabels[option.name] ?? option.name)}${option.available ? '' : ' — unavailable'}</option>`).join('');
        const active = layouts.find((item) => item.id === status.renderer.active_layout_id);
        const activeOutput = resolveLayoutOutput(active?.revision?.data, active?.display_profile_id, displayProfiles, status.renderer);
        const display = active ? layoutDisplayState(active, status.renderer, activeOutput) : null;
        const streams = Object.values(status.renderer.streams ?? {});
        const live = streams.filter((item) => item.state === 'LIVE').length;
        const failed = streams.filter((item) => !['LIVE', 'CONNECTING'].includes(item.state)).length;
        const displayHealthy = status.renderer.state === 'RUNNING' && live > 0 && live === streams.length && failed === 0;
        root.innerHTML = `
      ${pageHeader('Dashboard', 'Live health and appliance overview', `<a class="button button-primary" href="/layouts" data-route>${icon('layout')} Open layouts</a>`)}
      <section class="dashboard-hero">
        <div class="hero-copy">
          <div class="eyeline"><span class="live-pulse ${displayHealthy ? '' : 'needs-attention'}"></span>${displayHealthy ? 'Display online' : 'Renderer attention needed'}</div>
          <h2>${escapeHtml(status.renderer.focused ? 'Camera focus active' : active?.name ?? 'No layout reported by renderer')}</h2>
          <p>${display ? `${escapeHtml(active?.name)} · ${escapeHtml(display.label)}` : 'Open layouts to apply a saved wall, or check Renderer if the display is unavailable.'}</p>
          <div class="hero-actions">
            ${active ? `<a href="/layouts/${active.id}/edit" data-route class="button button-secondary">${icon('edit')} Edit active layout</a>` : `<a href="/layouts" data-route class="button button-secondary">${icon('plus')} Create layout</a>`}
            <a href="/remote" data-route class="button button-ghost">${icon('remote')} Remote control</a>
          </div>
        </div>
        <div class="wall-preview" aria-label="Saved layout illustration" style="aspect-ratio:${activeOutput.width}/${activeOutput.height}">
          ${!status.renderer.focused && display?.kind === 'applied' ? active?.revision?.data.slots.slice(0, 8).map((slot) => {
            const camera = cameras.find((item) => item.id === (slot.selected_camera_id ?? slot.camera_id));
            const health = status.renderer.streams?.[slot.id];
            return `<div class="wall-preview-tile" style="left:${slot.x * 100}%;top:${slot.y * 100}%;width:${slot.width * 100}%;height:${slot.height * 100}%;z-index:${slot.z_index}">
              <span class="preview-noise"></span><strong>${escapeHtml(camera?.name ?? slot.label ?? slot.name)}</strong><i class="health-dot health-${(health?.state ?? 'CONNECTING').toLowerCase()}"></i>
            </div>`;
        }).join('') : `<div class="wall-preview-empty">${status.renderer.focused ? 'A camera is focused. The saved wall returns when focus ends.' : display ? escapeHtml(display.detail) : 'Display layout unavailable'}</div>`}
        </div>
      </section>
      <section class="metric-strip">
        <article><span>Healthy streams</span><strong>${live}<small> / ${streams.length}</small></strong><em>${!streams.length ? 'No streams running' : failed ? `${failed} need attention` : 'All healthy'}</em></article>
        <article><span>CPU load</span><strong>${status.metrics.cpu_percent.toFixed(0)}<small>%</small></strong><em>${status.metrics.cpu_temperature_c != null ? `${status.metrics.cpu_temperature_c.toFixed(1)}°C` : 'temperature unavailable'}</em></article>
        <article><span>Memory</span><strong>${status.metrics.memory.percent.toFixed(0)}<small>%</small></strong><em>${formatBytes(status.metrics.memory.used_bytes)} used</em></article>
        <article><span>Renderer</span><strong class="metric-word">${escapeHtml(status.renderer.backend ?? 'offline')}</strong><em>${escapeHtml(status.renderer.sink ?? status.renderer.state)}</em></article>
      </section>
      <div class="dashboard-grid">
        <section class="panel stream-health-panel">
          <div class="panel-header"><div><h2>Stream health</h2><p>Independent recovery state for every active tile</p></div><a href="/renderer" data-route>Renderer details ${icon('chevron')}</a></div>
          <div class="health-list">
            ${streams.length ? streams.map((stream) => {
            const camera = cameras.find((item) => item.id === stream.camera_id);
            const tone = stream.state === 'LIVE' ? 'good' : ['CONNECTING', 'RECONNECTING'].includes(stream.state) ? 'warn' : 'bad';
            return `<div class="health-row"><span class="camera-avatar">${icon('camera')}</span><div><strong>${escapeHtml(camera?.name ?? stream.camera_id)}</strong><small>${escapeHtml(stream.detail ?? `Slot ${stream.slot_id.slice(0, 8)}`)}</small></div>${badge(stream.state, tone)}${streamCounts(stream)}<button class="icon-button" data-restart-slot="${stream.slot_id}" title="Restart this stream">${icon('refresh')}</button></div>`;
        }).join('') : emptyState('camera', 'No active streams', 'Apply a layout to begin rendering cameras.')}
          </div>
        </section>
        <section class="panel quick-panel">
          <div class="panel-header"><div><h2>Appliance</h2><p>Local-first system details</p></div></div>
          <dl class="detail-list">
            <div><dt>Version</dt><dd>${escapeHtml(status.version)}</dd></div>
            <div><dt>Profile</dt><dd>${escapeHtml(status.settings.profile)}</dd></div>
            <div><dt>Output</dt><dd>${status.renderer.output ? `${status.renderer.output.width} × ${status.renderer.output.height}` : 'Not detected'}</dd></div>
            <div><dt>Renderer uptime</dt><dd>${formatDuration(status.renderer.uptime_seconds ?? 0)}</dd></div>
            <div><dt>Saved cameras</dt><dd>${status.counts.cameras}</dd></div>
            <div><dt>Saved layouts</dt><dd>${status.counts.layouts}</dd></div>
          </dl>
          <label class="backend-setting"><span>Display player</span><select class="select" id="dashboard-renderer-backend" ${rendererConfig.can_change ? '' : 'disabled'}>${backendOptions}</select></label>
          <p class="form-help">Changing the player restarts the display. The saved layout returns automatically.</p>
          <div class="panel-actions"><a href="/system" data-route class="button button-ghost">System health</a><a href="/backup" data-route class="button button-ghost">Backup</a></div>
        </section>
      </div>`;
        root.querySelectorAll('[data-restart-slot]').forEach((button) => button.addEventListener('click', async () => {
            try {
                await api(`/renderer/streams/${button.dataset.restartSlot}/restart`, { method: 'POST' });
                toast('Stream restart requested', 'success');
            }
            catch (error) {
                toast(errorMessage(error), 'error');
            }
        }));
        root.querySelector('#dashboard-renderer-backend')?.addEventListener('change', async (event) => {
            const select = event.currentTarget;
            select.disabled = true;
            try {
                const result = await api('/renderer/config', { method: 'PUT', body: JSON.stringify({ renderer_backend: select.value }) });
                toast(result.restart_requested ? 'Display player is restarting' : 'Display player setting saved', 'success');
                window.setTimeout(() => { if (location.pathname === '/' && root.isConnected)
                    void dashboardPage(); }, 12000);
            }
            catch (error) {
                select.value = rendererConfig.selected;
                toast(errorMessage(error), 'error');
            }
            finally {
                select.disabled = !rendererConfig.can_change;
            }
        });
    }
    catch (error) {
        root.innerHTML = pageHeader('Camera wall', 'Live health and appliance overview') + emptyState('offline', 'Unable to load dashboard', errorMessage(error), '<a class="button button-primary" href="/">Retry</a>');
    }
}
export async function camerasPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Cameras', 'Save each RTSP camera once and reuse it everywhere', `<button class="button button-secondary" id="import-onvif">${icon('upload')} Import ONVIF</button><button class="button button-primary" id="add-camera">${icon('plus')} Add camera</button>`) + skeleton(5);
    let query = '';
    let cameraStatus = 'all';
    const refresh = async () => {
        const cameras = await api('/cameras');
        root.innerHTML = `${pageHeader('Cameras', 'Save each RTSP camera once and reuse it everywhere', `<button class="button button-secondary" id="import-onvif">${icon('upload')} Import ONVIF</button><button class="button button-primary" id="add-camera">${icon('plus')} Add camera</button>`)}
      ${reapplyHelp}
      <section class="panel table-panel">
        <div class="table-toolbar"><label class="search-field">${icon('search')}<input id="camera-filter" type="search" aria-label="Search cameras" placeholder="Search name, host, vendor, or tags" value="${escapeHtml(query)}" /></label><select class="select camera-status-filter" id="camera-status-filter" aria-label="Camera status filter">${['all', 'enabled', 'disabled'].map((value) => `<option value="${value}" ${cameraStatus === value ? 'selected' : ''}>${value === 'all' ? 'All cameras' : value[0].toUpperCase() + value.slice(1)}</option>`).join('')}</select><span id="camera-result-count" aria-live="polite"></span></div>
        ${cameras.length ? `<div class="data-table-wrap"><table class="data-table"><thead><tr><th>Camera</th><th>Location</th><th>Profiles</th><th>Tags</th><th>Status</th><th></th></tr></thead><tbody>${cameras.map((camera) => `
          <tr data-camera-row="${camera.id}" data-filter="${escapeHtml(`${camera.name} ${camera.location ?? ''} ${camera.tags.join(' ')}`.toLowerCase())}">
            <td><div class="table-primary"><span class="camera-avatar">${icon('camera')}</span><span><strong>${escapeHtml(camera.name)}</strong><small>${escapeHtml(camera.vendor)}${camera.model ? ` · ${escapeHtml(camera.model)}` : ''}</small></span></div></td>
            <td>${escapeHtml(camera.location ?? camera.host ?? '—')}</td>
            <td>${camera.stream_profiles.map((profile) => `<span class="profile-label">${escapeHtml(profile.name)}${profile.width && profile.height ? ` ${profile.width} × ${profile.height}` : ''}</span>`).join(' ')}</td>
            <td><div class="tag-list">${camera.tags.slice(0, 3).map((tag) => `<span>${escapeHtml(tag)}</span>`).join('') || '—'}</div></td>
            <td>${badge(camera.enabled ? 'Enabled' : 'Disabled', camera.enabled ? 'good' : 'neutral')}</td>
            <td><div class="row-actions"><button class="icon-button" data-camera-test="${camera.id}" title="Test stream">${icon('test')}</button><button class="icon-button" data-camera-preview="${camera.id}" title="Preview">${icon('play')}</button><button class="icon-button" data-camera-edit="${camera.id}" title="Edit">${icon('edit')}</button><button class="icon-button" data-camera-duplicate="${camera.id}" title="Duplicate camera" aria-label="Duplicate ${escapeHtml(camera.name)}">${icon('copy')}</button><button class="icon-button" data-camera-delete="${camera.id}" title="Delete">${icon('trash')}</button></div></td>
          </tr>`).join('')}</tbody></table></div>` : emptyState('camera', 'No cameras saved', 'Add an RTSP stream to create the reusable camera registry.', `<button class="button button-primary" id="empty-add-camera">${icon('plus')} Add your first camera</button>`)}
      <p id="camera-no-matches" class="filter-empty" hidden>No cameras match these filters.</p></section>`;
        const openCreate = () => cameraDialog(null, refresh);
        root.querySelector('#add-camera')?.addEventListener('click', openCreate);
        root.querySelector('#import-onvif')?.addEventListener('click', () => onvifDialog(refresh));
        root.querySelector('#empty-add-camera')?.addEventListener('click', openCreate);
        const filter = root.querySelector('#camera-filter');
        const statusFilter = root.querySelector('#camera-status-filter');
        const applyFilter = () => {
            query = filter?.value ?? '';
            cameraStatus = statusFilter?.value ?? 'all';
            const matches = new Set(filterCameras(cameras, query, cameraStatus).map((camera) => camera.id));
            root.querySelectorAll('[data-camera-row]').forEach((row) => { row.hidden = !matches.has(row.dataset.cameraRow ?? ''); });
            root.querySelector('#camera-result-count').textContent = `${matches.size} of ${cameras.length} cameras`;
            root.querySelector('#camera-no-matches').hidden = !cameras.length || matches.size > 0;
        };
        filter?.addEventListener('input', applyFilter);
        statusFilter?.addEventListener('change', applyFilter);
        applyFilter();
        root.querySelectorAll('[data-camera-duplicate]').forEach((button) => button.addEventListener('click', async () => {
            button.disabled = true;
            try {
                await api(`/cameras/${button.dataset.cameraDuplicate}/duplicate`, { method: 'POST' });
                toast('Camera duplicated and disabled. Edit its address before enabling.', 'success');
                await refresh();
            }
            catch (error) {
                toast(errorMessage(error), 'error');
                button.disabled = false;
            }
        }));
        root.querySelectorAll('[data-camera-edit]').forEach((button) => button.addEventListener('click', () => cameraDialog(cameras.find((item) => item.id === button.dataset.cameraEdit) ?? null, refresh)));
        root.querySelectorAll('[data-camera-test]').forEach((button) => button.addEventListener('click', () => void testCamera(button.dataset.cameraTest)));
        root.querySelectorAll('[data-camera-preview]').forEach((button) => button.addEventListener('click', () => void previewCamera(button.dataset.cameraPreview)));
        root.querySelectorAll('[data-camera-delete]').forEach((button) => button.addEventListener('click', async () => {
            if (!confirm('Delete this camera? Remove its layout and rotation references first.'))
                return;
            try {
                await api(`/cameras/${button.dataset.cameraDelete}`, { method: 'DELETE' });
                toast('Camera deleted', 'success');
                await refresh();
            }
            catch (error) {
                toast(errorMessage(error), 'error');
            }
        }));
    };
    try {
        await refresh();
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Unable to load cameras', errorMessage(error));
    }
}
function cameraDialog(camera, refresh) {
    const profiles = camera?.stream_profiles.length ? camera.stream_profiles : [{ name: 'Main', url: '', transport: 'tcp', latency_profile: 'low', priority: 0 }];
    const body = `<div class="form-grid two">
      <label><span>Name</span><input class="input" name="name" required value="${escapeHtml(camera?.name ?? '')}" /></label>
      <label><span>Location</span><input class="input" name="location" value="${escapeHtml(camera?.location ?? '')}" placeholder="Front porch" /></label>
      <label><span>Vendor</span><input class="input" name="vendor" value="${escapeHtml(camera?.vendor ?? 'generic')}" /></label>
      <label><span>Model</span><input class="input" name="model" value="${escapeHtml(camera?.model ?? '')}" /></label>
      <label class="span-two"><span>Description</span><textarea class="textarea" name="description">${escapeHtml(camera?.description ?? '')}</textarea></label>
      <label><span>Username</span><input class="input" name="username" autocomplete="off" value="${escapeHtml(camera?.username ?? '')}" /></label>
      <label><span>Password ${camera?.has_password ? '<small>Leave blank to keep saved password</small>' : ''}</span><input class="input" type="password" name="password" autocomplete="new-password" /></label>
      ${camera?.has_password ? '<label class="checkbox-row span-two"><input type="checkbox" name="clear_credentials" /><span>Remove saved username and password</span></label>' : ''}
      <label class="span-two"><span>Tags</span><input class="input" name="tags" value="${escapeHtml(camera?.tags.join(', ') ?? '')}" placeholder="outside, door, priority" /></label>
      <label class="checkbox-row span-two"><input type="checkbox" name="enabled" ${camera?.enabled === false ? '' : 'checked'} /><span>Camera enabled</span></label>
    </div>
    <div class="form-section-title"><div><strong>Stream profiles</strong><small>Use lower-resolution substreams for small tiles.</small></div><button type="button" class="button button-ghost button-small" id="add-profile">${icon('plus')} Add profile</button></div>
    <div id="profile-list">${profiles.map((profile, index) => profileFields(profile, index)).join('')}</div>`;
    const dialog = openDialog({
        title: camera ? `Edit ${camera.name}` : 'Add camera', body, wide: true, submitLabel: camera ? 'Save changes' : 'Add camera',
        onSubmit: async (modal) => {
            const form = modal.querySelector('form');
            const value = (name) => form.elements.namedItem(name)?.value.trim() ?? '';
            const streamProfiles = [...modal.querySelectorAll('[data-profile]')].map((row, index) => mergeProfileEdit(profiles[Number(row.dataset.profile)], {
                name: row.querySelector('[name="profile_name"]').value.trim() || `Profile ${index + 1}`,
                url: row.querySelector('[name="profile_url"]').value.trim(),
                transport: row.querySelector('[name="profile_transport"]').value,
                latency_profile: row.querySelector('[name="profile_latency"]').value,
                width: Number(row.querySelector('[name="profile_width"]').value) || null,
                height: Number(row.querySelector('[name="profile_height"]').value) || null,
                priority: profiles[Number(row.dataset.profile)]?.priority ?? (Math.max(-1, ...profiles.map((profile) => profile.priority ?? 0)) + 1 + Number(row.dataset.profile) - profiles.length),
            })).filter((profile) => profile.url);
            if (!value('name') || !streamProfiles.length) {
                toast('Name and at least one RTSP URL are required', 'warning');
                return false;
            }
            const password = form.elements.namedItem('password').value;
            const clearCredentials = form.elements.namedItem('clear_credentials')?.checked ?? false;
            const payload = {
                name: value('name'), location: value('location') || null, vendor: value('vendor') || 'generic', model: value('model') || null,
                description: value('description'), username: value('username') || null, tags: value('tags').split(',').map((item) => item.trim()).filter(Boolean),
                enabled: form.elements.namedItem('enabled').checked, stream_profiles: streamProfiles,
            };
            Object.assign(payload, credentialEdit(password, clearCredentials));
            if (clearCredentials)
                delete payload.username;
            try {
                await api(camera ? `/cameras/${camera.id}` : '/cameras', { method: camera ? 'PUT' : 'POST', body: JSON.stringify(payload) });
                toast(camera ? 'Camera saved. Reapply its layout to load the updated settings.' : 'Camera added', 'success');
                await refresh();
                return true;
            }
            catch (error) {
                toast(errorMessage(error), 'error');
                return false;
            }
        },
    });
    let profileIndex = profiles.length;
    dialog.querySelector('#add-profile')?.addEventListener('click', () => {
        dialog.querySelector('#profile-list')?.insertAdjacentHTML('beforeend', profileFields({ name: `Profile ${profileIndex + 1}`, url: '', transport: 'tcp', latency_profile: 'low' }, profileIndex++));
        attachProfileRemove(dialog);
    });
    attachProfileRemove(dialog);
}
function profileFields(profile, index) {
    return `<div class="profile-form" data-profile="${index}"><div class="profile-form-head"><strong>Profile ${index + 1}</strong><button type="button" class="icon-button" data-remove-profile title="Remove profile">${icon('trash')}</button></div><div class="form-grid profile-grid">
    <label><span>Name</span><input class="input" name="profile_name" value="${escapeHtml(profile.name ?? 'Main')}" /></label>
    <label class="profile-url"><span>RTSP / RTSPS URL</span><input class="input mono" name="profile_url" required value="${escapeHtml(profile.url ?? '')}" placeholder="rtsp:// or rtsps://camera/stream" /></label>
    <label><span>Transport</span><select class="select" name="profile_transport"><option value="tcp" ${profile.transport === 'tcp' ? 'selected' : ''}>TCP</option><option value="udp" ${profile.transport === 'udp' ? 'selected' : ''}>UDP</option><option value="auto" ${profile.transport === 'auto' ? 'selected' : ''}>Auto</option></select></label>
    <label><span>Latency</span><select class="select" name="profile_latency">${['ultra-low', 'low', 'normal', 'stable'].map((value) => `<option value="${value}" ${profile.latency_profile === value ? 'selected' : ''}>${value}</option>`).join('')}</select></label>
    <label><span>Width</span><input class="input" type="number" name="profile_width" min="1" max="16384" value="${profile.width ?? ''}" placeholder="1920" /></label>
    <label><span>Height</span><input class="input" type="number" name="profile_height" min="1" max="16384" value="${profile.height ?? ''}" placeholder="1080" /></label>
  </div></div>`;
}
function attachProfileRemove(dialog) {
    dialog.querySelectorAll('[data-remove-profile]').forEach((button) => button.onclick = () => {
        if (dialog.querySelectorAll('[data-profile]').length <= 1) {
            toast('At least one stream profile is required', 'warning');
            return;
        }
        button.closest('[data-profile]')?.remove();
    });
}
async function testCamera(cameraId) {
    const dialog = openDialog({ title: 'Testing stream', body: `<div class="probe-progress"><span class="spinner"></span><p>Connecting and discovering the camera stream…</p></div>` });
    try {
        const result = await api(`/cameras/${cameraId}/test`, { method: 'POST' });
        dialog.querySelector('.modal-body').innerHTML = result.success ? `<div class="probe-result success">${icon('check')}<h3>Stream connected</h3>${Array.isArray(result.recommendations) ? result.recommendations.map(hint => '<p>' + escapeHtml(hint) + '</p>').join('') : ''}<dl class="detail-list"><div><dt>Response</dt><dd>${escapeHtml(result.response_time_ms)} ms</dd></div><div><dt>Codec</dt><dd>${escapeHtml(result.codec ?? 'Unknown')}</dd></div><div><dt>Resolution</dt><dd>${result.width && result.height ? `${escapeHtml(result.width)} × ${escapeHtml(result.height)}` : 'Not reported'}</dd></div><div><dt>Frame rate</dt><dd>${escapeHtml(result.framerate ?? 'Unknown')}</dd></div></dl></div>` : `<div class="probe-result error">${icon('offline')}<h3>Connection failed</h3><p>${escapeHtml(result.error)}</p></div>`;
    }
    catch (error) {
        dialog.querySelector('.modal-body').innerHTML = `<div class="probe-result error">${icon('offline')}<h3>Test unavailable</h3><p>${escapeHtml(errorMessage(error))}</p></div>`;
    }
}
async function previewCamera(cameraId) {
    const dialog = openDialog({ title: 'Camera preview', body: `<div class="preview-loading"><span class="spinner"></span></div>`, wide: true });
    try {
        const blob = await api(`/cameras/${cameraId}/preview?width=960`);
        if (!dialog.isConnected)
            return;
        const url = URL.createObjectURL(blob);
        dialog.querySelector('.modal-body').innerHTML = `<img class="camera-preview-image" src="${url}" alt="Camera preview" />`;
        dialog.addEventListener('close', () => URL.revokeObjectURL(url));
    }
    catch (error) {
        dialog.querySelector('.modal-body').innerHTML = emptyState('offline', 'Preview unavailable', errorMessage(error));
    }
}
export async function layoutsPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Layouts', 'Reusable display arrangements with safe revision history', `<button class="button button-primary" id="create-layout">${icon('plus')} New layout</button>`) + skeleton(4);
    const refresh = async () => {
        const [layouts, cameras, renderer, displayProfiles] = await Promise.all([api('/layouts'), api('/cameras'), api('/renderer/status').catch(() => null), api('/display/profiles')]);
        root.innerHTML = `${pageHeader('Layouts', 'Reusable display arrangements with safe revision history', `<button class="button button-primary" id="create-layout">${icon('plus')} New layout</button>`)}
      <p class="display-notice">Save draft stores a revision. Apply sends the saved revision shown here and current camera settings to the renderer; stream health confirms playback separately. If another client changes that revision, refresh before applying. Reapply restarts streams and ends focus. Enabled schedules can replace a manually applied layout.</p>
      <div class="layout-list">${layouts.length ? layouts.map((layout) => {
            const slots = layout.revision?.data.slots ?? [];
            const output = resolveLayoutOutput(layout.revision?.data, layout.display_profile_id, displayProfiles, renderer);
            const display = layoutDisplayState(layout, renderer, output);
            return `<article class="layout-row ${display.kind === 'applied' ? 'is-active' : ''}" data-layout-id="${layout.id}" data-display-state="${display.kind}">
          <div class="mini-layout" style="aspect-ratio:${output.width}/${output.height};background:${escapeHtml(layout.revision?.data.background ?? '#05080c')}">${slots.slice(0, 12).map((slot) => `<i style="left:${slot.x * 100}%;top:${slot.y * 100}%;width:${slot.width * 100}%;height:${slot.height * 100}%"></i>`).join('')}</div>
          <div class="layout-row-main"><div class="layout-name-line"><h2>${escapeHtml(layout.name)}</h2>${badge(display.label, display.tone)}</div><p>${escapeHtml(layout.description || 'No description')}</p><span>${slots.length} slots · saved revision ${layout.current_revision} · updated ${new Date(layout.updated_at).toLocaleString()}</span><p class="layout-display-detail">${escapeHtml(display.detail)}</p></div>
          <div class="layout-row-actions"><button class="button button-ghost" data-layout-activate="${layout.id}">${icon('play')} ${display.action}</button><a class="button button-secondary" href="/layouts/${layout.id}/edit" data-route>${icon('edit')} Edit</a><button class="icon-button" data-layout-duplicate="${layout.id}" title="Duplicate layout" aria-label="Duplicate ${escapeHtml(layout.name)}">${icon('copy')}</button><button class="icon-button" data-layout-revisions="${layout.id}" title="Revision history">${icon('logs')}</button><button class="icon-button" data-layout-delete="${layout.id}" title="Delete" ${layout.active ? 'disabled' : ''}>${icon('trash')}</button></div>
        </article>`;
        }).join('') : emptyState('layout', 'No layouts yet', 'Create a visual layout, drag cameras into place, and apply it without rebooting.', `<button class="button button-primary" id="empty-create-layout">${icon('plus')} Create layout</button>`)}</div>`;
        const create = () => createLayoutDialog(cameras, displayProfiles, renderer, refresh);
        root.querySelector('#create-layout')?.addEventListener('click', create);
        root.querySelector('#empty-create-layout')?.addEventListener('click', create);
        root.querySelectorAll('[data-layout-activate]').forEach((button) => button.addEventListener('click', async () => {
            button.disabled = true;
            const target = layouts.find((layout) => layout.id === button.dataset.layoutActivate);
            try {
                await api(`/layouts/${target.id}/activate`, { method: 'POST', body: JSON.stringify({ expected_revision: target.current_revision, expected_revision_id: target.revision?.id }) });
                toast('Selected saved revision applied; check stream health for playback', 'success');
                await refresh();
            }
            catch (error) {
                toast(errorMessage(error), 'error');
                button.disabled = false;
                if (layoutRevisionConflict(error))
                    await refresh();
            }
        }));
        root.querySelectorAll('[data-layout-delete]').forEach((button) => button.addEventListener('click', async () => {
            if (!confirm('Delete this layout and its revision history?'))
                return;
            try {
                await api(`/layouts/${button.dataset.layoutDelete}`, { method: 'DELETE' });
                toast('Layout deleted', 'success');
                await refresh();
            }
            catch (error) {
                toast(errorMessage(error), 'error');
            }
        }));
        root.querySelectorAll('[data-layout-duplicate]').forEach((button) => button.addEventListener('click', () => {
            const source = layouts.find((item) => item.id === button.dataset.layoutDuplicate);
            openDialog({ title: `Duplicate ${source.name}`, body: `<label><span>New layout name</span><input class="input" name="name" required maxlength="255" value="${escapeHtml(`${source.name} Copy`)}" /></label>`, submitLabel: 'Create copy', onSubmit: async (dialog) => {
                    const data = structuredClone(source.revision?.data ?? initialLayoutData('empty', []));
                    if (Array.isArray(data.slots))
                        data.slots = data.slots.map((slot) => ({ ...slot, id: newId() }));
                    const name = dialog.querySelector('[name="name"]').value.trim();
                    await api('/layouts', { method: 'POST', body: JSON.stringify({ name, description: source.description, display_profile_id: source.display_profile_id, data }) });
                    toast('Layout duplicated as a new draft', 'success');
                    await refresh();
                    return true;
                } });
        }));
        root.querySelectorAll('[data-layout-revisions]').forEach((button) => button.addEventListener('click', () => void revisionDialog(button.dataset.layoutRevisions, refresh)));
    };
    try {
        await refresh();
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Unable to load layouts', errorMessage(error));
    }
}
function createLayoutDialog(cameras, profiles, renderer, refresh) {
    const initialOutput = { output_width: 1920, output_height: 1080 };
    let readOutput;
    const dialog = openDialog({
        title: 'Create layout',
        body: `<div class="form-grid"><label><span>Name</span><input class="input" name="name" required placeholder="Main" /></label><label><span>Description</span><textarea class="textarea" name="description" placeholder="Primary camera wall"></textarea></label>${layoutOutputFields(initialOutput, null, profiles)}<fieldset><legend>Starting point</legend><div class="template-choice"><label><input type="radio" name="template" value="empty" checked /><span>Empty canvas</span></label>${Array.from({ length: 15 }, (_, index) => `<label><input type="radio" name="template" value="${index + 2}" /><span>${index + 2} cameras · featured first</span></label>`).join('')}${[2, 3, 4].map((size) => `<label><input type="radio" name="template" value="grid-${size}" /><span>${size} × ${size} even grid</span></label>`).join('')}</div></fieldset></div>`,
        submitLabel: 'Create and edit',
        onSubmit: async (modal) => {
            const name = modal.querySelector('[name="name"]').value.trim();
            const description = modal.querySelector('[name="description"]').value.trim();
            const template = modal.querySelector('[name="template"]:checked').value;
            if (!name) {
                toast('Layout name is required', 'warning');
                return false;
            }
            const data = initialLayoutData(template, cameras);
            const output = readOutput();
            data.output_width = output.output_width;
            data.output_height = output.output_height;
            try {
                const layout = await api('/layouts', { method: 'POST', body: JSON.stringify({ name, description, display_profile_id: output.display_profile_id, data }) });
                await refresh();
                navigate(`/layouts/${layout.id}/edit`);
                return true;
            }
            catch (error) {
                toast(errorMessage(error), 'error');
                return false;
            }
        },
    });
    readOutput = bindLayoutOutputFields(dialog, initialOutput, profiles, renderer);
    dialog.querySelector('[name="name"]')?.focus();
}
function initialLayoutData(template, cameras) {
    const grid = /^grid-([234])$/.exec(template);
    const count = Number(template);
    const geometry = grid ? gridGeometry(Number(grid[1])) : Number.isInteger(count) && count >= 2 && count <= 16 ? templateGeometry(count) : [];
    return { schema_version: 1, background: '#05080c', output_width: 1920, output_height: 1080, grid_columns: 12, grid_rows: 12, slots: geometry.map(([x, y, width, height], index) => {
            const camera = cameras.filter((item) => item.enabled)[index];
            return { id: newId(), name: camera?.name ?? `Slot ${index + 1}`, type: camera ? 'fixed' : 'empty', x, y, width, height, z_index: 0, enabled: true, camera_id: camera?.id ?? null, rotation_group_id: null, selected_camera_id: null, stream_profile_id: null, stream_selection: 'automatic', aspect_mode: 'cover', crop: { top: 0, right: 0, bottom: 0, left: 0 }, background: '#090d12', border: '#27313c', border_width: 0, label: camera?.name ?? `Slot ${index + 1}`, title_position: 'bottom-left', muted: true, locked: false, opacity: 1, pixel_override: null };
        }) };
}
async function revisionDialog(layoutId, refresh) {
    try {
        const [revisions, current] = await Promise.all([api(`/layouts/${layoutId}/revisions`), api(`/layouts/${layoutId}`)]);
        const dialog = openDialog({ title: 'Revision history', body: `<p class="form-help">Restore tile data and layout dimensions as a new draft. The current name, description and display-profile assignment are retained.</p><div class="revision-list">${revisions.map((revision) => `<div><span><strong>Revision ${revision.revision}</strong><small>${new Date(revision.created_at).toLocaleString()} · ${escapeHtml(revision.status)}</small></span><button class="button button-ghost button-small" data-restore-revision="${revision.revision}">Restore</button></div>`).join('')}</div>` });
        dialog.querySelectorAll('[data-restore-revision]').forEach((button) => button.addEventListener('click', async () => {
            try {
                await api(`/layouts/${layoutId}/revisions/${button.dataset.restoreRevision}/restore`, { method: 'POST', body: JSON.stringify({ expected_revision: current.current_revision, expected_revision_id: current.revision?.id }) });
                toast('Revision restored as a new draft', 'success');
                dialog.close();
                await refresh();
            }
            catch (error) {
                toast(errorMessage(error), 'error');
            }
        }));
    }
    catch (error) {
        toast(errorMessage(error), 'error');
    }
}
export async function layoutEditorPage(layoutId) {
    cleanEditor();
    const root = content();
    root.innerHTML = skeleton(6);
    try {
        const [layout, cameras, groups, renderer, profiles] = await Promise.all([api(`/layouts/${layoutId}`), api('/cameras'), api('/rotation-groups'), api('/renderer/status').catch(() => null), api('/display/profiles')]);
        if (!root.isConnected)
            return;
        root.innerHTML = '';
        activeEditor = new LayoutEditor(root, layout, cameras, groups, undefined, renderer, profiles);
        activeEditor.mount();
        document.body.classList.add('editor-mode');
    }
    catch (error) {
        root.innerHTML = pageHeader('Layout editor', 'Visual camera placement') + emptyState('offline', 'Unable to open layout', errorMessage(error), '<a class="button button-primary" href="/layouts" data-route>Back to layouts</a>');
    }
}
export async function rotationsPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Rotation groups', 'Rotate selected tiles independently while fixed cameras remain untouched', `<button class="button button-primary" id="add-rotation">${icon('plus')} New group</button>`) + skeleton(4);
    const refresh = async () => {
        const [groups, cameras] = await Promise.all([api('/rotation-groups'), api('/cameras')]);
        root.innerHTML = `${pageHeader('Rotation groups', 'Rotate selected tiles independently while fixed cameras remain untouched', `<button class="button button-primary" id="add-rotation">${icon('plus')} New group</button>`)}<div class="rotation-grid">${groups.length ? groups.map((group) => `<article class="rotation-card"><div class="rotation-card-head"><span class="rotation-icon">${icon('rotate')}</span><div><h2>${escapeHtml(group.name)}</h2><p>Every ${group.interval_seconds} seconds · ${escapeHtml(group.order_mode)}</p></div>${badge(group.enabled ? 'Enabled' : 'Disabled', group.enabled ? 'good' : 'neutral')}</div><div class="rotation-camera-stack">${group.camera_entries.map((entry, index) => { const camera = cameras.find((item) => item.id === entry.camera_id); return `<span><i>${index + 1}</i>${escapeHtml(camera?.name ?? 'Missing camera')}</span>`; }).join('')}</div><dl class="compact-details"><div><dt>Preload</dt><dd>${escapeHtml(group.preconnect)}</dd></div><div><dt>Failure</dt><dd>${escapeHtml(group.failure_behavior === 'placeholder' ? 'hold (legacy placeholder setting)' : group.failure_behavior)}</dd></div></dl><div class="card-actions"><button class="button button-ghost" data-rotation-pause="${group.id}">${icon('pause')} Pause</button><button class="button button-ghost" data-rotation-resume="${group.id}">${icon('play')} Resume</button><button class="button button-secondary" data-rotation-edit="${group.id}">${icon('edit')} Edit</button><button class="icon-button" data-rotation-delete="${group.id}">${icon('trash')}</button></div></article>`).join('') : emptyState('rotate', 'No rotation groups', 'Create a group, choose cameras and an interval, then assign it to any layout tile.', `<button class="button button-primary" id="empty-add-rotation">${icon('plus')} Create group</button>`)}</div>`;
        root.querySelector('.page-header')?.insertAdjacentHTML('afterend', reapplyHelp);
        const open = (group) => rotationDialog(group, cameras, refresh);
        root.querySelector('#add-rotation')?.addEventListener('click', () => open(null));
        root.querySelector('#empty-add-rotation')?.addEventListener('click', () => open(null));
        root.querySelectorAll('[data-rotation-edit]').forEach((button) => button.addEventListener('click', () => open(groups.find((item) => item.id === button.dataset.rotationEdit) ?? null)));
        root.querySelectorAll('[data-rotation-pause]').forEach((button) => button.addEventListener('click', async () => { try {
            await api(`/rotation-groups/${button.dataset.rotationPause}/pause`, { method: 'POST' });
            toast('Rotation paused', 'success');
        }
        catch (error) {
            toast(errorMessage(error), 'error');
        } }));
        root.querySelectorAll('[data-rotation-resume]').forEach((button) => button.addEventListener('click', async () => { try {
            await api(`/rotation-groups/${button.dataset.rotationResume}/resume`, { method: 'POST' });
            toast('Rotation resumed', 'success');
        }
        catch (error) {
            toast(errorMessage(error), 'error');
        } }));
        root.querySelectorAll('[data-rotation-delete]').forEach((button) => button.addEventListener('click', async () => { if (!confirm('Delete this rotation group?'))
            return; try {
            await api(`/rotation-groups/${button.dataset.rotationDelete}`, { method: 'DELETE' });
            toast('Rotation group deleted', 'success');
            await refresh();
        }
        catch (error) {
            toast(errorMessage(error), 'error');
        } }));
    };
    try {
        await refresh();
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Unable to load rotation groups', errorMessage(error));
    }
}
function rotationDialog(group, cameras, refresh) {
    const existing = group?.camera_entries ?? [];
    const included = new Set(existing.map((entry) => entry.camera_id));
    const rows = [
        ...existing.map((entry) => ({ camera: cameras.find((camera) => camera.id === entry.camera_id), entry, selected: true })),
        ...cameras.filter((camera) => !included.has(camera.id)).map((camera) => ({ camera, entry: { camera_id: camera.id, weight: 1, stream_profile_id: null }, selected: false })),
    ];
    const dialog = openDialog({ title: group ? `Edit ${group.name}` : 'New rotation group', wide: true, submitLabel: group ? 'Save group' : 'Create group', body: `<div class="form-grid two">
    <label><span>Name</span><input class="input" name="name" value="${escapeHtml(group?.name ?? '')}" required maxlength="255" /></label>
    <label><span>Sync group (optional)</span><input class="input" name="sync" maxlength="100" value="${escapeHtml(group?.rotate_together_group ?? '')}" placeholder="Use the same interval and group"></label>
    <label><span>Interval seconds</span><input class="input" type="number" min="2" max="86400" name="interval" value="${group?.interval_seconds ?? 15}" required /></label>
    <label><span>Order</span><select class="select" name="order">${['sequential', 'reverse', 'random', 'weighted'].map((value) => `<option value="${value}" ${group?.order_mode === value ? 'selected' : ''}>${value}</option>`).join('')}</select></label>
    <label><span>Preload</span><select class="select" name="preconnect">${['off', 'next'].map((value) => `<option value="${value}" ${(group?.preconnect ?? 'off') === value ? 'selected' : ''}>${value}</option>`).join('')}</select></label>
    <label><span>Failure behavior</span><select class="select" name="failure">${['skip', 'hold', 'placeholder'].map((value) => `<option value="${value}" ${group?.failure_behavior === value ? 'selected' : ''} ${value === 'placeholder' ? 'disabled' : ''}>${value === 'placeholder' ? 'placeholder (legacy: hold behavior)' : value}</option>`).join('')}</select></label>
    <label><span>Start at selected camera number</span><input class="input" type="number" min="1" step="1" name="start_position" value="${(group?.start_position ?? 0) + 1}" required /></label>
    <label class="checkbox-row span-two"><input type="checkbox" name="enabled" ${group?.enabled === false ? '' : 'checked'} /><span>Group enabled</span></label>
    </div><div class="form-section-title"><div><strong>Cameras and sequence</strong><small>Use Move up and Move down to set order. Weight controls weighted rotation.</small></div></div>
    <div class="rotation-entry-list">${rows.map(({ camera, entry, selected }) => `<div class="rotation-entry" data-rotation-entry="${entry.camera_id}">
      <label class="checkbox-row"><input type="checkbox" name="camera" ${selected ? 'checked' : ''} /><span><strong>${escapeHtml(camera?.name ?? 'Missing camera')}</strong><small>${escapeHtml(camera?.location ?? camera?.host ?? '')}</small></span></label>
      <label><span>Profile</span><select class="select" name="entry_profile"><option value="">Automatic</option>${camera?.stream_profiles.map((profile) => `<option value="${profile.id}" ${entry.stream_profile_id === profile.id ? 'selected' : ''}>${escapeHtml(profile.name)}</option>`).join('') ?? ''}</select></label>
      <label><span>Weight</span><input class="input" type="number" name="entry_weight" min="1" max="100" step="1" value="${entry.weight}" required /></label>
      <div class="entry-order"><button type="button" class="button button-ghost button-small" data-entry-move="up" aria-label="Move ${escapeHtml(camera?.name ?? 'camera')} up">↑</button><button type="button" class="button button-ghost button-small" data-entry-move="down" aria-label="Move ${escapeHtml(camera?.name ?? 'camera')} down">↓</button></div>
    </div>`).join('')}</div>`, onSubmit: async (modal) => {
            const name = modal.querySelector('[name="name"]').value.trim();
            const entries = rotationEntries([...modal.querySelectorAll('[data-rotation-entry]')].map((row) => ({ cameraId: row.dataset.rotationEntry, selected: row.querySelector('[name="camera"]').checked, weight: Number(row.querySelector('[name="entry_weight"]').value), profileId: row.querySelector('[name="entry_profile"]').value })));
            if (!name || !entries.length) {
                toast('Name and at least one camera are required', 'warning');
                return false;
            }
            const startPosition = Number(modal.querySelector('[name="start_position"]').value) - 1;
            if (startPosition >= entries.length) {
                toast('Start position must refer to a selected camera', 'warning');
                return false;
            }
            const payload = { name, interval_seconds: Number(modal.querySelector('[name="interval"]').value), order_mode: modal.querySelector('[name="order"]').value, enabled: modal.querySelector('[name="enabled"]').checked, preconnect: modal.querySelector('[name="preconnect"]').value, failure_behavior: modal.querySelector('[name="failure"]').value, rotate_together_group: modal.querySelector('[name="sync"]').value.trim() || null, start_position: startPosition, camera_entries: entries };
            await api(group ? `/rotation-groups/${group.id}` : '/rotation-groups', { method: group ? 'PUT' : 'POST', body: JSON.stringify(payload) });
            toast('Rotation group saved. Reapply its layout to load all settings.', 'success');
            await refresh();
            return true;
        },
    });
    dialog.querySelectorAll('[data-entry-move]').forEach((button) => button.addEventListener('click', () => {
        const row = button.closest('[data-rotation-entry]');
        if (button.dataset.entryMove === 'up' && row.previousElementSibling)
            row.previousElementSibling.before(row);
        if (button.dataset.entryMove === 'down' && row.nextElementSibling)
            row.nextElementSibling.after(row);
        button.focus();
    }));
}
export async function schedulesPage() {
    cleanEditor();
    await renderSchedules(content());
}
export async function displayPage() {
    cleanEditor();
    await renderDisplay(content());
}
export async function rendererPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Renderer & performance', 'Pipeline capabilities, stream recovery, and safe synthetic benchmarking') + skeleton(5);
    try {
        const [status, backends, rendererConfig] = await Promise.all([api('/renderer/status'), api('/renderer/backends'), api('/renderer/config')]);
        root.innerHTML = `${pageHeader('Renderer & performance', 'Pipeline capabilities, stream recovery, and safe synthetic benchmarking', `<button class="button button-primary" id="run-benchmark">${icon('gauge')} Run benchmark</button>`)}<div class="renderer-overview"><section class="panel"><div class="panel-header"><div><h2>Active renderer</h2><p>Managed output with independent camera streams.</p></div>${badge(status.state, status.state === 'RUNNING' ? 'good' : 'bad')}</div><dl class="detail-list"><div><dt>Backend</dt><dd>${escapeHtml(status.backend ?? 'Unavailable')}</dd></div><div><dt>Sink</dt><dd>${escapeHtml(status.sink ?? '—')}</dd></div><div><dt>Output</dt><dd>${status.output ? `${status.output.width} × ${status.output.height}${status.output.fps ? ` · ${status.output.fps} FPS` : ''}` : '—'}</dd></div><div><dt>Uptime</dt><dd>${formatDuration(status.uptime_seconds ?? 0)}</dd></div><div><dt>Active streams</dt><dd>${Object.keys(status.streams ?? {}).length}</dd></div></dl></section><section class="panel"><div class="panel-header"><div><h2>Backend availability</h2><p>Players available on this device.</p></div></div><div class="backend-list">${backends.map((backend) => `<div><span class="backend-icon">${icon('gauge')}</span><span><strong>${escapeHtml(backend.name)}</strong><small>${escapeHtml(backend.reason ?? (backend.available ? 'Ready' : 'Unavailable'))}</small></span>${badge(backend.available ? 'Available' : 'Unavailable', backend.available ? 'good' : 'neutral')}</div>`).join('')}</div></section></div><section class="panel"><div class="panel-header"><div><h2>Per-stream state</h2><p>Restarts are recovery or manual actions; switches are planned camera changes. Counts reset when the renderer starts.</p></div></div><div class="health-list">${Object.values(status.streams ?? {}).map((stream) => `<div class="health-row"><span class="camera-avatar">${icon('camera')}</span><div><strong>${escapeHtml(stream.slot_id)}</strong><small>${escapeHtml(stream.detail ?? `${stream.decoded_frames} frames decoded`)}</small>${stream.decoder_selected ? `<small>Decoder ${escapeHtml(stream.decoder_selected)}</small>` : ''}</div>${badge(stream.state, stream.state === 'LIVE' ? 'good' : ['CONNECTING', 'RECONNECTING'].includes(stream.state) ? 'warn' : 'bad')}${streamCounts(stream)}<button class="icon-button" data-restart-slot="${stream.slot_id}">${icon('refresh')}</button></div>`).join('') || emptyState('camera', 'No streams', 'Apply a layout to create renderer branches.')}</div></section><section class="panel benchmark-panel" id="benchmark-result"><div><h2>Synthetic compositor benchmark</h2><p>Uses local generated video sources. It never contacts or changes cameras.</p></div><div class="benchmark-placeholder">No benchmark run in this session.</div></section>`;
        root.querySelector('.renderer-overview')?.insertAdjacentHTML('afterend', `<section class="panel capability-panel"><div class="panel-header"><div><h2>Implemented display features</h2><p>Feature support is separate from player availability. Saved compatibility settings can exist even when playback does not implement them.</p></div></div><div class="data-table-wrap"><table class="data-table capability-table"><thead><tr><th>Feature</th>${backends.map((backend) => `<th>${escapeHtml(backend.name)}${status.backend === backend.name ? ' · current' : ''}</th>`).join('')}</tr></thead><tbody>${rendererFeatures.map((feature) => `<tr><th scope="row">${feature.label}</th>${backends.map((backend) => `<td>${badge(featureDescription(backend, feature.key), featureSupport(backend, feature.key) === true ? 'good' : 'neutral')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>${backends.filter((backend) => backend.limitations?.length).map((backend) => `<div class="capability-limitations"><h3>${escapeHtml(backend.name)} limitations</h3><ul>${backend.limitations.map((item) => `<li>${escapeHtml(item)}</li>`).join('')}</ul></div>`).join('')}</section>`);
        const backendLabels = { auto: 'Automatic', omxplayer: 'OMXPlayer (legacy Pi)', gstreamer: 'GStreamer (modern)' };
        root.querySelector('.renderer-overview')?.insertAdjacentHTML('beforeend', `<section class="panel"><div class="panel-header"><div><h2>Display player</h2><p>Choose the player used for HDMI output.</p></div></div><label class="backend-setting"><span>Selected player</span><select class="select" id="renderer-backend-choice" aria-describedby="renderer-player-help" ${rendererConfig.can_change ? '' : 'disabled'}>${rendererConfig.options.map((option) => `<option value="${escapeHtml(option.name)}" ${option.name === rendererConfig.selected ? 'selected' : ''} ${!option.available ? 'disabled' : ''}>${escapeHtml(backendLabels[option.name] ?? option.name)}${option.available ? '' : ' — unavailable'}</option>`).join('')}</select></label><p class="form-help" id="renderer-player-help">${raspberryPiRendererHelp}</p><p class="form-help">Changing the player restarts the display and restores the active layout.</p></section>`);
        root.querySelector('#renderer-backend-choice')?.addEventListener('change', async (event) => {
            const select = event.currentTarget;
            select.disabled = true;
            try {
                const result = await api('/renderer/config', { method: 'PUT', body: JSON.stringify({ renderer_backend: select.value }) });
                toast(result.restart_requested ? 'Display player is restarting' : 'Display player setting saved', 'success');
                window.setTimeout(() => { if (location.pathname === '/renderer' && root.isConnected)
                    void rendererPage(); }, 12000);
            }
            catch (error) {
                select.value = rendererConfig.selected;
                toast(errorMessage(error), 'error');
            }
            finally {
                select.disabled = !rendererConfig.can_change;
            }
        });
        root.querySelector('.renderer-overview')?.insertAdjacentHTML('beforeend', `
      <section class="panel">
        <div class="panel-header"><div><h2>GStreamer performance</h2><p>Set the decoding preference and HDMI wall frame rate.</p></div></div>
        <form id="renderer-performance-settings">
          <fieldset class="form-grid renderer-performance-fields" ${rendererConfig.can_change ? '' : 'disabled'}>
            ${rendererPerformanceFields(rendererConfig)}
            ${rendererConfig.can_change ? '<button class="button button-primary" type="submit">Save performance settings</button>' : ''}
          </fieldset>
        </form>
      </section>`);
        const performanceForm = root.querySelector('#renderer-performance-settings');
        performanceForm?.addEventListener('submit', async (event) => {
            event.preventDefault();
            if (!rendererConfig.can_change)
                return;
            const fields = performanceForm.querySelector('fieldset');
            const values = new FormData(performanceForm);
            fields.disabled = true;
            try {
                const result = await api('/renderer/config', {
                    method: 'PUT',
                    body: JSON.stringify({ decoder_mode: values.get('decoder_mode'), output_fps: Number(values.get('output_fps')) }),
                });
                toast(result.restart_requested ? 'Display is restarting with the new settings' : 'Performance settings saved', 'success');
                const delay = result.restart_requested ? 12000 : 0;
                window.setTimeout(() => { if (location.pathname === '/renderer' && root.isConnected)
                    void rendererPage(); }, delay);
            }
            catch (error) {
                toast(errorMessage(error), 'error');
            }
            finally {
                fields.disabled = false;
            }
        });
        root.querySelector('#run-benchmark')?.addEventListener('click', async () => { const button = root.querySelector('#run-benchmark'); button.disabled = true; button.innerHTML = '<span class="spinner small"></span> Running'; try {
            const result = await api('/system/benchmark?streams=6&duration=5', { method: 'POST' });
            root.querySelector('#benchmark-result').innerHTML = `<div><h2>Benchmark result</h2><p>${escapeHtml(result.note)}</p></div><dl class="benchmark-metrics"><div><dt>Streams</dt><dd>${escapeHtml(result.streams)}</dd></div><div><dt>Average FPS</dt><dd>${escapeHtml(result.average_output_fps_per_stream)}</dd></div><div><dt>CPU</dt><dd>${escapeHtml(result.process_cpu_percent_average)}%</dd></div><div><dt>Memory delta</dt><dd>${formatBytes(Number(result.memory_delta_bytes))}</dd></div></dl>`;
            toast('Benchmark completed', 'success');
        }
        catch (error) {
            toast(errorMessage(error), 'error');
        }
        finally {
            button.disabled = false;
            button.innerHTML = `${icon('gauge')} Run benchmark`;
        } });
        root.querySelectorAll('[data-restart-slot]').forEach((button) => button.addEventListener('click', async () => { try {
            await api(`/renderer/streams/${button.dataset.restartSlot}/restart`, { method: 'POST' });
            toast('Stream restarted', 'success');
        }
        catch (error) {
            toast(errorMessage(error), 'error');
        } }));
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Renderer data unavailable', errorMessage(error));
    }
}
export async function systemPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('System', 'Hardware, operating system, diagnostics, and security posture', `<button class="button button-secondary" id="download-support">${icon('download')} Support bundle</button>`) + skeleton(6);
    try {
        const [doctor, audit, status] = await Promise.all([api('/system/doctor'), api('/system/security-audit'), api('/system/status')]);
        root.innerHTML = `${pageHeader('System', 'Hardware, operating system, diagnostics, and security posture', `<button class="button button-secondary" id="download-support">${icon('download')} Support bundle</button>`)}<div class="system-grid"><section class="panel"><div class="panel-header"><div><h2>Hardware</h2><p>Detected at runtime</p></div></div><dl class="detail-list"><div><dt>Model</dt><dd>${escapeHtml(doctor.pi_model ?? doctor.platform)}</dd></div><div><dt>Architecture</dt><dd>${escapeHtml(doctor.architecture)}</dd></div><div><dt>Kernel</dt><dd>${escapeHtml(doctor.kernel)}</dd></div><div><dt>Memory</dt><dd>${formatBytes(doctor.memory?.total_bytes ?? 0)}</dd></div><div><dt>DRM devices</dt><dd>${doctor.drm_devices?.length ?? 0}${status.renderer.backend === 'omxplayer' ? ' · not required by OMXPlayer' : ''}</dd></div><div><dt>Recommended profile</dt><dd>${escapeHtml(doctor.recommended_profile)}</dd></div></dl></section><section class="panel"><div class="panel-header"><div><h2>Current load</h2><p>Live appliance metrics</p></div></div><div class="meter-stack"><label><span>CPU</span><strong>${status.metrics.cpu_percent.toFixed(0)}%</strong><i><b style="width:${status.metrics.cpu_percent}%"></b></i></label><label><span>Memory</span><strong>${status.metrics.memory.percent.toFixed(0)}%</strong><i><b style="width:${status.metrics.memory.percent}%"></b></i></label></div><dl class="detail-list"><div><dt>Temperature</dt><dd>${status.metrics.cpu_temperature_c != null ? `${status.metrics.cpu_temperature_c.toFixed(1)}°C` : 'Unavailable'}</dd></div><div><dt>Load average</dt><dd>${status.metrics.load_average.map((value) => value.toFixed(2)).join(' · ')}</dd></div><div><dt>Boot time</dt><dd>${new Date(status.metrics.boot_time).toLocaleString()}</dd></div></dl></section><section class="panel security-panel"><div class="panel-header"><div><h2>Security audit</h2><p>Secrets, permissions, and exposure checks</p></div>${badge(audit.passed ? (audit.checks.some((check) => !check.passed) ? 'Advisories' : 'Passed') : 'Attention', audit.passed ? 'good' : 'warn')}</div><div class="audit-list">${audit.checks.map((check) => `<div><span>${icon(check.passed ? 'check' : 'warning')}</span><span><strong>${escapeHtml(check.name.replaceAll('_', ' '))}</strong><small>${escapeHtml(check.detail)}</small></span>${badge(check.passed ? 'Pass' : check.severity === 'critical' ? 'Critical' : 'Advisory', check.passed ? 'good' : check.severity === 'critical' ? 'bad' : 'warn')}</div>`).join('')}</div></section><section class="panel"><div class="panel-header"><div><h2>GStreamer</h2><p>Detected sinks and decoders</p></div></div><dl class="detail-list"><div><dt>Recommended sink</dt><dd>${escapeHtml(doctor.recommended_sink ?? 'None')}</dd></div><div><dt>Decoders</dt><dd>${escapeHtml((doctor.gstreamer?.decoders ?? []).join(', ') || 'None')}</dd></div><div><dt>Sinks</dt><dd>${escapeHtml((doctor.gstreamer?.sinks ?? []).join(', ') || 'None')}</dd></div><div><dt>Displays</dt><dd>${doctor.displays?.length ?? 0}</dd></div></dl><button class="button button-ghost button-full" id="refresh-doctor">${icon('refresh')} Refresh capabilities</button></section></div>`;
        root.querySelector('#download-support')?.addEventListener('click', () => void download('/system/support-bundle', 'mosaivue-support.zip'));
        root.querySelector('#refresh-doctor')?.addEventListener('click', async () => { try {
            await api('/system/doctor?refresh=true');
            toast('Capabilities refreshed', 'success');
            await systemPage();
        }
        catch (error) {
            toast(errorMessage(error), 'error');
        } });
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Unable to load system data', errorMessage(error));
    }
}
export async function logsPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Logs', 'Structured, credential-redacted service logs') + skeleton(8);
    const load = async () => { const since = root.querySelector('#log-since')?.value ?? '1h'; const renderer = root.querySelector('#log-renderer')?.checked ?? false; const result = await api(`/logs?since=${encodeURIComponent(since)}&renderer=${renderer}`); root.innerHTML = `${pageHeader('Logs', 'Structured, credential-redacted service logs')}<section class="panel log-panel"><div class="log-toolbar"><select class="select" id="log-since"><option value="1h" ${since === '1h' ? 'selected' : ''}>Last hour</option><option value="6h" ${since === '6h' ? 'selected' : ''}>Last 6 hours</option><option value="1d" ${since === '1d' ? 'selected' : ''}>Last day</option></select><label class="checkbox-row"><input type="checkbox" id="log-renderer" ${renderer ? 'checked' : ''}/><span>Renderer only</span></label><button class="button button-ghost" id="refresh-logs">${icon('refresh')} Refresh</button></div><div class="log-view">${result.entries.length ? result.entries.map((entry) => `<div><time>${entry.timestamp ? new Date(entry.timestamp).toLocaleTimeString() : '—'}</time><span class="log-unit">${escapeHtml((entry.unit ?? 'service').replace('.service', ''))}</span><code>${escapeHtml(entry.message)}</code></div>`).join('') : emptyState('logs', 'No log entries', 'No matching journald entries were returned.')}</div></section>`; root.querySelector('#refresh-logs')?.addEventListener('click', () => void load()); };
    try {
        await load();
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Unable to load logs', errorMessage(error));
    }
}
export async function backupPage() {
    cleanEditor();
    await renderBackup(content());
}
export async function aboutPage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('About', 'Project information, privacy commitments, and updates') + skeleton(3);
    try {
        const [status, update] = await Promise.all([api('/system/status'), api('/update/check')]);
        root.innerHTML = `${pageHeader('About', 'Project information, privacy commitments, and updates')}<section class="about-hero"><img class="brand-mark large" src="/brand/mosaivue-icon.png" alt="" /><div><h2>Mosaivue ${escapeHtml(status.version)}</h2><p>The flexibility of displaycameras without the painful configuration.</p></div></section><div class="about-grid"><section class="panel"><h2>Local-first by design</h2><p>Camera feeds, credentials, layouts, health data, and administration stay on this appliance. Mosaivue has no required cloud account, analytics, telemetry, or unrelated external API calls.</p><dl class="detail-list"><div><dt>License</dt><dd>Apache-2.0</dd></div><div><dt>API</dt><dd><a href="/api/docs" target="_blank">OpenAPI documentation</a></dd></div><div><dt>Renderer</dt><dd>${escapeHtml(status.renderer.backend ?? 'Unavailable')}</dd></div></dl></section><section class="panel"><h2>Updates</h2><p>${escapeHtml(update.message ?? (update.update_available ? `Version ${update.latest_version} is available.` : 'This installation is current.'))}</p><dl class="detail-list"><div><dt>Current</dt><dd>${escapeHtml(update.current_version)}</dd></div><div><dt>Latest</dt><dd>${escapeHtml(update.latest_version ?? 'Not configured')}</dd></div><div><dt>Automatic checks</dt><dd>${update.enabled ? 'Enabled' : 'Disabled'}</dd></div></dl><p class="form-help">Updates run through the privileged CLI helper so the database is backed up and services are restarted safely.</p></section></div>`;
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Unable to load project information', errorMessage(error));
    }
}
export async function remotePage() {
    cleanEditor();
    const root = content();
    root.innerHTML = pageHeader('Display remote', 'Fast layout and camera controls for a phone or tablet') + skeleton(4);
    try {
        const [layouts, cameras, status, profiles] = await Promise.all([api('/layouts'), api('/cameras'), api('/renderer/status'), api('/display/profiles')]);
        root.innerHTML = `<div class="remote-shell"><header><div><img class="brand-mark small" src="/brand/mosaivue-icon.png" alt="" /><span><strong>Mosaivue remote</strong><small>${escapeHtml(status.state)}${status.focused ? ' · camera focus active' : ''}</small></span></div><a href="/" data-route class="icon-button" aria-label="Back to dashboard">${icon('close')}</a></header>
      <section><h1>Layouts</h1><p class="display-notice">Apply uses the saved revision shown here and ends focus. A conflicting change requires refreshing first. Reapply reloads saved camera settings. Enabled schedules can replace a manually applied wall.</p><div class="remote-layouts">${layouts.map((layout) => {
            const output = resolveLayoutOutput(layout.revision?.data, layout.display_profile_id, profiles, status);
            const display = layoutDisplayState(layout, status, output);
            return `<button data-remote-layout="${layout.id}" data-display-state="${display.kind}" class="${display.kind === 'applied' ? 'is-active' : ''}"><span class="mini-layout" style="aspect-ratio:${output.width}/${output.height}">${(layout.revision?.data.slots ?? []).slice(0, 8).map((slot) => `<i style="left:${slot.x * 100}%;top:${slot.y * 100}%;width:${slot.width * 100}%;height:${slot.height * 100}%"></i>`).join('')}</span><strong>${escapeHtml(layout.name)}</strong><small>${escapeHtml(display.label)} · ${display.action}</small></button>`;
        }).join('')}</div></section>
      <section><div class="remote-section-head"><h1>Focus camera</h1><button class="button button-ghost" id="restore-layout" ${status.focused ? '' : 'disabled'}>Restore previous wall</button></div><p class="form-help">Restore previous wall returns to the revision used before focus. Apply a layout above to use its latest saved revision.</p><div class="remote-cameras">${cameras.filter((camera) => camera.enabled).map((camera) => `<button data-focus-camera="${camera.id}"><span>${icon('camera')}</span><strong>${escapeHtml(camera.name)}</strong><small>${escapeHtml(camera.location ?? '')}</small></button>`).join('')}</div></section></div>`;
        const run = async (button, path, body, message) => {
            button.disabled = true;
            try {
                await api(path, { method: 'POST', ...(body ? { body: JSON.stringify(body) } : {}) });
                toast(message, 'success');
                if (root.isConnected)
                    await remotePage();
            }
            catch (error) {
                toast(errorMessage(error), 'error');
                button.disabled = false;
                if (layoutRevisionConflict(error) && root.isConnected)
                    await remotePage();
            }
        };
        root.querySelectorAll('[data-remote-layout]').forEach((button) => button.addEventListener('click', () => {
            const layout = layouts.find((item) => item.id === button.dataset.remoteLayout);
            void run(button, `/layouts/${layout.id}/activate`, { expected_revision: layout.current_revision, expected_revision_id: layout.revision?.id }, 'Selected saved revision applied; check stream health for playback');
        }));
        root.querySelectorAll('[data-focus-camera]').forEach((button) => button.addEventListener('click', () => void run(button, '/renderer/focus', { camera_id: button.dataset.focusCamera, aspect_mode: 'cover' }, 'Camera focus applied')));
        const restore = root.querySelector('#restore-layout');
        restore.addEventListener('click', () => void run(restore, '/renderer/restore', undefined, 'Previous wall restored'));
    }
    catch (error) {
        root.innerHTML += emptyState('offline', 'Remote unavailable', errorMessage(error));
    }
}
//# sourceMappingURL=pages.js.map