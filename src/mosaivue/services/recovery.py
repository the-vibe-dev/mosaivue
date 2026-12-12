"""Offline encrypted appliance state for an already installed matching release."""
import base64
import hashlib
import json
import os
import pwd
import re
import secrets
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .. import __version__
from .backup import _derive_backup_key

MAGIC = b"MOSAIVUE-APPLIANCE-1\n"
LIMIT = 128 * 1024 * 1024
CONFIG = "etc/mosaivue/"
DATA = "var/lib/mosaivue/"
DB = DATA + "mosaivue.db"
UNITS = ("mosaivue-server", "mosaivue-renderer", "mosaivue-automation")
REQUIRED = {CONFIG + "master.key", CONFIG + "config.json", DB}
FIXED = REQUIRED | {
    CONFIG + name for name in ("automation.json", "automation.env", "recovery-ca.pem", "outputs.json")
} | {DATA + name for name in ("renderer-backend.json", "decoder-policy.json", "playlist-cursor.json")}


def paths(root: Path) -> set[str]:
    names = set(FIXED)
    names.update(str(path.relative_to(root)) for path in (root / CONFIG).glob("output-*")
                 if allowed(str(path.relative_to(root))))
    for unit in UNITS:
        names.update(str(path.relative_to(root)) for path in (root / f"etc/systemd/system/{unit}.service.d").glob("*.conf"))
    return names


def allowed(name: str) -> bool:
    return name in FIXED or bool(re.fullmatch(r"etc/mosaivue/output-[a-zA-Z0-9_-]{1,48}\.(json|env)", name)) or any(
        name == f"etc/systemd/system/{unit}.service.d/{Path(name).name}" and name.endswith(".conf")
        for unit in UNITS
    )


def capture(root: Path) -> dict[str, bytes]:
    files = {}
    for name in paths(root):
        path = root / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError(f"Linked appliance path: {name}")
        if path.is_file() and name != DB:
            files[name] = path.read_bytes()
    if not (REQUIRED - {DB}) <= files.keys() or not (root / DB).is_file():
        raise ValueError("Appliance database, key and settings are required")
    with closing(sqlite3.connect(f"file:{root / DB}?mode=rw", uri=True)) as db:
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            raise ValueError("Database is busy")
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("Invalid SQLite database")
    files[DB] = (root / DB).read_bytes()
    return files


def create(root: Path, password: str) -> bytes:
    if len(password) < 12:
        raise ValueError("Use at least 12 characters")
    files = capture(root)
    config = json.loads(files[CONFIG + "config.json"])
    ca = config.get("rtsp_tls_ca_file")
    if ca:
        source = root / ca.lstrip("/")
        if not source.resolve().is_relative_to(root) or source.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("Invalid camera CA file")
        files[CONFIG + "recovery-ca.pem"] = source.read_bytes()
        config["rtsp_tls_ca_file"] = "/etc/mosaivue/recovery-ca.pem"
        files[CONFIG + "config.json"] = json.dumps(config, indent=2).encode()
    manifest = {"schema": 1, "version": __version__, "created": datetime.now(UTC).isoformat(),
                "files": {name: hashlib.sha256(value).hexdigest() for name, value in files.items()}}
    payload = json.dumps([manifest, {k: base64.b64encode(v).decode() for k, v in files.items()}]).encode()
    if len(payload) + 64 > LIMIT:
        raise ValueError("Recovery payload too large")
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    return MAGIC + salt + nonce + AESGCM(_derive_backup_key(password, salt)).encrypt(nonce, payload, MAGIC)


def read(payload: bytes, password: str) -> tuple[dict, dict[str, bytes]]:
    if not payload.startswith(MAGIC) or len(payload) > LIMIT:
        raise ValueError("Invalid recovery archive")
    data = payload[len(MAGIC):]
    try:
        plain = AESGCM(_derive_backup_key(password, data[:16])).decrypt(data[16:28], data[28:], MAGIC)
    except InvalidTag as exc:
        raise ValueError("Wrong passphrase or damaged recovery archive") from exc
    manifest, entries = json.loads(plain)
    if manifest["schema"] != 1 or not entries.keys() >= REQUIRED or entries.keys() != manifest["files"].keys():
        raise ValueError("Incomplete recovery manifest")
    files = {}
    for name, encoded in entries.items():
        content = base64.b64decode(encoded, validate=True)
        if not allowed(name) or hashlib.sha256(content).hexdigest() != manifest["files"][name]:
            raise ValueError("Invalid recovery entry")
        files[name] = content
    return manifest, files


def install(root: Path, files: dict[str, bytes]) -> None:
    account = pwd.getpwnam("mosaivue") if root == Path("/") else None
    for name in sorted(files.keys() | paths(root)):
        path = root / name
        if not allowed(name) or path.resolve() != path or path.is_symlink():
            raise ValueError("Unexpected recovery path")
        if name not in files:
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
            tmp.write(files[name])
            tmp.flush()
            if account:
                os.fchown(tmp.fileno(), account.pw_uid if name.startswith(DATA) else 0,
                          0 if name.startswith("etc/systemd") else account.pw_gid)
                os.fchmod(tmp.fileno(), 0o640 if name.startswith(CONFIG) else 0o600)
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    for suffix in ("-wal", "-shm"):
        (root / (DB + suffix)).unlink(missing_ok=True)


def restore(root: Path, manifest: dict, files: dict[str, bytes]) -> None:
    if manifest["version"] != __version__:
        raise ValueError("Install the matching Mosaivue version before restoring")
    previous = capture(root)
    try:
        install(root, files)
        capture(root)
    except Exception:
        install(root, previous)
        raise


def require_offline() -> None:
    if os.geteuid():
        raise ValueError("Use sudo for appliance backup and restore")
    outputs = subprocess.run(["systemctl", "list-units", "--state=active,activating,deactivating",
                              "--no-legend", "--plain", "mosaivue-output@*.service"],
                             capture_output=True, text=True)
    if outputs.returncode or outputs.stdout.strip():
        raise ValueError("Verify systemd is available and stop all additional Mosaivue outputs")
    for unit in UNITS:
        state = subprocess.run(["systemctl", "is-active", unit], capture_output=True, text=True)
        if state.stdout.strip() not in {"inactive", "failed", "unknown"} and state.returncode != 4:
            raise ValueError(f"Stop {unit} before working with appliance state")
