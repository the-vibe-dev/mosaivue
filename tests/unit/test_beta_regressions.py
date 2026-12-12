import asyncio

import pytest
from sqlalchemy import text

from mosaivue.models import Camera, StreamProfile
from mosaivue.renderer.geometry import normalized_to_pixels
from mosaivue.schemas import LayoutCreate, LayoutUpdate
from mosaivue.services.backup import export_configuration, import_configuration
from mosaivue.services.layouts import LayoutService
from mosaivue.services.live import MAX_BOX, LiveSource, fragments
from mosaivue.services.playlists import PlaylistPlayer


def test_applied_revision_survives_draft_pruning(db):
    service = LayoutService(db)
    wall = service.create(LayoutCreate(name="Test"))
    service.activate(wall.id)
    for number in range(55):
        service.update(wall.id, LayoutUpdate(description=str(number), status="active"))
    assert [r.revision for r in service.revisions(wall.id) if r.status == "active"] == [1]
    service.activate(wall.id)
    assert [r.revision for r in service.revisions(wall.id) if r.status == "active"] == [56]


def test_odd_monitor_width_has_no_gaps():
    rects = [normalized_to_pixels(dict(x=i/3, y=0, width=1/3, height=1), 1366, 768) for i in range(3)]
    assert [rect.x + rect.width for rect in rects] == [rects[1].x, rects[2].x, 1366]


def test_source_storage_and_restore(db, cipher):
    url = "rtsps://example.test:7441/source-key"
    profile = StreamProfile(url=url, id="source-id", name="Main")
    db.add(Camera(name="Test", stream_profiles=[profile]))
    db.flush()
    stored = db.scalar(text("select url from stream_profiles"))
    assert stored.startswith("mv1:") and "source-key" not in stored
    full = export_configuration(db, cipher, include_credentials=True)
    assert full["cameras"][0]["stream_profiles"][0]["url"] == url
    doc = export_configuration(db, cipher, include_credentials=False)
    assert "source-key" not in str(doc)
    import_configuration(db, cipher, doc)
    db.expire_all()
    assert profile.url == url
    import_configuration(db, cipher, doc, merge=False)
    db.expire_all()
    assert not db.query(Camera).one().enabled


@pytest.mark.asyncio
async def test_playlist_suspension_and_failed_apply():
    calls = []
    suspended = False

    async def apply(layout):
        if layout == "bad":
            raise RuntimeError("Offline")
        calls.append(layout)
        return {}

    player = PlaylistPlayer(apply, lambda: suspended)
    await player.command("start", "p", {"name": "Loop", "layout_ids": ["a", "b", "bad"]})
    player.deadline = 0
    suspended = True
    await player.command("tick")
    suspended = False
    await player.command("tick")
    with pytest.raises(RuntimeError):
        await player.command("next")
    assert calls == ["a", "b"] and player.index == 1
    await player.command("pause")
    player.deadline = 0
    await player.command("tick")
    assert player.paused and player.index == 1
    await player.command("stop")
    assert player.identifier is None


@pytest.mark.asyncio
async def test_media_fragment_bounds_and_backpressure():
    reader = asyncio.StreamReader()
    init = b"\0\0\0\x08ftyp\0\0\0\x08moov"
    reader.feed_data(init + (MAX_BOX+1).to_bytes(4, "big") + b"mdat")
    chunks = fragments(reader)
    assert await anext(chunks) == init
    with pytest.raises(ValueError):
        await anext(chunks)
    source = LiveSource()
    slow = asyncio.Queue(maxsize=1)
    fast = asyncio.Queue(maxsize=3)
    source.viewers.update((slow, fast))
    source.broadcast(init)
    source.broadcast(b"next")
    assert slow.get_nowait() == b""
    assert fast.get_nowait() == init and fast.get_nowait() == b"next"



def test_release_selection_is_ordered_and_never_downgrades(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path

    def release(version):
        name = f"mosaivue-{version}-source.tar.gz"
        return {"tag_name": "v"+version, "assets": [
            {"name": asset, "browser_download_url": "https://example.org/"+asset}
            for asset in [name, name+".sha256"]
        ]}

    document = tmp_path / "releases.json"
    document.write_text(json.dumps([release(v) for v in ["0.1.0", "0.2.0b10", "0.2.0b9"]]))
    scripts = [Path(p).read_text().split("<<'PY'\n",1)[1].split("\nPY",1)[0]
               for p in ("install.sh", "installer/update.sh")]
    assert scripts[0] == scripts[1]

    def select_version(*args):
        return subprocess.check_output([sys.executable, "-c", scripts[0], str(document), *args], text=True)

    assert "0.2.0b10" in select_version()
    assert "0.2.0b10" in select_version("0.2.0b9")
    assert select_version("0.1.0") == "current\n"
    assert select_version("0.2.0rc1") == "current\n"


def test_migration_upgrades_old_urls_and_round_trips(tmp_path, monkeypatch):
    import sqlite3

    from alembic import command
    from alembic.config import Config

    from mosaivue import constants
    from mosaivue.security import KeyManager

    path = tmp_path / "legacy.db"
    monkeypatch.setattr(constants, "DB_PATH", path)
    # Keep Alembic from replacing pytest's logging configuration.
    config = Config()
    config.set_main_option("script_location", "migrations")
    command.upgrade(config, "0002")
    KeyManager().load_or_create()
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE integration_keys")
        connection.execute("ALTER TABLE users DROP COLUMN is_operator")
        connection.execute("""INSERT INTO stream_profiles
            (id, camera_id, name, url, transport, latency_profile, priority, created_at, updated_at)
            VALUES ('profile','camera','Main','rtsp://example.test/path','tcp','normal',0,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
    command.upgrade(config, "head")
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT url FROM stream_profiles").fetchone()[0].startswith("mv1:")
        connection.execute("SELECT is_operator FROM users")
        connection.execute("SELECT scope FROM integration_keys")
    command.downgrade(config, "0002")
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT url FROM stream_profiles").fetchone()[0] == "rtsp://example.test/path"


def test_release_gate_rejects_stale_and_incomplete_reports():
    import runpy

    module = runpy.run_path("scripts/qualify_release.py")
    validate = module["validate"]
    row = dict(target="pi3", backend="omxplayer", source_id="candidate", version="test",
               status="sample_window_complete", duration_hours=24, samples=1441, gaps=0,
               issues=[], incomplete_reasons=[], checks=module["CHECKS"])
    validate(row, "pi3", "candidate", "test")
    for change in (dict(duration_hours=23), dict(source_id="old"), dict(checks=[]), dict(gaps=1)):
        with pytest.raises(ValueError):
            validate({**row, **change}, "pi3", "candidate", "test")


def test_restore_keeps_last_applied_revision(db, cipher):
    service = LayoutService(db)
    wall = service.create(LayoutCreate(name="Applied"))
    service.activate(wall.id)
    service.update(wall.id, LayoutUpdate(description="Unapplied"))
    doc = export_configuration(db, cipher, include_credentials=False)
    import_configuration(db, cipher, doc, merge=False)
    restored = service.list()[0]
    assert restored.current_revision == 2
    assert [r.revision for r in service.revisions(restored.id) if r.status == "active"] == [1]
