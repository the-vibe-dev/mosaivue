"""Optional local event bridge. Only explicitly configured actions can run."""
from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .schemas import FocusRequest

LOG = logging.getLogger(__name__)


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["restore", "focus"]
    camera_id: str | None = Field(default=None, min_length=1, max_length=128)
    duration_seconds: int = Field(default=30, ge=1, le=86400)

    @model_validator(mode="after")
    def check_camera(self):
        if self.action == "focus" and not self.camera_id:
            raise ValueError("Focus requires a camera")
        return self

    def send(self, client: httpx.Client) -> None:
        if self.action == "restore":
            result = client.post("restore")
        else:
            assert self.camera_id
            payload = FocusRequest(camera_id=self.camera_id, duration_seconds=self.duration_seconds)
            result = client.post("focus", json=payload.model_dump(mode="json"))
        result.raise_for_status()


class Bridge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wall: str = Field(default="wall", pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    api: str = "http://127.0.0.1:8080"
    broker: str | None = None
    port: int = Field(default=8883, ge=1, le=65535)
    tls: bool = True
    home_assistant: bool = True
    actions: dict[str, Action] = Field(default_factory=dict)
    gpio: dict[int, str] = Field(default_factory=dict)
    cec: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_actions(self):
        if any(not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) for name in self.actions):
            raise ValueError("Use letters, digits, underscores or hyphens for action names")
        if (set(self.gpio.values()) | set(self.cec.values())) - self.actions.keys():
            raise ValueError("Input references unknown action")
        return self

    @property
    def prefix(self) -> str:
        return "mosaivue/" + self.wall

    def discovery(self) -> dict[str, dict]:
        device = {"identifiers": [self.prefix], "name": "Mosaivue " + self.wall}
        common = {"device": device, "availability_topic": self.prefix + "/availability"}
        output = {}
        for field in ("state", "live", "total"):
            unique = f"mosaivue_{self.wall}_{field}"
            output[f"homeassistant/sensor/{unique}/config"] = {
                **common, "name": field.title(), "unique_id": unique,
                "state_topic": self.prefix + "/status", "value_template": "{{ value_json." + field + " }}",
            }
        for name in self.actions:
            unique = f"mosaivue_{self.wall}_action_{name}"
            output[f"homeassistant/button/{unique}/config"] = {
                **common, "name": name, "unique_id": unique,
                "command_topic": self.prefix + "/event", "payload_press": name,
            }
        return output


def connect_mqtt(config: Bridge, trigger):
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="mosaivue-" + config.wall)
    if config.tls:
        client.tls_set()
    if os.getenv("MQTT_USERNAME"):
        client.username_pw_set(os.environ["MQTT_USERNAME"], os.getenv("MQTT_PASSWORD"))
    client.will_set(config.prefix + "/availability", "offline", retain=True)

    def connected(connection, userdata, flags, reason, properties):
        if reason.is_failure:
            return
        connection.subscribe(config.prefix + "/event")
        if config.home_assistant:
            for topic, payload in config.discovery().items():
                connection.publish(topic, json.dumps(payload), retain=True)

    def message(connection, userdata, msg):
        if not msg.retain and len(msg.payload) <= 64:
            trigger(msg.payload.decode("ascii", errors="replace"))

    client.on_connect = connected
    client.on_message = message
    client.connect_async(config.broker, config.port)
    client.loop_start()
    return client


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("/etc/mosaivue/automation.json"))
    parser.add_argument("--trigger", help="Run one configured action and exit")
    args = parser.parse_args()
    config = Bridge.model_validate_json(args.config.read_text())
    with httpx.Client(base_url=config.api.rstrip("/") + "/api/v1/integrations/", timeout=60,
                      headers={"Authorization": "Bearer " + os.environ["MOSAIVUE_INTEGRATION_KEY"]},
                      trust_env=False) as api:
        if args.trigger:
            if args.trigger not in config.actions:
                parser.error("Unknown action")
            config.actions[args.trigger].send(api)
            return
        run(config, api)


def run(config: Bridge, api: httpx.Client) -> None:
    events: queue.Queue[tuple[float, str]] = queue.Queue(maxsize=16)

    def trigger(name):
        if name in config.actions:
            try:
                events.put_nowait((time.monotonic(), name))
            except queue.Full:
                LOG.warning("Automation queue full")

    buttons = []
    if config.gpio:
        from gpiozero import Button
        for pin, name in config.gpio.items():
            button = Button(pin, bounce_time=0.2)
            button.when_pressed = lambda event=name: trigger(event)
            buttons.append(button)
    cec = None
    if config.cec:
        cec = subprocess.Popen(["cec-client", "-d", "8"], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, text=True, errors="replace")

        def read_keys():
            assert cec and cec.stdout
            for line in cec.stdout:
                match = re.search(r"key pressed: ([^(]+)", line.lower())
                if match:
                    trigger(config.cec.get(match[1].strip()))
        threading.Thread(target=read_keys, daemon=True).start()
    mqtt = connect_mqtt(config, trigger) if config.broker else None
    try:
        next_poll = 0.0
        while True:
            if cec and cec.poll() is not None:
                raise RuntimeError("CEC client stopped")
            if mqtt and time.monotonic() >= next_poll:
                next_poll = time.monotonic() + 10
                try:
                    result = api.get("status", timeout=5)
                    result.raise_for_status()
                    mqtt.publish(config.prefix + "/status", json.dumps(result.json()), retain=True)
                    mqtt.publish(config.prefix + "/availability", "online", retain=True)
                except (httpx.HTTPError, ValueError):
                    mqtt.publish(config.prefix + "/availability", "offline", retain=True)
            try:
                stamp, event = events.get(timeout=1)
            except queue.Empty:
                continue
            if time.monotonic() - stamp < 5:
                try:
                    config.actions[event].send(api)
                except httpx.HTTPError:
                    LOG.warning("Wall action failed")
    finally:
        if mqtt:
            mqtt.publish(config.prefix + "/availability", "offline", retain=True)
            mqtt.disconnect()
            mqtt.loop_stop()
        if cec:
            cec.terminate()
            cec.wait(timeout=5)
        for button in buttons:
            button.close()


if __name__ == "__main__":
    main()
