import json
import sqlite3
from contextlib import closing
from xml.etree import ElementTree as ET

import httpx
import pytest

from mosaivue.automation import Bridge
from mosaivue.models import Setting
from mosaivue.renderer.outputs import Outputs
from mosaivue.schemas import LayoutCreate
from mosaivue.schemas_onvif import OnvifImport, PtzRequest
from mosaivue.services import onvif, recovery
from mosaivue.services.activity import transitions
from mosaivue.services.camera_announcements import advertised_service
from mosaivue.services.layouts import LayoutService
from mosaivue.services.live import LivePool
from mosaivue.services.playlists import PlaylistPlayer


def test_live_budget_recovers_conservatively():
    pool = LivePool()
    pool.adjust(97, 256, True)
    assert pool.limit == 0
    for _ in range(2):
        pool.adjust(30, 256, True)
    assert pool.limit == 0
    pool.adjust(30, 256, True)
    assert pool.limit == 1
    pool.adjust(10, 60, True)
    assert pool.limit == 0


def test_camera_events_ignore_expected_rotation():
    def sample(state, camera="a"):
        return {"active_layout_id": "wall", "state": "RUNNING", "focused": False,
                "streams": {"s": {"state": state, "camera_id": camera}}}

    assert not transitions(sample("LIVE"), sample("CONNECTING", "b"))
    assert transitions(sample("LIVE"), sample("STALLED"))[0]["state"] == "interrupted"
    assert transitions(sample("OFFLINE"), sample("LIVE"))[0]["state"] == "recovered"


def test_recovery_roundtrip_and_failed_replacement(tmp_path, monkeypatch):
    for directory in [recovery.CONFIG, recovery.DATA]:
        (tmp_path / directory).mkdir(parents=True)
    config = tmp_path / recovery.CONFIG / "config.json"
    key = tmp_path / recovery.CONFIG / "master.key"
    key.write_bytes(b"k" * 32)
    config.write_text("{}")
    with closing(sqlite3.connect(tmp_path / recovery.DB)) as db:
        db.execute("CREATE TABLE test (id INTEGER)")
        db.commit()
    password = "test passphrase only"
    payload = recovery.create(tmp_path, password)
    assert key.read_bytes() not in payload
    with pytest.raises(ValueError):
        recovery.read(payload, "incorrect password")
    manifest, files = recovery.read(payload, password)
    key.write_bytes(b"x" * 32)
    recovery.restore(tmp_path, manifest, files)
    assert key.read_bytes() == b"k" * 32
    original = recovery.install
    key.write_bytes(b"z" * 32)

    def broken(root, state):
        original(root, state)
        if state is files:
            raise OSError("Simulate interrupted restore")

    monkeypatch.setattr(recovery, "install", broken)
    with pytest.raises(OSError):
        recovery.restore(tmp_path, manifest, files)
    assert key.read_bytes() == b"z" * 32


async def test_paused_playlist_survives_restart(db, tmp_path):
    layouts = [LayoutService(db).create(LayoutCreate(name=name)).id for name in ("a", "b")]
    definition = {"name": "Loop", "layout_ids": layouts}
    db.add(Setting(key="playlist.x", value=definition))
    db.flush()
    applied = []

    async def apply(identifier):
        applied.append(identifier)
        return {}

    path = tmp_path / "cursor.json"
    player = PlaylistPlayer(apply, lambda: False)
    player.load(path, db)
    await player.command("start", "x", definition)
    await player.command("next")
    await player.command("pause")
    restarted = PlaylistPlayer(apply, lambda: False)
    restarted.load(path, db)
    await restarted.command("tick")
    assert restarted.paused and restarted.index == 1 and applied == [layouts[0], layouts[1], layouts[1]]
    await restarted.command("stop")
    assert not path.exists()


def test_automation_dispatch_and_discovery():
    config = Bridge(wall="kitchen", actions={"bell": {"action": "focus", "camera_id": "drive", "duration_seconds": 15}})
    button = next(value for topic, value in config.discovery().items() if "/button/" in topic)
    assert button["command_topic"] == "mosaivue/kitchen/event"
    requests = []

    def send(request):
        requests.append(request)
        return httpx.Response(200)

    with httpx.Client(base_url="http://localhost/api/v1/integrations/", transport=httpx.MockTransport(send)) as api:
        config.actions[button["payload_press"]].send(api)
    assert requests[0].url.path == "/api/v1/integrations/focus"
    assert json.loads(requests[0].content)["duration_seconds"] == 15


def test_x11_mirrors_connected_only():
    config = Outputs(primary="HDMI-1", mirrors=["HDMI-2", "DP-1"], mode="1920x1080", rotation=90, refresh=60)
    args = config.command("HDMI-1 connected primary\nHDMI-2 connected\nDP-1 disconnected")
    assert args.count("left") == 2 and "--same-as" in args and "DP-1" not in args
    with pytest.raises(ValueError):
        config.command("HDMI-2 connected")


def test_passive_announcements_match_sender():
    data = b"<Envelope><Hello><Types>dn:NetworkVideoTransmitter</Types><XAddrs>http://192.0.2.2/device</XAddrs></Hello></Envelope>"
    assert advertised_service(data, "192.0.2.2") == "http://192.0.2.2/device"
    assert advertised_service(data, "192.0.2.3") is None
    assert advertised_service(b"invalid", "192.0.2.2") is None


async def test_media2_profile_and_ptz(monkeypatch):
    url = "http://192.0.2.8/device"
    commands = []

    def device(request):
        operation = ET.fromstring(request.content).find(f"{{{onvif.SOAP}}}Body")[0]
        name = operation.tag.split("}")[-1]
        commands.append(name)
        content = {
            "GetServices": "".join(f"<Service><Namespace>{ns}</Namespace><XAddr>{url}</XAddr></Service>"
                                   for ns in (onvif.PTZ, onvif.MEDIA2)),
            "GetProfiles": '<Profiles token="main"><Configurations><VideoEncoder><Encoding>H264</Encoding></VideoEncoder></Configurations></Profiles>',
            "GetStreamUri": "<Uri>rtsp://192.0.2.8/stream</Uri>",
            "GetPresets": '<Preset token="1"><Name>Door</Name></Preset>',
        }.get(name, "")
        body = f"<Envelope><Body><{name}Response>{content}</{name}Response></Body></Envelope>"
        return httpx.Response(200, content=body)

    monkeypatch.setattr(onvif, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(device)))
    camera = await onvif.camera_payload(OnvifImport(device_url=url, media="media2", name="Camera", profile_tokens=["main"]))
    assert camera.stream_profiles[0].codec == "H264"
    for command in ["presets", "left", "out", "goto", "stop"]:
        response = await onvif.ptz(PtzRequest(device_url=url, command=command, preset="1", profile_token="main"))
        if command == "presets":
            assert response["presets"][0]["name"] == "Door"
    assert commands.count("RelativeMove") == 2 and "GotoPreset" in commands



def test_mqtt_discovery_and_nonretained_commands(tmp_path):
    import queue
    import shutil
    import socket
    import subprocess
    import time

    import paho.mqtt.client as mqtt

    from mosaivue.automation import connect_mqtt

    executable = shutil.which("mosquitto") or "/usr/sbin/mosquitto"
    if not shutil.which(executable):
        pytest.skip("Local Mosquitto is unavailable")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    cfg = tmp_path / "broker.conf"
    cfg.write_text(f"listener {port} 127.0.0.1\nallow_anonymous true\n")
    broker = subprocess.Popen([executable, "-c", str(cfg)])
    peer = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client = None
    commands = queue.Queue()
    discovery = queue.Queue()
    try:
        for _ in range(60):
            try:
                peer.connect("127.0.0.1", port)
                break
            except ConnectionRefusedError:
                time.sleep(.05)
        peer.on_message = lambda _, __, msg: discovery.put(json.loads(msg.payload))
        peer.loop_start()
        peer.subscribe("homeassistant/button/+/config")
        config = Bridge(port=port, broker="127.0.0.1", tls=False, actions={"return": {"action": "restore"}})
        peer.publish(config.prefix + "/event", "return", retain=True).wait_for_publish(3)
        client = connect_mqtt(config, commands.put)
        entity = discovery.get(timeout=8)
        assert entity["payload_press"] == "return"
        with pytest.raises(queue.Empty):
            commands.get(timeout=0.25)
        peer.publish(entity["command_topic"], entity["payload_press"]).wait_for_publish(3)
        assert commands.get(timeout=3) == "return"
    finally:
        for connection in (peer, client):
            if connection:
                connection.disconnect()
                connection.loop_stop()
        broker.terminate()
        broker.wait(5)


def test_gstreamer_reflow_recovers_saved_geometry(monkeypatch):
    from mosaivue.renderer.base import HealthState, Rect, StreamHealth
    from mosaivue.renderer.gstreamer import GStreamerRenderer

    monkeypatch.setattr("mosaivue.renderer.gstreamer._import_gst", lambda: (None, None, None))
    renderer = GStreamerRenderer()
    renderer._slots = {"a": object(), "b": object()}
    renderer._health = {"a": StreamHealth("a", "one", HealthState.live),
                        "b": StreamHealth("b", "two", HealthState.offline)}
    changed = []
    monkeypatch.setattr(renderer, "_apply_geometry", changed.append)
    renderer._refresh_reflow(1)
    assert not changed
    renderer._refresh_reflow(23)
    assert renderer._reflow_geometry["a"] == Rect(0, 0, 1920, 1080)
    renderer._health["b"].state = HealthState.live
    renderer._refresh_reflow(25)
    assert renderer._reflow_geometry == {} and len(changed) == 4
