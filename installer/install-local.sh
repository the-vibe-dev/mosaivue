#!/usr/bin/env bash
set -Eeuo pipefail
SOURCE_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=installer/lib.sh
. "$SOURCE_ROOT/installer/lib.sh"

PREFIX=/opt/mosaivue
NO_START=0
DEV=0
NON_INTERACTIVE=0
BIND_ADDRESS=0.0.0.0
SKIP_PACKAGES=0
ROTATION_NORMALIZE=auto
RENDERER_BACKEND=
DECODER_MODE=
OUTPUT_FPS=
PYTHON_BIN="${MOSAIVUE_PYTHON:-python3}"

usage() {
  cat <<USAGE
Usage: sudo ./installer/install-local.sh [options]
  --non-interactive       accept defaults
  --dev                   install editable development copy
  --no-start              install without starting services
  --prefix PATH           release root (default /opt/mosaivue)
  --bind ADDRESS          web bind address (default 0.0.0.0, explicit LAN mode)
  --skip-packages         do not run apt
  --renderer VALUE        auto, gstreamer, or omxplayer (preserve saved setting by default)
  --decoder-mode VALUE    auto, hardware, or software for GStreamer
  --output-fps VALUE      GStreamer wall frame rate from 1 to 60
  --rotation-normalize VALUE  auto, off, or even WIDTHxHEIGHT (default auto)

  OMXPlayer is recommended on Pi 3/4 with 32-bit Bullseye and working legacy
  graphics. OMXPlayer on Pi 4 requires firmware KMS (FKMS). Use GStreamer
  with full KMS.
USAGE
}
while (($#)); do
  case "$1" in
    --non-interactive) NON_INTERACTIVE=1 ;;
    --dev) DEV=1 ;;
    --no-start) NO_START=1 ;;
    --prefix) PREFIX="${2:?missing prefix}"; shift ;;
    --bind) BIND_ADDRESS="${2:?missing bind address}"; shift ;;
    --skip-packages) SKIP_PACKAGES=1 ;;
    --renderer) RENDERER_BACKEND="${2:?missing renderer}"; shift ;;
    --decoder-mode) DECODER_MODE="${2:?missing decoder mode}"; shift ;;
    --output-fps) OUTPUT_FPS="${2:?missing output FPS}"; shift ;;
    --rotation-normalize) ROTATION_NORMALIZE="${2:?missing rotation target}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) cw_die "Unknown option: $1" ;;
  esac
  shift
done

cw_require_root
PREFIX="$(cw_validate_install_prefix "$PREFIX")"
cw_assert_dedicated_prefix "$PREFIX"
cw_assert_prefix_ancestors "$PREFIX"
cw_assert_config_entries /etc/mosaivue
umask 027
cw_detect_platform
cw_validate_os
case "$RENDERER_BACKEND" in
  ""|auto|gstreamer|omxplayer) ;;
  *) cw_die "--renderer requires auto, gstreamer, or omxplayer" ;;
esac
case "$DECODER_MODE" in
  ""|auto|hardware|software) ;;
  *) cw_die "--decoder-mode requires auto, hardware, or software" ;;
esac
[[ -z "$OUTPUT_FPS" || "$OUTPUT_FPS" =~ ^([1-9]|[1-5][0-9]|60)$ ]] || cw_die "--output-fps requires an integer from 1 to 60"
case "$ROTATION_NORMALIZE" in
  auto|off) ;;
  *) cw_valid_rotation_size "$ROTATION_NORMALIZE" || cw_die "--rotation-normalize requires auto, off, or even WIDTHxHEIGHT within 160x90–1920x1080" ;;
esac
VERSION="$(awk -F'"' '/^version =/{print $2; exit}' "$SOURCE_ROOT/pyproject.toml")"
[[ -n "$VERSION" ]] || cw_die "Could not determine version"
RELEASE_DIR="$PREFIX/releases/$VERSION"
PREVIOUS_TARGET="$(readlink -f "$PREFIX/current" 2>/dev/null || true)"
PREVIOUS_RENDERER_ACTIVE=0
PREVIOUS_SERVER_ACTIVE=0
if systemctl is-active --quiet mosaivue-renderer.service; then PREVIOUS_RENDERER_ACTIVE=1; fi
if systemctl is-active --quiet mosaivue-server.service; then PREVIOUS_SERVER_ACTIVE=1; fi
BACKUP_DIR=""
STATE_CHANGES_STARTED=0
CURRENT_CHANGED=0
SERVICES_STOPPED=0

restore_failed_install() {
  local result=$?
  trap - EXIT
  if [[ -n "${RUNTIME_TMP:-}" && -d "$RUNTIME_TMP" ]]; then rm -rf "$RUNTIME_TMP"; fi
  if [[ "$result" -eq 0 ]]; then
    return
  fi
  if [[ "$SERVICES_STOPPED" -eq 1 || "$STATE_CHANGES_STARTED" -eq 1 || "$CURRENT_CHANGED" -eq 1 ]]; then
    cw_warn "Installation failed; restoring the previous appliance state"
    systemctl stop mosaivue-server.service mosaivue-renderer.service 2>/dev/null || true
    if [[ "$CURRENT_CHANGED" -eq 1 ]]; then
      if [[ -n "$PREVIOUS_TARGET" ]]; then
        ln -sfn "$PREVIOUS_TARGET" "$PREFIX/current.rollback"
        mv -Tf "$PREFIX/current.rollback" "$PREFIX/current"
      else
        rm -f "$PREFIX/current"
        systemctl disable mosaivue-server.service mosaivue-renderer.service 2>/dev/null || true
      fi
    fi
    if [[ "$STATE_CHANGES_STARTED" -eq 1 || "$CURRENT_CHANGED" -eq 1 ]]; then
      rm -f /var/lib/mosaivue/mosaivue.db-wal /var/lib/mosaivue/mosaivue.db-shm
      if [[ -f "$BACKUP_DIR/mosaivue.db" ]]; then
        install -o mosaivue -g mosaivue -m 0600 "$BACKUP_DIR/mosaivue.db" /var/lib/mosaivue/mosaivue.db
      else
        rm -f /var/lib/mosaivue/mosaivue.db
      fi
      for item in config.json master.key setup-token install-prefix python-bin; do
        if [[ -f "$BACKUP_DIR/$item" ]]; then
          cp -a "$BACKUP_DIR/$item" "/etc/mosaivue/$item"
        else
          rm -f "/etc/mosaivue/$item"
        fi
      done
      for item in renderer-backend.json capabilities.json decoder-policy.json playlist-cursor.json; do
        if [[ -f "$BACKUP_DIR/$item" ]]; then
          cp -a "$BACKUP_DIR/$item" "/var/lib/mosaivue/$item"
        else
          rm -f "/var/lib/mosaivue/$item"
        fi
      done
      for entry in \
        /etc/systemd/system/mosaivue-output@.service:output.service \
        /etc/systemd/system/mosaivue-automation.service:automation.service \
        /etc/systemd/system/mosaivue-server.service:server.service \
        /etc/systemd/system/mosaivue-renderer.service:renderer.service \
        /etc/systemd/system/mosaivue.target:target \
        /etc/systemd/system/mosaivue-renderer.service.d/rockchip-devices.conf:rockchip-devices.conf \
        /etc/systemd/system/mosaivue-renderer.service.d/gpu-devices.conf:gpu-devices.conf \
        /etc/systemd/system/mosaivue-renderer.service.d/normalize-rotation.conf:normalize-rotation.conf \
        /usr/lib/tmpfiles.d/mosaivue.conf:tmpfiles.conf; do
        path="${entry%%:*}"; name="${entry##*:}"
        if [[ -f "$BACKUP_DIR/$name" ]]; then
          cp -a "$BACKUP_DIR/$name" "$path"
        else
          rm -f "$path"
        fi
      done
    fi
    systemctl daemon-reload 2>/dev/null || true
    if [[ "$PREVIOUS_RENDERER_ACTIVE" -eq 1 ]]; then
      systemctl start mosaivue-renderer.service || cw_warn "Could not restart the previous renderer"
    fi
    if [[ "$PREVIOUS_SERVER_ACTIVE" -eq 1 ]]; then
      systemctl start mosaivue-server.service || cw_warn "Could not restart the previous web service"
    fi
  fi
  [[ -n "$BACKUP_DIR" ]] && cw_warn "Pre-install snapshot: $BACKUP_DIR"
  exit "$result"
}
trap restore_failed_install EXIT
# A locally rebuilt beta can have the same package version. Keep the running
# release intact so a failed update can still point current back to it.
if [[ -e "$RELEASE_DIR" ]]; then
  RELEASE_DIR="$PREFIX/releases/$VERSION-$(date -u +%Y%m%dT%H%M%SZ)-$$"
fi

cw_log "Installing Mosaivue $VERSION on $CW_OS_NAME ($CW_ARCH, kernel $CW_KERNEL)"
[[ -n "$CW_PI_MODEL" ]] && cw_log "Detected hardware: $CW_PI_MODEL"
case "$CW_PI_MODEL" in
  "Raspberry Pi 3 "*|"Raspberry Pi 4 "*)
    if [[ "$CW_ARCH" == armhf && "$CW_OS_VERSION" == 11 ]]; then
      cw_log "OMXPlayer is recommended when installed and using legacy graphics. OMXPlayer on Pi 4 requires firmware KMS (FKMS)."
    else
      cw_log "Use GStreamer with full KMS. OMXPlayer is recommended for a working 32-bit Bullseye legacy graphics installation."
    fi
    ;;
esac
[[ -n "$CW_DRM_CONNECTORS" ]] && cw_log "DRM connectors: $CW_DRM_CONNECTORS"

if [[ "$SKIP_PACKAGES" -eq 0 ]]; then
  export DEBIAN_FRONTEND=noninteractive
  cw_log "Installing operating-system dependencies"
  apt-get update
  apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip python3-dev python3-gi python3-gi-cairo \
    gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
    gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly gstreamer1.0-libav \
    gstreamer1.0-gl gstreamer1.0-x gstreamer1.0-alsa python3-pil fonts-dejavu-core x11-xserver-utils ffmpeg libdrm2 libgl1 \
    build-essential pkg-config libffi-dev libssl-dev rustc cargo curl ca-certificates jq sqlite3 rsync
fi

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1 || ! "$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 11)' >/dev/null 2>&1; then
  if [[ "$CW_ARCH" != armhf || "$CW_OS_VERSION" != 11 ]]; then
    cw_die "Python 3.11 or newer is required. Install it, or set MOSAIVUE_PYTHON to its executable."
  fi
  RUNTIME_DIR="$PREFIX/runtime/python-3.11.17"
  if [[ ! -x "$RUNTIME_DIR/bin/python3.11" ]]; then
    cw_log "Installing pinned Python 3.11 runtime for 32-bit Raspberry Pi OS Bullseye"
    RUNTIME_TMP="$(mktemp -d)"
    RUNTIME_ARCHIVE="$RUNTIME_TMP/python.tar.gz"
    curl -fsSL 'https://github.com/astral-sh/python-build-standalone/releases/download/20261003/cpython-3.11.17%2B20261003-armv7-unknown-linux-gnueabihf-install_only.tar.gz' -o "$RUNTIME_ARCHIVE"
    printf '%s  %s\n' '4c81c1a643631a6c429065a20c2d38962c136361bc3e2e825ba8fe11c3116250' "$RUNTIME_ARCHIVE" | sha256sum -c -
    tar -xzf "$RUNTIME_ARCHIVE" -C "$RUNTIME_TMP"
    install -d -m 0755 "$PREFIX/runtime"
    mv "$RUNTIME_TMP/python" "$RUNTIME_DIR"
    rm -rf "$RUNTIME_TMP"
  fi
  PYTHON_BIN="$RUNTIME_DIR/bin/python3.11"
fi
PYTHON_BIN="$(command -v "$PYTHON_BIN")"
BULLSEYE_WHEEL_PLAN=""
if [[ "$CW_ARCH" == armhf && "$CW_OS_VERSION" == 11 ]]; then
  BULLSEYE_WHEEL_PLAN="$("$PYTHON_BIN" "$SOURCE_ROOT/scripts/bullseye_wheel_plan.py")"
fi
"$PYTHON_BIN" - "$BIND_ADDRESS" <<'PY'
import ipaddress
import sys

try:
    ipaddress.ip_address(sys.argv[1])
except ValueError as exc:
    raise SystemExit(f"Invalid --bind address: {exc}") from exc
PY

if ! getent group mosaivue >/dev/null; then groupadd --system mosaivue; fi
if ! id mosaivue >/dev/null 2>&1; then
  useradd --system --gid mosaivue --home-dir /var/lib/mosaivue --shell /usr/sbin/nologin --comment "Mosaivue camera appliance" mosaivue
fi
for group in video render; do
  getent group "$group" >/dev/null || groupadd --system "$group"
  usermod -a -G "$group" mosaivue
done
install -d -o mosaivue -g mosaivue -m 0750 /var/lib/mosaivue /var/cache/mosaivue /var/log/mosaivue /run/mosaivue
install -d -o root -g mosaivue -m 0750 /etc/mosaivue
# Recheck after removing service-account directory write access, before any
# privileged file writes or ownership changes during upgrades from old betas.
cw_assert_config_entries /etc/mosaivue
cw_assert_prefix_ancestors "$PREFIX"
install -d -o root -g root -m 0755 "$PREFIX"
# Lock the dedicated parent before checking an entry inherited from an older
# or locally owned installation; do not chown through an existing symlink.
cw_assert_release_directory "$PREFIX"
install -d -o root -g root -m 0755 "$PREFIX/releases"

cw_log "Staging application release at $RELEASE_DIR"
rm -rf "$RELEASE_DIR.new"
install -d -m 0755 "$RELEASE_DIR.new"
cw_stage_source "$SOURCE_ROOT" "$RELEASE_DIR.new"
"$PYTHON_BIN" -m venv --system-site-packages "$RELEASE_DIR.new/.venv"
"$RELEASE_DIR.new/.venv/bin/python" -m pip install --upgrade pip wheel
if [[ "$CW_ARCH" == armhf && "$CW_OS_VERSION" == 11 ]]; then
  # The piwheels cffi binary targets newer glibc/libffi than Bullseye.
  # Build this small extension against the target image before resolving
  # cryptography; the app install will keep the satisfied version.
  "$RELEASE_DIR.new/.venv/bin/pip" install --no-cache-dir --no-binary=cffi 'cffi==2.1.1'
  # Keep the upstream, checksum-pinned wheels; select pydantic-core for the
  # actual interpreter ABI instead of assuming every Bullseye host uses 3.11.
  while IFS=$'\t' read -r wheel_name wheel_url wheel_checksum; do
    wheel_path="$RELEASE_DIR.new/$wheel_name"
    curl -fsSL --connect-timeout 15 --max-time 180 "$wheel_url" -o "$wheel_path"
    printf '%s  %s\n' "$wheel_checksum" "$wheel_path" | sha256sum -c -
    "$RELEASE_DIR.new/.venv/bin/pip" install --no-deps "$wheel_path"
    rm -f "$wheel_path"
  done <<<"$BULLSEYE_WHEEL_PLAN"
fi
if [[ "$DEV" -eq 1 ]]; then
  "$RELEASE_DIR.new/.venv/bin/pip" install -c "$RELEASE_DIR.new/installer/runtime-constraints.txt" -e "$RELEASE_DIR.new"
else
  "$RELEASE_DIR.new/.venv/bin/pip" install -c "$RELEASE_DIR.new/installer/runtime-constraints.txt" "$RELEASE_DIR.new"
fi
"$RELEASE_DIR.new/.venv/bin/python" -m pip freeze --local >"$RELEASE_DIR.new/runtime-installed.txt"
dpkg-query -W -f='${Package}=${Version}\n' 'gstreamer1.0-*' 'libgstreamer*' 'python3-gi*' 'ffmpeg' >"$RELEASE_DIR.new/media-installed.txt" || true
# Verify the cryptography native extension and an authenticated round trip
# before stopping a running wall for database migration.
"$RELEASE_DIR.new/.venv/bin/python" - <<'PY'
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from mosaivue.api.app import create_app  # noqa: F401
from mosaivue.renderer.daemon import main as renderer_main  # noqa: F401

key = AESGCM.generate_key(bit_length=256)
cipher = AESGCM(key)
nonce = b"install-test"
message = b"installer dependency check"
assert cipher.decrypt(nonce, cipher.encrypt(nonce, message, None), None) == message
PY
# The service account needs traversal and read access to this root-built venv.
chmod -R a+rX "$RELEASE_DIR.new/.venv"

if [[ "$PREVIOUS_RENDERER_ACTIVE" -eq 1 || "$PREVIOUS_SERVER_ACTIVE" -eq 1 ]]; then
  SERVICES_STOPPED=1
  cw_log "Stopping the previous services before database migration"
  if [[ "$PREVIOUS_SERVER_ACTIVE" -eq 1 ]]; then systemctl stop mosaivue-server.service; fi
  if [[ "$PREVIOUS_RENDERER_ACTIVE" -eq 1 ]]; then systemctl stop mosaivue-renderer.service; fi
fi
BACKUP_DIR="/var/backups/mosaivue-install-$(date -u +%Y%m%dT%H%M%SZ)-$$"
install -d -m 0700 "$BACKUP_DIR"
printf '%s\n' "$PREVIOUS_TARGET" >"$BACKUP_DIR/previous-release"
chmod 0600 "$BACKUP_DIR/previous-release"
if [[ -f /var/lib/mosaivue/mosaivue.db ]]; then
  "$PYTHON_BIN" - "$BACKUP_DIR/mosaivue.db" <<'PY'
import sqlite3
import sys

source = sqlite3.connect("file:/var/lib/mosaivue/mosaivue.db?mode=ro", uri=True)
destination = sqlite3.connect(sys.argv[1])
try:
    source.backup(destination)
    assert destination.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
finally:
    destination.close()
    source.close()
PY
  chmod 0600 "$BACKUP_DIR/mosaivue.db"
fi
for item in config.json master.key setup-token install-prefix python-bin; do
  [[ ! -f "/etc/mosaivue/$item" ]] || cp -a "/etc/mosaivue/$item" "$BACKUP_DIR/$item"
done
for item in renderer-backend.json capabilities.json decoder-policy.json playlist-cursor.json; do
  [[ ! -f "/var/lib/mosaivue/$item" ]] || cp -a "/var/lib/mosaivue/$item" "$BACKUP_DIR/$item"
done
for entry in \
  /etc/systemd/system/mosaivue-output@.service:output.service \
        /etc/systemd/system/mosaivue-automation.service:automation.service \
        /etc/systemd/system/mosaivue-server.service:server.service \
  /etc/systemd/system/mosaivue-renderer.service:renderer.service \
  /etc/systemd/system/mosaivue.target:target \
  /etc/systemd/system/mosaivue-renderer.service.d/rockchip-devices.conf:rockchip-devices.conf \
  /etc/systemd/system/mosaivue-renderer.service.d/gpu-devices.conf:gpu-devices.conf \
  /etc/systemd/system/mosaivue-renderer.service.d/normalize-rotation.conf:normalize-rotation.conf \
  /usr/lib/tmpfiles.d/mosaivue.conf:tmpfiles.conf; do
  path="${entry%%:*}"; name="${entry##*:}"
  [[ ! -f "$path" ]] || cp -a "$path" "$BACKUP_DIR/$name"
done
(cd "$BACKUP_DIR" && sha256sum -- * > SHA256SUMS.tmp && mv SHA256SUMS.tmp SHA256SUMS)
cw_log "Saved pre-install snapshot at $BACKUP_DIR"
STATE_CHANGES_STARTED=1

if [[ ! -f /etc/mosaivue/config.json ]]; then
  cat >/etc/mosaivue/config.json <<JSON
{
  "bind": "$BIND_ADDRESS",
  "port": 8080,
  "renderer_backend": "auto",
  "renderer_sink": "auto",
  "web_preview_enabled": true,
  "update_checks_enabled": true,
  "session_hours": 12,
  "secure_cookies": false,
  "log_level": "INFO",
  "schedule_enabled": true,
  "profile": "balanced"
}
JSON
fi
chown root:mosaivue /etc/mosaivue/config.json
chmod 0640 /etc/mosaivue/config.json
cw_write_root_metadata /etc/mosaivue/install-prefix "$PREFIX"
cw_write_root_metadata /etc/mosaivue/python-bin "$PYTHON_BIN"

export MOSAIVUE_CONFIG=/etc/mosaivue/config.json
export MOSAIVUE_DATA_DIR=/var/lib/mosaivue MOSAIVUE_CONFIG_DIR=/etc/mosaivue MOSAIVUE_CACHE_DIR=/var/cache/mosaivue MOSAIVUE_LOG_DIR=/var/log/mosaivue MOSAIVUE_RUN_DIR=/run/mosaivue
cw_log "Applying transactional database migrations"
( cd "$RELEASE_DIR.new" && ./.venv/bin/alembic -c alembic.ini upgrade head )
cw_log "Initializing master key, setup token, and capability report"
"$RELEASE_DIR.new/.venv/bin/python" - <<'PY'
from mosaivue.security import KeyManager, generate_setup_token
from mosaivue.constants import SETUP_TOKEN_PATH
from mosaivue.db import create_engine
from mosaivue.models import User
from sqlalchemy import func, select
from sqlalchemy.orm import Session
KeyManager().load_or_create()
with Session(create_engine()) as db:
    has_admin = bool(db.scalar(select(func.count()).select_from(User)))
if has_admin:
    SETUP_TOKEN_PATH.unlink(missing_ok=True)
elif not SETUP_TOKEN_PATH.exists():
    print("SETUP_TOKEN=" + generate_setup_token())
PY
chown -R mosaivue:mosaivue /var/lib/mosaivue /var/cache/mosaivue /var/log/mosaivue
find /var/lib/mosaivue -maxdepth 1 -type f -name 'mosaivue.db*' -exec chmod 0600 {} +
chown root:mosaivue /etc/mosaivue/master.key /etc/mosaivue/setup-token 2>/dev/null || true
chmod 0640 /etc/mosaivue/master.key /etc/mosaivue/setup-token 2>/dev/null || true
# The web service consumes this file by truncating it; directory entries and
# installer metadata remain protected from the service account.
chmod 0660 /etc/mosaivue/setup-token 2>/dev/null || true

if [[ -n "$RENDERER_BACKEND$DECODER_MODE$OUTPUT_FPS" ]]; then
  runuser -u mosaivue -- "$RELEASE_DIR.new/.venv/bin/python" - \
    "$RENDERER_BACKEND" "$DECODER_MODE" "$OUTPUT_FPS" <<'PY'
import sys

from mosaivue.services.renderer_config import select_renderer_preferences

backend, decoder_mode, output_fps = sys.argv[1:]
select_renderer_preferences(
    backend=backend or None,
    decoder_mode=decoder_mode or None,
    output_fps=int(output_fps) if output_fps else None,
)
PY
fi

cw_log "Probing installed video decoders as the Mosaivue service account"
if ! (cd "$RELEASE_DIR.new" && runuser -u mosaivue -- ./.venv/bin/python -) <<'PY'
from mosaivue.services.decoder_policy import write_decoder_policy

plan = write_decoder_policy()
for codec, choice in plan["codecs"].items():
    print(f"{codec}: fixed={choice['fixed'] or 'automatic'}, rotation={choice['rotation'] or 'automatic'}")
PY
then
  cw_warn "Decoder probe failed; retaining any previous decoder policy. Without a valid saved policy, GStreamer selects from available decoders automatically"
fi
if ! (cd "$RELEASE_DIR.new" && runuser -u mosaivue -- ./.venv/bin/python -) <<'PY'
from mosaivue.services.capabilities import write_capabilities

write_capabilities()
PY
then
  cw_warn "Capability report failed; see the install doctor result for details"
fi

rm -rf "$RELEASE_DIR"
mv "$RELEASE_DIR.new" "$RELEASE_DIR"
"$PYTHON_BIN" "$RELEASE_DIR/scripts/relocate_venv.py" "$RELEASE_DIR"
ln -sfn "$RELEASE_DIR" "$PREFIX/current.new"
mv -Tf "$PREFIX/current.new" "$PREFIX/current"
CURRENT_CHANGED=1
ln -sfn "$PREFIX/current/.venv/bin/mosaivue" /usr/local/bin/mosaivue
sed "s|/opt/mosaivue|$PREFIX|g" "$PREFIX/current/systemd/mosaivue-server.service" >/etc/systemd/system/mosaivue-server.service
sed "s|/opt/mosaivue|$PREFIX|g" "$PREFIX/current/systemd/mosaivue-renderer.service" >/etc/systemd/system/mosaivue-renderer.service
install -m 0644 "$PREFIX/current/systemd/mosaivue.target" /etc/systemd/system/mosaivue.target
sed "s|/opt/mosaivue|$PREFIX|g" "$PREFIX/current/systemd/mosaivue-automation.service" >/etc/systemd/system/mosaivue-automation.service
sed "s|/opt/mosaivue|$PREFIX|g" "$PREFIX/current/systemd/mosaivue-output@.service" >/etc/systemd/system/mosaivue-output@.service
chmod 0644 /etc/systemd/system/mosaivue-output@.service /etc/systemd/system/mosaivue-automation.service /etc/systemd/system/mosaivue-server.service /etc/systemd/system/mosaivue-renderer.service
if [[ -e /dev/mpp_service ]]; then
  install -d -m 0755 /etc/systemd/system/mosaivue-renderer.service.d
  install -m 0644 "$PREFIX/current/systemd/mosaivue-rockchip-devices.conf" \
    /etc/systemd/system/mosaivue-renderer.service.d/rockchip-devices.conf
fi
# The renderer has DevicePolicy=closed. Allow detected NVIDIA character devices
# so a successful service-account probe remains usable after systemd starts it.
GPU_DEVICE_RULES=/etc/systemd/system/mosaivue-renderer.service.d/gpu-devices.conf
GPU_DEVICE_COUNT=0
for device in /dev/nvidia*; do
  [[ -c "$device" ]] && ((GPU_DEVICE_COUNT+=1))
done
if [[ "$GPU_DEVICE_COUNT" -gt 0 ]]; then
  install -d -m 0755 /etc/systemd/system/mosaivue-renderer.service.d
  {
    printf '[Service]\n'
    for device in /dev/nvidia*; do
      [[ -c "$device" ]] && printf 'DeviceAllow=%s rw\n' "$device"
    done
  } >"$GPU_DEVICE_RULES"
  chmod 0644 "$GPU_DEVICE_RULES"
else
  rm -f "$GPU_DEVICE_RULES"
fi
ROTATION_RULES=/etc/systemd/system/mosaivue-renderer.service.d/normalize-rotation.conf
EXISTING_ROTATION=""
if [[ -f "$ROTATION_RULES" ]]; then
  EXISTING_ROTATION="$(sed -n 's/^Environment=MOSAIVUE_ROTATION_NORMALIZE=\([0-9][0-9]*x[0-9][0-9]*\)$/\1/p' "$ROTATION_RULES" | head -1)"
fi
ROTATION_TARGET="$(cw_rotation_normalize_plan "$ROTATION_NORMALIZE" "$EXISTING_ROTATION")"
if [[ "$ROTATION_TARGET" == off ]]; then
  rm -f "$ROTATION_RULES"
else
  install -d -m 0755 /etc/systemd/system/mosaivue-renderer.service.d
  printf '[Service]\nEnvironment=MOSAIVUE_ROTATION_NORMALIZE=%s\n' "$ROTATION_TARGET" >"$ROTATION_RULES"
  chmod 0644 "$ROTATION_RULES"
fi
cw_log "Rotation caps normalization: $ROTATION_TARGET"
install -m 0644 "$PREFIX/current/systemd/mosaivue.tmpfiles.conf" /usr/lib/tmpfiles.d/mosaivue.conf
systemd-tmpfiles --create /usr/lib/tmpfiles.d/mosaivue.conf || true
systemctl daemon-reload

if ! "$PREFIX/current/.venv/bin/mosaivue" doctor --json >/var/lib/mosaivue/install-doctor.json 2>/var/log/mosaivue/install-doctor.log; then
  cw_warn "Capability smoke test reported a warning; see /var/log/mosaivue/install-doctor.log"
fi

if [[ "$NO_START" -eq 0 ]]; then
  systemctl enable mosaivue-renderer.service mosaivue-server.service
  # enable --now leaves active units running their old Python environment.
  # Restart after switching current so an update activates the new release.
  # The renderer owns /run/mosaivue through RuntimeDirectory. Start it first
  # so the web service's ReadWritePaths mount exists when its namespace starts.
  systemctl restart mosaivue-renderer.service
  systemctl restart mosaivue-server.service
  HEALTH_HOST="$(cw_health_host "$(jq -r '.bind' /etc/mosaivue/config.json)")"
  HEALTH_PORT="$(jq -r '.port' /etc/mosaivue/config.json)"
  HEALTH_READY=0
  for attempt in $(seq 1 120); do
    if curl -fsS --noproxy '*' --max-time 2 "http://$HEALTH_HOST:$HEALTH_PORT/healthz" >/dev/null 2>&1; then
      HEALTH_READY=1
      break
    fi
    sleep 1
  done
  [[ "$HEALTH_READY" -eq 1 ]] || cw_die "Web service did not pass /healthz; inspect journalctl -u mosaivue-server"
  systemctl is-active --quiet mosaivue-renderer.service || cw_die "Renderer service is not active"
  cw_log "Waiting for renderer readiness"
  curl -fsS --noproxy '*' --max-time 6 --retry 30 --retry-delay 2 --retry-max-time 120 \
    "http://$HEALTH_HOST:$HEALTH_PORT/readyz" >/dev/null || cw_die "Renderer failed readiness checks"
else
  systemctl enable mosaivue-renderer.service mosaivue-server.service
fi

EFFECTIVE_BIND="$(jq -r '.bind' /etc/mosaivue/config.json)"
EFFECTIVE_PORT="$(jq -r '.port' /etc/mosaivue/config.json)"
case "$EFFECTIVE_BIND" in
  0.0.0.0) SETUP_HOST="$(cw_ipv4)"; [[ -n "$SETUP_HOST" ]] || SETUP_HOST=127.0.0.1 ;;
  ::) SETUP_HOST='[::1]' ;;
  *:*) SETUP_HOST="[$EFFECTIVE_BIND]" ;;
  *) SETUP_HOST="$EFFECTIVE_BIND" ;;
esac
TOKEN="$(cat /etc/mosaivue/setup-token 2>/dev/null || printf 'already-consumed')"
printf '\nMosaivue installed successfully.\n\n'
printf '  Version:      %s\n' "$VERSION"
printf '  Platform:     %s (%s)\n' "$CW_OS_NAME" "$CW_ARCH"
if [[ "$NO_START" -eq 1 ]]; then
  printf '  Web setup (after start): http://%s:%s\n' "$SETUP_HOST" "$EFFECTIVE_PORT"
else
  printf '  Web setup:    http://%s:%s\n' "$SETUP_HOST" "$EFFECTIVE_PORT"
fi
printf '  Setup token:  %s\n' "$TOKEN"
printf '  Terminal UI:  sudo -u mosaivue mosaivue tui\n'
printf '  Diagnostics:  mosaivue doctor\n\n'
printf '  Rotation caps: %s\n' "$ROTATION_TARGET"
printf 'The web service is explicitly bound to %s. Restrict it with a firewall or change /etc/mosaivue/config.json when LAN access is not desired.\n' "$EFFECTIVE_BIND"
if [[ -n "$PREVIOUS_TARGET" && "$PREVIOUS_TARGET" != "$RELEASE_DIR" ]]; then
  printf 'Previous release retained at %s for rollback.\n' "$PREVIOUS_TARGET"
fi
