# Renderer

## Selected backend

The primary implementation is GStreamer through PyGObject. GStreamer was selected because it provides RTSP source management, RTP depayloading, decoder selection, queues, scaling, composition, and multiple Linux output sinks inside one managed native pipeline. Compositor pads directly expose position, size, alpha, and z-order, which maps to Mosaivue's normalized slot model.

On older Raspberry Pi images with OMXPlayer, Mosaivue can use the hardware overlay
backend instead. It runs one OMXPlayer process per slot and is selected by
`"renderer_backend": "omxplayer"` in `/etc/mosaivue/config.json`. `auto` prefers
OMXPlayer on Pi 1, 2, 3, and Zero when it is installed; other systems use
GStreamer. Changes to a slot's position or camera restart only that player.
OMXPlayer supports manual crop with known source dimensions, optional labels and a separate camera capture for snapshots. Opacity is supported by restarting the affected player. `contain` maps to letterbox, `cover` to fill/crop, and `stretch` to
distorted fill. `native` uses letterbox because OMXPlayer has no original-pixel
mode in a fixed tile. It uses the HDMI mode already configured on the Pi.
For a rotation switch, the next OMXPlayer can start offscreen and below the
current camera's overlay. Once playback is confirmed, Mosaivue positions and
raises the new overlay, then stops the old player. This uses at most one extra
decoder. If preparation fails, the current camera remains visible.

The first-run setup and the Dashboard and Renderer pages offer the available
backends. Their choice is stored in `/var/lib/mosaivue/renderer-backend.json`,
which overrides `/etc/mosaivue/config.json`; `MOSAIVUE_RENDERER_BACKEND` has final
priority. A choice made in the web interface restarts only the renderer service.

## Capability contract and runtime supervision

Backend listings distinguish detected availability from individual features. GStreamer supports labels, manual crop, opacity and layer order. OMXPlayer supports opacity, layer order, crop with known source dimensions and optional labels. Hardware qualification is tracked separately. Display profile assignments currently control render dimensions. Physical output settings below are managed at boot.

Manual Previous/Next explicitly prepares the requested camera when preconnection is enabled, then waits up to eight seconds after preparation for readiness. A timeout retains the current source and cursor. Preparation itself can take additional time. Whole-layout acceptance still does not certify decoded frames or physical HDMI output.

Temporary schedule database errors retry at the next normal 30-second poll; rotation configuration-read errors retry after five seconds. Unexpected termination of an essential RPC or scheduler task causes orderly daemon failure so systemd can recover it. OMXPlayer recovery isolates per-tile spawn failures and applies exponential retry deadlines capped at 60 seconds; the existing three-second monitor poll determines the actual retry cadence. Playback-state confirmation is not proof that pixels are advancing. RPC mutations receive a 60-second response budget while connection/status defaults remain ten seconds.

## Pipeline topology

Conceptually:

```text
rtspsrc → depay/parser/decoder → queue → convert/scale/crop → selector ┐
placeholder source ────────────────────────────────────────────────────┤
                                                                      ├→ compositor → output sink
(other independent stream branches) ──────────────────────────────────┘
```

Each slot is represented by an independent branch. The compositor and output sink are shared. A failed source can switch to its placeholder, reconnect, and return without rebuilding unrelated branches.
Input selectors do not synchronize inactive pads to the active stream. This
lets standby RTSP decoders keep consuming frames when the displayed source's
clock pauses; source queues drop old buffers when downstream is slower.
Selector input pads return `OK` while inactive so that a camera does not
receive a `NOT_LINKED` flow result merely because another camera is visible.
Fixed and rotating slots both select only the video track before RTSP setup.
The first layout is linked before the pipeline enters `PLAYING`. This is
required for reliable startup with `kmssink` on the tested ROCK Pi 4B+.
At installation, Mosaivue probes the installed H.264, H.265, and JPEG decoders
as the service account and saves its per-codec choices in
`/var/lib/mosaivue/decoder-policy.json`. Fixed tiles prefer a working hardware
decoder. Rotating tiles prefer a working software decoder; this avoided the
long-running rotation stalls observed with Rockchip MPP and NVIDIA hardware
decode on the tested walls. GStreamer is instructed to use the saved decoder,
and each stream reports the decoder it actually loaded. A software rotation
decoder can increase CPU use. `MOSAIVUE_ROTATION_SOFTWARE_DECODE=1` remains an
emergency override if an older installation has no saved policy. A new install
selects software rotation automatically when its probe passes.

The decoder probe uses a short synthetic stream; passing it does not prove a
full physical wall works with that decoder. If a fixed GStreamer tile receives
no first frame after 20 seconds, the renderer retries that slot with a locally
probed software decoder where one exists. Once real frames arrive, it saves
that working fixed-decoder choice. A later installer re-probe retains the
verified software choice if it still passes, instead of silently switching
back to hardware. Camera/network failures can also cause first-frame delays,
so review per-slot status and CPU load after a fallback.

## Sink selection

`auto` evaluates the Pi model and installed players before GStreamer plugins.
GStreamer sink candidates include KMS/DRM, GL, Wayland, X11, and framebuffer.
`mosaivue doctor` records available elements rather than assuming they exist.
At startup, Mosaivue opens the selected GStreamer sink and queries the formats
it accepts for the wall's current size and frame rate. It prefers RGB when the
sink supports it, so color conversion happens before the display driver. When
the sink lacks a compatible RGB format or leaves its capabilities unspecified,
GStreamer negotiates the format. Renderer status reports the negotiated
`output_caps`. OMXPlayer manages output through its own display backend.
For `kmssink`, Mosaivue requests its fullscreen output plane so the completed
compositor canvas fills the active connector mode. This was measured on the
ROCK Pi 4B+: the default centered a 1920×1080 wall inside a 1920×810 plane,
while `fullscreen=true` produced a 1920×1080 plane and survived a reboot.
Disabling `force-aspect-ratio` made the plane disappear on that driver and is
not used. Confirm the actual KMS plane and visible monitor after installation;
LIVE camera states alone do not establish physical output.

Explicit configuration:

```json
{
  "renderer_backend": "gstreamer",
  "renderer_sink": "kmssink"
}
```

## Health and recovery

States are `CONNECTING`, `LIVE`, `DEGRADED`, `STALLED`, `RECONNECTING`, `OFFLINE`, and `DISABLED`.

The backend watches bus errors, decoded buffers, and last-frame time. Recovery escalates from source reconnect to branch recreation; full pipeline restart is a last resort. Backoff grows exponentially and resets after recovery.

Health reports `restart_count` for recovery or manual restarts and `switch_count`
for planned camera changes. These counters begin at zero when the renderer
service starts. OMXPlayer logs whether an automatic restart followed a player
exit or 30 seconds without confirmed playback.
After two missed scheduled cuts, a rotating tile reports `DEGRADED` even if
its currently displayed camera still decodes. The detail names the missed
changes; a successful cut clears it.

## Latency presets

- `ultra-low`: smallest queue/jitter allowance and aggressive dropping.
- `low`: reliable LAN viewing default.
- `normal`: more jitter tolerance.
- `stable`: larger buffering for unreliable links.

Transport is `auto`, `tcp`, or `udp`; TCP is the default for generic surveillance cameras because it avoids visible RTP loss on typical LANs, while users can override it.

## Rotation

The controller replaces only the assigned rotation slot. Fixed slots retain
their branches. OMXPlayer `preconnect=next` prepares one next sequential or
reverse camera during the interval; `off` prepares it at switch time. Random
and weighted groups prepare at switch time because their next camera is not
predictable.

GStreamer also honors `preconnect=next`. It waits for a decoded frame before
activating the prepared selector pad. In a two-camera group, both source
branches stay connected and the selector alternates between them, so a cut
does not tear down the previous decoder. This uses one extra decoder for that
rotation slot. If the candidate has not produced a recent frame, the current
camera stays selected and the controller retries at the next interval.
When the active branch fails, the GStreamer bus asks the controller to select
the warm alternate. RTSP teardown in the bus callback can block the shared
video loop, so a rotation branch is kept in place if its alternate is not yet
ready; the controller retries when fresh frames arrive.
Failed prepared and fixed sources reset on a GStreamer worker thread. Their
existing selector branches remain in the pipeline while RTSP reconnects, so
the other tiles continue to render. A rotation candidate is never selected
until it has produced a recent decoded frame.
If a source reset blocks or remains without frames, the renderer opens a new
source branch and ignores late messages from the retired branch. It stops the
old source and queue on a worker thread, then releases their selector pad and
removes them from the pipeline. At most two branches may be pending retirement
per slot; recovery retries once they have been released.
If both pending retirements remain blocked, the renderer keeps other live tiles
visible. After two minutes of blocked teardown, a still-stalled rotation tile
can trigger a whole-renderer restart even if sporadic frames arrive. A longer
cooldown limits repeated wall interruptions.
If repeated RTSP `not-negotiated` errors keep a rotation tile unhealthy for two
minutes, the same longer-cooldown restart applies even when sporadic frames
keep resetting its no-frame timer. A quiet minute resets the error streak.
For a mixed-resolution rotation group, `MOSAIVUE_ROTATION_NORMALIZE=640x360`
converts each decoded rotation branch to 640×360 I420 at 15 fps before the
input selector. This avoids changing the selector's raw caps at each cut. Set
the dimensions to the lower-resolution camera's native aspect ratio when all
group members share that ratio; a different target aspect can alter the
appearance of `cover` and `contain`. The installer selects 640×360 on Rockchip
systems with an MPP decoder, KMS sink, and normalization plugins. Existing
installer targets are retained on upgrade. On other GStreamer systems,
including Ubuntu, enable it with `--rotation-normalize WIDTHxHEIGHT` and match
the target to the camera group's aspect ratio. Use `--rotation-normalize off`
to disable it. Renderer status reports the target and actual branch caps.
On a negotiation error, the renderer logs those caps at most once per minute.
Stream error logs include the camera ID, active or standby role, GStreamer
error code, and any recognized RTSP function and result. Identical errors are
summarized at most once every 30 seconds without including camera URLs.
The black placeholder has its own source branch. Its negotiation messages are
ignored by camera recovery, since a placeholder error does not establish that
the RTSP camera failed.
If both rotation sources stop producing frames, the slot reports STALLED. The
renderer selects the live placeholder so its input selector continues advancing
while the prepared source reconnects. It gives the prepared source fifteen
seconds to recover. Per-tile recovery continues during a camera outage.
Persistent negotiation failures or blocked local teardown use the separate
renderer restart safeguards described above. The compositor ignores pads that have
not yet produced a buffer and reserves latency for RTSP inputs added later.
On ROCK Pi, `scripts/rockpi-smoke.py --streams 2 --seconds 15 --sink fakesink --recovery`
exercises both recovery paths with local test streams while the normal HDMI
wall stays running.

RTSPS streams use the system TLS trust database by default. For a camera server
with a private certificate authority, set `rtsp_tls_ca_file` in
`/etc/mosaivue/config.json` to an absolute path containing PEM-encoded trusted
certificate anchors readable by the `mosaivue` service account. GStreamer then
uses that CA file for RTSPS sources while retaining certificate validation.
The file supplies the trust anchors for all GStreamer RTSPS sources on that
appliance, so include every required camera-server authority in it.
The RTSPS URL hostname must match the certificate's name. Restart the renderer
after changing the CA file or this setting.

## Native backend decision

A custom FFmpeg/DRM/DMA-BUF renderer is not included because this environment cannot prove that the GStreamer implementation fails the functional or performance requirements. The abstraction preserves that option. A native component should be added only with benchmark evidence and must use current APIs.

## b5 decoder-policy persistence

Verified fixed-source software choices are merged under a short, stable advisory lock and written through unique atomic temporary files. Reprobes run outside the lock and retain the exact verified decoder only if it still passes. Failed persistence retries after a delay on a later real frame; stale callbacks from replaced sources are ignored. A first-frame fallback requires an observed codec and a software decoder that passed the local probe. The installer retains the previous policy if the probe command fails.

The supplied KMS fullscreen/aspect-preservation behavior is unchanged. These are software-tested changes awaiting candidate appliance acceptance. Earlier b4 physical observations do not automatically qualify b5. Use `scripts/overnight-sample.py` with `scripts/analyze-soak.py` to inspect a labeled run; detailed b4 observations are retained locally outside Git.

## Layout acceptance in 0.2.0b1

The controller records an operation ID, expected and confirmed counts, state and timeout. After submitting an interactive change, it waits up to 35 seconds for playback on every enabled, resolved tile. GStreamer requires a recent decoded frame. OMXPlayer can report playback without exposing a frame counter. When the player exposes a changing position, 30 seconds without further movement triggers recovery. Some firmware reports no usable position.

A timeout or a changed configuration during acceptance causes an attempt to restore the previous in-memory streams and output dimensions. The operation status distinguishes a rejected change from failed restoration. Check **Activity** and the renderer status API for the most recent result. The wall also reports pending changes when camera or group settings differ from the last application. A cold start uses the last applied revision and keeps retrying unavailable cameras.

## Optional display features

- Set `MOSAIVUE_OFFLINE_REFLOW=1` in a renderer service override to enable GStreamer reflow. When a slot has been unavailable for over 20 seconds the remaining live sources use a temporary grid. Recovered tiles return to the saved geometry. The default retains placeholders.
- For OMXPlayer, enter the true profile width and height before using **Crop edges**. The four settings are percentages of the original frame. Snapshot capture uses a separate camera connection and does not capture the physical display.
- Legacy HDMI labels require the optional raspidmx `pngview` binary in the service path and `MOSAIVUE_OMX_LABELS=1`. The installer supplies Pillow and a font. One transparent label image covers the wall. Test the overlay on the actual firmware before enabling it permanently.
- For synchronized rotations, give groups the same sync name and interval. They share scheduled switch times. Decoder readiness can still affect the visible cut.

## X11 connector settings

On a dedicated X11 appliance, give the renderer's service account access to its X screen. Set the renderer service's `DISPLAY` and, where needed, `XAUTHORITY`. Use the connector names from `xrandr --query` for that screen. Put a file like the following at `/etc/mosaivue/outputs.json`.

```json
{
  "primary": "HDMI-1",
  "mirrors": ["HDMI-2"],
  "mode": "1920x1080",
  "refresh": 60,
  "rotation": 0,
  "prevent_blanking": true
}
```

Choose a mode shared by the selected outputs. Rotation accepts 0, 90, 180 or 270 degrees. For a single output, leave mirrors empty. At startup the renderer tests the requested arrangement with xrandr, applies it, sets the canvas dimensions and asks X11 to disable blanking when requested. Disconnected mirrors are skipped. An invalid configuration falls back to detected output. This feature applies to X11 with automatic sink selection or ximagesink. KMS and OMXPlayer continue to use the display configuration supplied by the OS.

### Different layouts on separate screens

Use a separate X screen or server for each independent HDMI output. A second instance reads the same camera registry and the latest saved revision of its assigned layout. It uses a separate renderer socket. Schedules and the playlist cursor remain on the main wall.

For an additional screen named `side`, create `/etc/mosaivue/output-side.env` and set the layout ID from the layouts API.

```text
DISPLAY=:0.1
MOSAIVUE_OUTPUT_LAYOUT=REPLACE_WITH_LAYOUT_ID
```

Optionally create `/etc/mosaivue/output-side.json` using the same connector format. The screen must already exist. An extended desktop with two connectors on one X screen needs separate X screen configuration before it can display independent walls this way.

```bash
sudo systemctl enable --now mosaivue-output@side.service
sudo -u mosaivue env MOSAIVUE_RENDERER_SOCKET=/run/mosaivue-output-side/renderer.sock mosaivue status --json
```

Restart the side instance after saving changes to its layout. Stop additional instances for offline backup and check their status after upgrades. Each instance decodes its own streams. Plan CPU, memory and camera connection limits accordingly.
