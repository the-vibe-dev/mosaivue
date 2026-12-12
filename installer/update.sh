#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
. "$ROOT/installer/lib.sh"
cw_require_root
ARCHIVE=""; RELEASE_API="${MOSAIVUE_RELEASE_API:-https://api.github.com/repos/the-vibe-dev/mosaivue/releases?per_page=20}"
PREFIX="$(cw_read_root_metadata /etc/mosaivue/install-prefix /opt/mosaivue)"
PREFIX="$(cw_validate_install_prefix "$PREFIX")"
PYTHON_BIN="$(cw_read_root_metadata /etc/mosaivue/python-bin /usr/bin/python3)"
[[ "$PYTHON_BIN" == /* && -x "$PYTHON_BIN" ]] || cw_die "Saved Python executable must be an absolute executable path"
while (($#)); do
  case "$1" in
    --archive) ARCHIVE="${2:?missing archive}"; shift ;;
    --release-api) RELEASE_API="${2:?missing API}"; shift ;;
    -h|--help) echo "Usage: sudo installer/update.sh [--archive release.tar.gz] [--release-api URL]"; exit 0 ;;
    *) cw_die "Unknown option: $1" ;;
  esac; shift
done
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
if [[ -z "$ARCHIVE" ]]; then
  cw_log "Checking published Mosaivue releases"
  META="$WORK/releases.json"; curl -fsSL "$RELEASE_API" -o "$META"
  CURRENT="$(awk -F'"' '/^version =/{print $2; exit}' "$ROOT/pyproject.toml")"
  mapfile -t URLS < <(python3 - "$META" "$CURRENT" <<'PY'
import json
import re
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    releases = json.load(stream)
if isinstance(releases, dict):
    releases = [releases]
def version(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(\d+))?", value)
    if not match:
        return None
    major, minor, patch, phase, number = match.groups()
    return int(major), int(minor), int(patch), {"a": 0, "b": 1, "rc": 2, None: 3}[phase], int(number or 0)

installed = version(sys.argv[2]) if len(sys.argv) > 2 else None
if len(sys.argv) > 2 and installed is None:
    raise SystemExit("Cannot determine installed version")
choices = []
for release in releases:
    if release.get("draft"):
        continue
    assets = {item["name"]: item["browser_download_url"] for item in release.get("assets", [])}
    for name, url in assets.items():
        match = re.fullmatch(r"mosaivue-([^-]+)-source\.tar\.gz", name)
        if not match or name + ".sha256" not in assets:
            continue
        candidate = version(match[1])
        if not candidate or (release.get("tag_name") and candidate != version(release["tag_name"])):
            continue
        if installed and installed[3] == 3 and (candidate[3] != 3 or release.get("prerelease")):
            continue
        choices.append((candidate, url, assets[name + ".sha256"]))
if not choices:
    raise SystemExit("No verified source release found")
newest, archive, checksum = max(choices)
if installed and newest <= installed:
    print("current")
else:
    print(archive)
    print(checksum)
PY
  )
  if [[ ${URLS[0]:-} == current ]]; then
    cw_log "Already running the latest matching release ($CURRENT)"
    exit 0
  fi
  [[ ${#URLS[@]} -eq 2 ]] || cw_die "No verified source release found"
  curl -fsSL "${URLS[0]}" -o "$WORK/release.tar.gz"
  curl -fsSL "${URLS[1]}" -o "$WORK/release.tar.gz.sha256"
  EXPECTED="$(awk '{print $1; exit}' "$WORK/release.tar.gz.sha256")"
  [[ "$EXPECTED" =~ ^[0-9a-fA-F]{64}$ ]] || cw_die "Malformed release checksum"
  printf '%s  %s\n' "$EXPECTED" "$WORK/release.tar.gz" | sha256sum -c -
  ARCHIVE="$WORK/release.tar.gz"
fi
[[ -f "$ARCHIVE" ]] || cw_die "Release archive not found: $ARCHIVE"
mkdir "$WORK/source"; tar -xzf "$ARCHIVE" -C "$WORK/source" --strip-components=1
[[ -x "$WORK/source/installer/install-local.sh" ]] || cw_die "Archive is not a Mosaivue source release"
if ! MOSAIVUE_PYTHON="$PYTHON_BIN" "$WORK/source/installer/install-local.sh" --non-interactive --prefix "$PREFIX"; then
  cw_warn "Update failed; the installer restored the previous release and database snapshot"
  exit 1
fi
cw_log "Update complete; the installer printed the retained release and snapshot paths"
