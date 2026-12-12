# Live view and automation

These features are in the development tree. Before upgrading an existing appliance, keep an encrypted configuration backup and a protected copy of its database, settings and matching master key. The installer applies migrations 0003 and 0004. For a source checkout, stop the services and run `alembic upgrade head` with the existing installation paths and key before restarting. Restore the matching pre-upgrade snapshot when rolling back to an older release.

## Watch a layout

Open **Live view** and select a saved layout. Click a tile to focus it in the browser. Click again or press Escape to return. These controls leave HDMI playback alone. The grid uses saved geometry and follows camera changes for rotation slots when that layout is active on the renderer. An unapplied draft may differ from the physical wall.

The server uses its system Python, GStreamer GI bindings, H.264 depayloader, parser and fragmented MP4 muxer. The browser must support Media Source Extensions and the camera's H.264 profile. Video is remuxed without audio or transcoding. No relay service is required. Disable `web_preview_enabled` to block new live and snapshot requests.

The wall uses an explicitly assigned profile when available. Otherwise it prefers a smaller stream in the grid and a larger stream in focus. The initial per-server-process limits are one source on Pi 3, two on other Raspberry Pis and four elsewhere. Viewers share matching live feeds. Unused feeds expire after 15 seconds or yield to new sources. Browser viewing can open additional upstream camera connections alongside HDMI. The server reduces the limits under sustained load or low memory, and increases capacity gradually after healthy samples. These checks use CPU, available memory and renderer state. They do not measure free hardware decoder slots.

A **Snapshot** is a single still image. It can appear when the stream budget is occupied, the codec is unsupported or playback fails. An interrupted feed retries automatically with increasing delays up to one minute. Other stills refresh about every 30 seconds, subject to the shared preview queue. Check the timestamp before relying on a snapshot. Enable the reflow checkbox to hide offline tiles on the active browser layout. Hidden tabs stop playback.

## Cycle layouts on HDMI

Open **Playlists**, add layouts in order, set a dwell time of 5 seconds to 24 hours, choose whether to repeat and save. Start playback and use Previous, Pause, Resume, Next or Stop. A schedule or temporary focus takes priority. A failed automatic change is retried after 15 seconds. Stop before deleting a playing playlist. The saved sequence persists across a restart. The renderer restores the position and pause state after a restart. Applying another layout manually ends the playlist.

## Share the wall

An administrator can create and disable local accounts, change another account’s role, or reset its password under **Access**. Editing an account signs it out. A viewer can watch all enabled cameras. An operator can also use the HDMI remote. Administrators control configuration and accounts. A disabled account loses its sessions. Use an individual account for each person.

For a local automation client, create an integration key under **Access**, choose a lifetime and copy the displayed key once. Status keys can read aggregate state. Control keys can also focus a camera and restore the wall. Store keys in the client's secret store. Use HTTPS through a trusted reverse proxy for access outside a trusted network.

| Method | Path | Request or response |
| --- | --- | --- |
| GET | `/api/v1/integrations/status` | Returns state, layout_id, focused, live and total |
| POST | `/api/v1/integrations/focus` | Send JSON with camera_id and optional stream_profile_id, aspect_mode and duration_seconds |
| POST | `/api/v1/integrations/restore` | Returns the display to its layout |

Supply the key as an HTTP bearer token on these endpoints. Revoke a key under **Access** when retiring a client. An automation can compare `live` and `total` to report missing cameras, or use timed focus for a doorbell event. The API does not record footage.

## Check operation

`/healthz` indicates HTTP availability. `/readyz` checks the renderer and requires at least one live feed when streams are expected. For an authenticated history of stream states and counters, request `/api/v1/health/history`. It holds up to 720 samples at five-second intervals and resets when the web service restarts. **Activity** shows recent samples, layout acceptance, and the most recent 200 recorded actions and playback transitions. Persistent activity is trimmed to 2,000 records every 50 inserts. Browser alerts appear when camera or renderer availability changes.

Use **Backup → Check without importing** on a JSON export to exercise merge or replacement inside a rolled-back transaction. New sanitized exports omit all source URLs. A merge retains matching local sources. Replacing from a sanitized file leaves new cameras disabled until their URLs and any credentials are re-entered. Use the encrypted backup for a portable configuration that includes camera sources.
