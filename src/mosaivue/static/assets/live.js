import { api } from './api.js';
import { escapeHtml, pageHeader } from './ui.js';
async function play(video, url, signal) {
    const media = new MediaSource();
    const objectUrl = URL.createObjectURL(media);
    const opened = new Promise((resolve, reject) => {
        media.addEventListener('sourceopen', () => resolve(), { once: true });
        signal.addEventListener('abort', () => reject(signal.reason), { once: true });
    });
    video.src = objectUrl;
    try {
        await opened;
        const response = await fetch(url, { signal });
        if (!response.ok || !response.body)
            throw new Error('Stream unavailable');
        const reader = response.body.getReader();
        let buffer;
        let init = new Uint8Array();
        const update = (action) => new Promise((resolve, reject) => {
            const events = new AbortController();
            const finish = () => { events.abort(); resolve(); };
            const fail = () => { events.abort(); reject(new Error('Playback interrupted')); };
            signal.addEventListener('abort', fail, { signal: events.signal });
            buffer.addEventListener('error', fail, { signal: events.signal });
            buffer.addEventListener('updateend', finish, { signal: events.signal });
            action();
        });
        while (!signal.aborted) {
            const chunk = await reader.read();
            if (chunk.done)
                throw new Error('Stream ended');
            let bytes = chunk.value;
            if (!buffer) {
                const joined = new Uint8Array(init.length + bytes.length);
                joined.set(init);
                joined.set(bytes, init.length);
                init = joined;
                if (init.length > 4194304)
                    throw new Error('Invalid stream header');
                const index = init.findIndex((byte, i) => byte === 97 && init[i + 1] === 118 && init[i + 2] === 99 && init[i + 3] === 67);
                if (index < 0 || init.length < index + 8)
                    continue;
                const codec = Array.from(init.slice(index + 5, index + 8), b => b.toString(16).padStart(2, '0')).join('');
                buffer = media.addSourceBuffer(`video/mp4; codecs="avc1.${codec}"`);
                bytes = init;
                init = new Uint8Array();
            }
            await update(() => buffer.appendBuffer(bytes.slice()));
            if (video.buffered.length) {
                const end = video.buffered.end(video.buffered.length - 1);
                if (video.currentTime < video.buffered.start(0) || end - video.currentTime > 5)
                    video.currentTime = Math.max(0, end - 1);
                if (video.currentTime > 12 && video.buffered.start(0) < video.currentTime - 10) {
                    await update(() => buffer.remove(0, video.currentTime - 6));
                }
            }
        }
    }
    finally {
        URL.revokeObjectURL(objectUrl);
        video.removeAttribute('src');
        video.load();
    }
}
export async function renderLive(root) {
    root.innerHTML = pageHeader('Live view', 'Browser camera wall');
    const [layouts, cameras, status, limits] = await Promise.all([
        api('/layouts'), api('/cameras'), api('/renderer/status'),
        api('/live'),
    ]);
    if (!root.isConnected)
        return;
    if (!limits.enabled || !layouts.length) {
        root.append(limits.enabled ? 'Create a layout to start viewing.' : 'Web viewing is disabled on this appliance.');
        return;
    }
    const select = document.createElement('select');
    select.className = 'select';
    select.setAttribute('aria-label', 'Live layout');
    layouts.forEach(layout => select.add(new Option(layout.name, layout.id, false, layout.id === status.active_layout_id)));
    const wall = document.createElement('div');
    wall.className = 'live-wall';
    const compact = document.createElement('input');
    compact.type = 'checkbox';
    const label = document.createElement('label');
    label.className = 'checkbox-row';
    label.append(compact, 'Hide offline tiles and reflow active wall');
    root.append(select, label, wall);
    let focused = null;
    const tiles = new Map();
    let stills = Promise.resolve();
    function clear() {
        for (const tile of tiles.values())
            tile.controller.abort();
        tiles.clear();
        wall.replaceChildren();
    }
    function draw() {
        if (document.hidden) {
            clear();
            return;
        }
        const keep = new Set();
        const layout = layouts[select.selectedIndex];
        const data = layout.revision?.data;
        if (!data) {
            clear();
            return;
        }
        wall.style.aspectRatio = `${data.output_width || status.output?.width || 1920} / ${data.output_height || status.output?.height || 1080}`;
        let remaining = limits.limit;
        const reflow = compact.checked && layout.id === status.active_layout_id && !focused;
        const visible = data.slots.filter(s => s.enabled && (!reflow || status.streams[s.id]?.state === 'LIVE'));
        const columns = Math.ceil(Math.sqrt(visible.length));
        const rows = Math.ceil(visible.length / Math.max(1, columns));
        for (const [i, slot] of visible.entries()) {
            if (!slot.enabled || (focused && focused !== slot.id))
                continue;
            const id = slot.type === 'rotation' && status.active_layout_id === layout.id
                ? status.streams[slot.id]?.camera_id : slot.selected_camera_id || slot.camera_id;
            const camera = cameras.find(c => c.id === id && c.enabled);
            const profile = camera && chooseProfile(camera, slot, Boolean(focused));
            const motion = profile && remaining > 0 && 'MediaSource' in window && !/265|hevc|jpeg/i.test(profile.codec || '');
            if (motion)
                remaining--;
            const key = JSON.stringify([layout.id, focused, id, profile?.id, motion]);
            const position = reflow ? { left: (i % columns) * 100 / columns + '%', top: Math.floor(i / columns) * 100 / rows + '%', width: 100 / columns + '%', height: 100 / rows + '%' }
                : { left: slot.x * 100 + '%', top: slot.y * 100 + '%', width: slot.width * 100 + '%', height: slot.height * 100 + '%', zIndex: String(slot.z_index) };
            keep.add(slot.id);
            const existing = tiles.get(slot.id);
            if (existing?.key === key) {
                if (!focused)
                    Object.assign(existing.button.style, position);
                continue;
            }
            existing?.controller.abort();
            existing?.button.remove();
            const controller = new AbortController();
            const signal = controller.signal;
            const button = document.createElement('button');
            tiles.set(slot.id, { key, button, controller });
            button.className = 'live-tile';
            if (!focused)
                Object.assign(button.style, position);
            wall.append(button);
            if (!camera) {
                button.textContent = slot.name + ' · Offline';
                button.disabled = true;
                continue;
            }
            if (!profile)
                continue;
            button.innerHTML = `<video muted autoplay playsinline></video><span>${escapeHtml(slot.label || camera.name)} · <b>Loading</b></span>`;
            const video = button.querySelector('video');
            video.muted = true;
            video.style.objectFit = slot.aspect_mode === 'stretch' ? 'fill' : slot.aspect_mode === 'cover' ? 'cover' : 'contain';
            const label = button.querySelector('b');
            button.onclick = () => { focused = focused ? null : slot.id; draw(); };
            const path = encodeURIComponent(camera.id);
            const profileId = encodeURIComponent(profile.id);
            let timer = 0;
            let failures = 0;
            signal.addEventListener('abort', () => {
                window.clearTimeout(timer);
                if (video.poster)
                    URL.revokeObjectURL(video.poster);
            }, { once: true });
            const snapshot = () => {
                stills = stills.then(async () => {
                    if (signal.aborted)
                        return;
                    try {
                        const blob = await api(`/cameras/${path}/preview?width=640&stream_profile_id=${profileId}`, { signal });
                        if (signal.aborted)
                            return;
                        if (video.poster)
                            URL.revokeObjectURL(video.poster);
                        video.poster = URL.createObjectURL(blob);
                        label.textContent = 'Snapshot · ' + new Date().toLocaleTimeString();
                    }
                    catch {
                        label.textContent = 'Offline · retrying';
                    }
                    if (!signal.aborted)
                        timer = window.setTimeout(motion ? connect : snapshot, motion ? Math.min(60000, 5000 * 2 ** failures) : 30000);
                });
            };
            const connect = () => {
                if (signal.aborted)
                    return;
                const worker = new AbortController();
                const stop = () => worker.abort();
                signal.addEventListener('abort', stop, { once: true });
                let last = -1;
                let progress = performance.now();
                const watch = window.setInterval(() => {
                    if (video.currentTime > last) {
                        progress = performance.now();
                        last = video.currentTime;
                    }
                    if (performance.now() - progress > 18000)
                        worker.abort();
                }, 3000);
                video.onplaying = () => { failures = 0; label.textContent = 'Live'; };
                void play(video, `/api/v1/live/${path}?profile_id=${profileId}`, worker.signal)
                    .catch(stop)
                    .finally(() => {
                    window.clearInterval(watch);
                    signal.removeEventListener('abort', stop);
                    if (!signal.aborted) {
                        failures++;
                        snapshot();
                    }
                });
            };
            if (motion)
                connect();
            else
                snapshot();
        }
        for (const [slot, tile] of tiles) {
            if (keep.has(slot))
                continue;
            tile.controller.abort();
            tile.button.remove();
            tiles.delete(slot);
        }
    }
    const lifetime = new AbortController();
    window.addEventListener('mosaivue:streams', (event) => {
        const update = event.detail;
        if (update.focused || update.state === 'UNAVAILABLE')
            return;
        status.active_layout_id = update.active_layout_id;
        status.streams = update.streams;
        draw();
    }, { signal: lifetime.signal });
    const refreshLimits = window.setInterval(async () => {
        if (document.hidden)
            return;
        try {
            const next = await api('/live', { signal: lifetime.signal });
            if (!next.enabled) {
                clear();
                return;
            }
            if (limits.limit !== next.limit || !tiles.size) {
                limits.limit = next.limit;
                draw();
            }
        }
        catch { /* Existing playback rechecks its own session. */ }
    }, 10000);
    lifetime.signal.addEventListener('abort', () => window.clearInterval(refreshLimits));
    compact.onchange = draw;
    select.onchange = () => { focused = null; draw(); };
    document.addEventListener('visibilitychange', draw, { signal: lifetime.signal });
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape' && focused) {
            focused = null;
            draw();
        }
    }, { signal: lifetime.signal });
    const observer = new MutationObserver(() => {
        if (!wall.isConnected) {
            observer.disconnect();
            clear();
            lifetime.abort();
        }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    draw();
}
function chooseProfile(camera, slot, focused) {
    const profiles = [...camera.stream_profiles].sort((a, b) => (a.width || 0) - (b.width || 0));
    return profiles.find(p => p.id === slot.stream_profile_id) || (focused ? profiles.at(-1) : profiles[0]);
}
//# sourceMappingURL=live.js.map