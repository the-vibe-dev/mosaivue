# Installation

## Requirements

- Debian 12 or newer, Raspberry Pi OS 12 or newer, or Ubuntu 24.04 or newer, on ARM64 or AMD64. The legacy Raspberry Pi OS 11 ARMHF/OMXPlayer path is also supported when OMXPlayer is already installed.
- A systemd installation with `sudo`, internet access for OS and Python packages, and enough free space for multimedia packages and a staged copy of the application. The download command needs `curl`; the installer installs Python 3.11+, GStreamer, PyGObject, and its other OS dependencies.
- A connected display and an available DRM/KMS, Wayland, or X11 sink for local video. Web setup can be completed without a display, but the renderer needs a usable output to show a wall.
- For NVIDIA GPU passthrough on Ubuntu, install Ubuntu's NVIDIA driver and an Xorg display before selecting `ximagesink`. The installer supplies the X11 GStreamer plugin (`gstreamer1.0-x`) but does not install a vendor GPU driver. Confirm an active output mode with `DISPLAY=:0 xrandr --query` and inspect the physical monitor; a virtual X screen can run while no monitor receives a picture.
- Camera RTSP/RTSPS URLs and credentials for first-run setup. They are entered in the web UI and are not needed to install the software.

## Choosing a renderer on Raspberry Pi

**Use OMXPlayer on a Pi 3 or Pi 4 with a working 32-bit Raspberry Pi OS 11
(Bullseye) installation and legacy graphics.** OMXPlayer must already be
installed. The tested Pi 4 uses the firmware KMS (FKMS) driver. Both tested
walls ran seven tiles at 1920×1080 through OMXPlayer's hardware playback path.

Keep **Automatic** in first-run setup to select OMXPlayer on Pi 1–3 and Zero
when available, and on 32-bit Pi 4 with firmware KMS active. To select it
explicitly, choose **OMXPlayer** in setup or install with:

```bash
sudo ./install.sh --renderer omxplayer
```

Use **GStreamer** on a Pi running current Raspberry Pi OS with full KMS. If
you're evaluating a newer OS for an existing OMXPlayer wall, try it on a spare
card and check hardware decode with your live feeds and rotation before switching.
The local administrator setup token is in `/etc/mosaivue/setup-token`.

## Curl install

For the released **v0.1.0b2 public beta**, install download prerequisites (`curl` and `ca-certificates`) if needed, then use the versioned release on the target device:

```bash
curl -fLO https://github.com/the-vibe-dev/mosaivue/releases/download/v0.1.0b2/mosaivue-0.1.0b2-source.tar.gz
curl -fLO https://github.com/the-vibe-dev/mosaivue/releases/download/v0.1.0b2/mosaivue-0.1.0b2-source.tar.gz.sha256
sha256sum -c mosaivue-0.1.0b2-source.tar.gz.sha256
tar -xzf mosaivue-0.1.0b2-source.tar.gz
cd mosaivue-0.1.0b2
sudo bash installer/install-local.sh
```

The fixed release URLs select b2 rather than the newest release or the development build. Stop if the checksum fails. Inspect the extracted scripts before running them as root. The local installer installs dependencies and prints the setup URL and one-time administrator token. A checksum detects a mismatched download; it is not an independent signature.

## Development candidate from a local source archive

```bash
tar -xzf mosaivue-0.2.0b1-source.tar.gz
cd mosaivue-0.2.0b1
sudo ./install.sh
```

The installer detects OS, architecture, Pi model, kernel, DRM connectors, installed multimedia tools, CPU, RAM, and codec/plugin availability. It creates the `mosaivue` service account, builds a virtual environment with access to system PyGObject, installs dependencies, initializes the database/key/token, installs hardened systemd units, probes video decoders, runs a capability smoke test, and starts the services. Re-running the command stages a separate release and preserves a database and key snapshot before migration.

The decoder probe runs as the `mosaivue` service account. The installer also grants detected NVIDIA device nodes to the sandboxed renderer; DRM and V4L2 device classes and Rockchip MPP devices are covered by their service rules. For H.264, H.265, and JPEG, it enumerates installed GStreamer decoders and tests each with a short synthetic stream. A working hardware decoder is preferred for fixed tiles; a working software decoder is preferred for rotating tiles because long-running hardware decoder switching stalled on the tested ROCK Pi and NVIDIA walls. The installer saves the choices and probe results in `/var/lib/mosaivue/decoder-policy.json`; `mosaivue doctor --json` includes them. Stream health reports the decoder actually selected by GStreamer. The probe tests basic decode and device access; it cannot guarantee that every camera profile or a complete physical wall will work. If a fixed tile gets no first frame, the renderer tries a probed software decoder and persists it only after real frames arrive. A later installer re-probe retains that verified choice while it still passes, so an upgrade does not silently restore a decoder that failed the wall. Re-run the installer after changing GPU drivers or GStreamer plugins to refresh the available candidates and device rules. If no candidate passes, GStreamer retains automatic decoder selection for that codec.

For a GStreamer appliance that can sustain 15 FPS, configure the target and
explicitly retry probed hardware decoders on fixed tiles with:

```bash
sudo ./install.sh --renderer gstreamer --decoder-mode hardware --output-fps 15
```

First-run setup and **Renderer & performance** offer the same preferences.
Automatic decoding uses the probed policy and saves a software fallback once a
live fixed stream produces frames with it. Prefer hardware tries the probed
hardware decoder on fixed tiles even when the automatic policy recorded a
software fallback. Recovery in this mode is per tile, and rotation keeps its
probed decoder preference. Software mode selects software decoding for all
GStreamer tiles. The wall target defaults to 5 FPS and accepts 1–60 FPS.
Omitted installer flags preserve saved preferences. Saved preferences in
`/var/lib/mosaivue/renderer-backend.json` take precedence over the base config,
and environment overrides take precedence over both.

On Rockchip systems with an MPP decoder, KMS sink, and the required GStreamer
plugins, the installer also normalizes rotating cameras to 640×360 I420 at 15
fps. This fixed selector format prevented the mixed-resolution rotation failure
on the tested ROCK Pi 4B+. The default is intended for 16:9 camera groups. For
another aspect ratio, install with `--rotation-normalize WIDTHxHEIGHT` using
even dimensions within 160×90–1920×1080. `--rotation-normalize off` disables
normalization. `auto` is the default and retains an existing valid target on
upgrade. The installer manages
`/etc/systemd/system/mosaivue-renderer.service.d/normalize-rotation.conf`,
includes it in the pre-install snapshot, and restores it if installation fails.
Other platforms default to off. Verify the displayed camera crops after setup.

On AMD64 Debian 12+ or Ubuntu 24.04+, the release `.deb` can be installed with `sudo apt install ./mosaivue_<version>_amd64.deb`. The package uses the same installer and keeps OS package dependencies in its metadata. ARM devices use the source bootstrap above. The 32-bit Bullseye/OMXPlayer path needs that bootstrap because its OS does not provide Python 3.11 as a Debian package. On that path, the source installer fetches checksum-pinned upstream `cryptography` and `pydantic-core` ARMv7 wheels: their same-version piwheels binaries require `libssl.so.3` and glibc 2.34 respectively, which Bullseye lacks. The installer imports the web and renderer entry points and verifies an AES-GCM round trip before stopping an existing wall.

## Candidate installer changes

The b4 local installer selects the checksum-pinned Bullseye `pydantic-core` wheel for the actual standard CPython 3.11-3.15 ABI. Unsupported implementations or free-threaded variants fail preflight before services stop. This is selection support, not new ARM or interpreter qualification. The existing upstream cryptography wheel and preflight import/AES-GCM checks are retained.

After staging is renamed, editable installs repair entry-point, `.pth` and direct-URL metadata paths. Local HTTP health checks use the configured address family (IPv6 wildcard uses `::1`) and bypass HTTP proxy settings. These paths have focused software regressions; requalify privileged upgrade/rollback/reboot on the target appliance.

Settings now validate known values. Use `mosaivue config validate` with the candidate environment before service restart, and correct field-specific errors. Preserve the installed configuration, database, master key, decoder policy and service overrides together before upgrading; confirm wall output and rollback after installation.

## Bind modes

- `--bind 127.0.0.1`: local/reverse-proxy-only.
- `--bind 0.0.0.0`: LAN administration; this is the appliance default and is printed explicitly.
- Edit `/etc/mosaivue/config.json` for a specific interface address.

Restart `mosaivue-server.service` after changing bind settings.

## Headless display

The renderer does not require a desktop. A GStreamer KMS sink needs `/dev/dri/card*` and suitable `video`/`render` group access. Legacy OMXPlayer uses Raspberry Pi VideoCore HDMI overlays and `/dev/vchiq`; absence of DRM connectors is expected on that path. VLC is not needed by either supported renderer.

On a ROCK Pi 4B+ with the Rockchip MPP plugin, the installer adds access to
`/dev/mpp_service`, `/dev/rga`, and the video-owned DMA heaps. Select
`gstreamer` with the `kmssink` sink. If GDM or another desktop compositor owns
the HDMI connector, stop its display-manager service before starting the
Mosaivue renderer; a local desktop cannot share DRM master with `kmssink`.

On the tested Debian 12 arm64 image, `mppvideodec` and `kmssink` were available.
After configuring the backend, a short local H.264/KMS test can check the
renderer without camera credentials or database changes:

```bash
sudo apt-get install -y gir1.2-gst-rtsp-server-1.0
sudo systemctl stop mosaivue-renderer.service
sudo -u mosaivue /opt/mosaivue/current/.venv/bin/python \
  /opt/mosaivue/current/scripts/rockpi-smoke.py --streams 4 --seconds 15
sudo systemctl start mosaivue-renderer.service
```

The smoke test uses four local 640×360 H.264 sources, 1280×720 KMS output,
and two prepared source switches. A pass does not establish the capacity or
reliability of a particular camera network. Confirm the monitor image and
test the intended camera mix and rotation interval separately.
If a camera probes successfully in FFmpeg but GStreamer receives few frames,
try that camera profile's `stable` latency preset before changing the wall.

```bash
id mosaivue
ls -l /dev/dri
mosaivue doctor --json
```

On an NVIDIA passthrough VM whose Xorg service started before the HDMI monitor
was connected, `xrandr` may show the connector as connected without an active
mode. Assign the monitor's supported mode after hotplugging it:

```bash
DISPLAY=:0 xrandr --query
DISPLAY=:0 xrandr --fb 1920x1080 --output HDMI-0 --mode 1920x1080 --rate 60 --primary --pos 0x0
```

Use the output name and mode reported by the first command. A bare
`xrandr --auto` while every connector is disconnected can shrink the virtual
screen to 8×8. On the tested NVIDIA driver, Xorg reported the connected HDMI
output and displayed the wall even while the kernel DRM status file still
reported `disconnected`; verify the active Xorg mode and the actual monitor.

For a dedicated camera wall, disable Xorg's idle screen blanking and DPMS
timeouts in the Xorg configuration used by that display. Otherwise Xorg may
turn off HDMI after ten minutes while Mosaivue continues decoding:

```text
Section "ServerFlags"
    Option "BlankTime" "0"
    Option "StandbyTime" "0"
    Option "SuspendTime" "0"
    Option "OffTime" "0"
EndSection
```

Restart Xorg and the renderer after changing the file. `DISPLAY=:0 xset q`
should then report a zero screen-saver timeout, zero DPMS timeouts, and
`Monitor is On`.

## First run

The one-time token is printed by the installer and stored in `/etc/mosaivue/setup-token`. It is consumed after successful administrator setup. On an installed appliance the service empties the token file, while the directory remains protected from replacement by the service account. The saved administrator password is hashed with scrypt.

## Reverse proxy

HTTPS is optional on a trusted LAN but recommended elsewhere. Bind Mosaivue to localhost and proxy it through a TLS terminator. Preserve normal `Host`, `X-Forwarded-For`, and `X-Forwarded-Proto` headers. Restrict the proxy to trusted users and networks.

## Upgrade

```bash
sudo mosaivue update
```

The helper stages a versioned release and calls the same installer. Before database migration, it saves a consistent SQLite snapshot, the encryption key, and the decoder policy under `/var/backups/mosaivue-install-*` with root-only directory access. A failed migration or startup restores the database, key, config, decoder policy, previous release link, and previously running services. The previous release remains installed. To install a local archive:

```bash
sudo /opt/mosaivue/current/installer/update.sh --archive ./mosaivue-0.2.0-source.tar.gz
```

## Rollback

The update prints the retained previous release path and the pre-update snapshot under `/var/backups/mosaivue-install-*`. For a manual rollback when the database schema is still compatible, substitute both printed paths. Restore the saved rotation setting as well as the release link:

```bash
PREVIOUS_RELEASE=/opt/mosaivue/releases/0.1.0b1
SNAPSHOT=/var/backups/mosaivue-install-YYYYMMDDTHHMMSSZ-PID
sudo systemctl stop mosaivue-renderer.service mosaivue-server.service
sudo ln -sfn "$PREVIOUS_RELEASE" /opt/mosaivue/current.rollback
sudo mv -Tf /opt/mosaivue/current.rollback /opt/mosaivue/current
if sudo test -f "$SNAPSHOT/normalize-rotation.conf"; then
  sudo install -m 0644 "$SNAPSHOT/normalize-rotation.conf" /etc/systemd/system/mosaivue-renderer.service.d/normalize-rotation.conf
else
  sudo unlink /etc/systemd/system/mosaivue-renderer.service.d/normalize-rotation.conf 2>/dev/null || true
fi
sudo systemctl daemon-reload
sudo systemctl start mosaivue-renderer.service mosaivue-server.service
curl -fsS --retry 60 --retry-delay 2 --retry-connrefused http://127.0.0.1:8080/healthz
```

For a schema-changing release, restore its matching SQLite snapshot and master key together while both services are stopped before starting the older release. Keep the protected snapshot until the update has run long enough to confirm it is healthy.

## Uninstall

```bash
sudo mosaivue uninstall
```

The default removes services and application releases while preserving `/etc/mosaivue` and `/var/lib/mosaivue`. Those locations are only deleted after an explicit choice or `--purge`.

## Development build verification

The source installer uses `installer/runtime-constraints.txt` to select Python dependency versions, including the bridge client. Keep it in sync with the ARM wheel manifest. A release directory contains `runtime-installed.txt` and `media-installed.txt` for comparing installed packages across devices. OS packages come from the selected distribution repositories and can change over time.

The release workflow requires hardware evidence before publishing. It generates signed GitHub build attestations for published artifacts. For an artifact from that workflow, use `gh attestation verify FILE --repo the-vibe-dev/mosaivue`. An unsigned development archive is suitable for controlled testing only.

See [appliance recovery](appliance-recovery.md), [external controls](automation.md), and [display settings](renderer.md) before changing an existing wall.
