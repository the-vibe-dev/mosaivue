# Performance and qualification

Mosaivue has no universal camera-count guarantee. Decoder availability and load depend on the board, OS, codec, source dimensions/FPS/bitrate, output, sink, rotations and browser preview activity. The **0.1.0b4 review candidate** has software regression coverage; its changed runtime paths require hardware qualification.

## GStreamer compositor frame rate

Set **GStreamer wall FPS** in first-run setup or **Renderer & performance**.
The installer accepts the same value through `--output-fps`.

| Value | Behavior |
|---|---|
| Unset | Use the **5 FPS** default. |
| Integer **1–60** | Request that compositor output rate. |
| Other value | Reject it with a configuration error. |

This is distinct from camera capture FPS, source bitrate and the HDMI monitor's refresh rate. Selecting 30 FPS is a request, not evidence that a particular Pi/GPU can sustain 30 decoded/composed frames per second. OMXPlayer output is not controlled by this GStreamer setting.

For a temporary systemd-managed test, `MOSAIVUE_OUTPUT_FPS` overrides the
saved wall frame rate. Open a renderer override:

```bash
sudo systemctl edit mosaivue-renderer.service
```

An example override is:

```ini
[Service]
Environment="MOSAIVUE_OUTPUT_FPS=15"
```

Then reload and restart during a suitable interruption window:

```bash
sudo systemctl daemon-reload
sudo systemctl restart mosaivue-renderer.service
sudo -u mosaivue mosaivue renderer status --json
```

Inspect GStreamer status `output.fps` and measure actual playback and resource
use. Remove the environment assignment when the test is complete to resume
using the saved value. Preserve custom service overrides separately when
backing up the appliance.

## Source profiles and resource use

Provide lower-resolution substreams so small tiles need not decode full-resolution sources. Automatic selection uses profile metadata; it does not transcode cameras or guarantee codec support. Focus and rotation can change which sources/decoders are active. Preloading adds work beyond the visible tiles.

The stored `profile` label (`balanced`, `performance`, `quality`, `low-latency` or `custom`) is not evidence that a complete tuning preset has been applied. Verify actual source selection, decoder, sink, latency setting and compositor rate. Optimization recommendations are advisory.

JPEG previews use a separate capture path and can add decoder/CPU load. The API now shares a bounded work pool between preview capture and stream tests: one active job by default, eight queued distinct jobs, and a two-second queue timeout. Identical in-flight requests share work. Successful JPEGs are cached internally for two seconds, with limits of 64 entries and 8 MiB; browser responses remain `no-store`. Busy requests return HTTP 503 with `Retry-After: 2`.

`preview_concurrency` accepts 1-4 and `preview_cache_ttl_seconds` accepts 0-30 (zero disables caching), with equivalent `MOSAIVUE_PREVIEW_CONCURRENCY` and `MOSAIVUE_PREVIEW_CACHE_TTL_SECONDS` environment settings. Restart the API after changing them. These are per-process limits for the standard single-process server, not a shared limit across custom multiple-worker deployments, the HDMI renderer or CLI commands. Qualify simultaneous preview activity on the target board before raising concurrency. Cancellation of an HTTP request does not release a decoder slot while its capture continues.

## Synthetic benchmark

```bash
sudo -u mosaivue mosaivue benchmark --streams 6 --width 1920 --height 1080 --duration 30 --json
```

The benchmark composes generated video sources and reports the available process/frame measurements. It measures a synthetic pipeline without camera authentication, RTSP networking, camera codecs or the full recovery workload. Its result does not establish that the same number of real cameras will run reliably, or that the configured wall frame rate is sustained.

## Camera and hardware acceptance record

Record the exact board, RAM, OS image, kernel/firmware, GStreamer/OMX version, decoder elements, output connector/resolution/refresh, sink and compositor rate. For each stream, include codec, dimensions, FPS, bitrate, profile, transport and latency preset.

Measure CPU, memory, temperature, advancing decoded frames, delivered FPS/drops where observable, decoded first-frame time, reconnect time, source replacement/rotation latency and fixed-tile continuity. **Test stream** reports discovery response time; its unmeasured first-frame field is null. Do not substitute a process-running or LIVE status for observed frame advancement.

Qualification should include cold boot, mixed aspect ratios, small/edge tiles, two independent rotation slots sharing a group, Skip/Hold failures, camera and network loss/recovery, HDMI changes, focus/timed restore and schedules across midnight. Reapply a layout after changing camera/group configuration before assessing the result. See the [hardware test plan](hardware-test-plan.md).

A 24-hour initial run followed by a longer 72-hour candidate soak is a proposed acceptance target, not a completed result. Preserve resource trends, interruptions and exact configuration with the findings.

## Historical evidence and candidate limits

Earlier site results for Pi 3B+/OMXPlayer, ROCK Pi 4B+/GStreamer and Ubuntu are described in the [beta notes](beta-release.md). They remain evidence for those earlier builds and source mixes. This review did not run the new candidate on a physical Pi, ROCK Pi, GPU display or live private camera; Pi 4/5 output and broader stream mixes remain unqualified.

[Build verification](../BUILD-VERIFICATION.md) separates software checks from browser, installer and hardware acceptance. Detailed review history, including earlier Pi observations, is retained locally under the Git-ignored `.private-reviews/` directory.

## Optional 720p GStreamer wall for Pi 4

On a Pi 4 with a 16×9 display and a KMS plane that supports scaling, the renderer can build a 1280×720 wall and let the display hardware scale it to the HDMI mode. The layout keeps its saved coordinates. This reduces detail in exchange for smoother movement. It also applies to fullscreen focus. Keep this option off for portrait displays and other aspect ratios.

Select GStreamer, software decoding and 15 output fps in the renderer settings. Use the kmssink output. Run `sudo systemctl edit mosaivue-renderer` and add the following lines.

```ini
[Service]
Environment=MOSAIVUE_KMS_720P=1
```

Restart the renderer with `sudo systemctl restart mosaivue-renderer`. The option selects I420 or NV12 if supported, then falls back to RGB. On TCP feeds using the low latency profile it raises the jitter buffer from 120 to 500 ms and disables dropping packets on buffer overflow. This can add delay. Use the original configuration if latency, colors or scaling get worse. Remove just the environment setting, reload systemd and restart the renderer to undo the mode.

Check `renderer.output.sink_fps_5s` in `mosaivue status --json` after startup settles. It counts buffers reaching the display sink per second over five seconds. Verify the physical picture separately. Decode rates are per camera and can exceed or fall below the wall rate.

A Bullseye Pi 4B with seven H.264 streams sustained about 15 fps in a short trial using this mode. The same device had only 8 MiB of contiguous video buffer memory before tuning. Check `grep Cma /proc/meminfo` and boot messages for failed reservations. On this specific 8 GB board using FKMS and a 512 MiB firmware allocation, changing the existing overlay to `dtoverlay=vc4-fkms-v3d,cma-256` restored 256 MiB of contiguous memory after reboot. Back up the boot configuration and check the installed overlay documentation before changing a different board. The renderer does not modify boot settings.

A successful single-stream hardware probe does not establish multistream capacity. The tested GStreamer OpenMAX decoder stalled under load. The standalone OMXPlayer backend remains a separate option on supported legacy installations.
