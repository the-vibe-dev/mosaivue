# Automation and external controls

The optional bridge connects one wall to an MQTT broker. Home Assistant can discover its health sensors and buttons. GPIO and HDMI-CEC can trigger the same named actions without a broker. Each action either focuses one camera for a limited time or restores the wall. All playback operations still use the renderer.

## Configure the bridge

1. Under **Access** issue a control key. For a monitoring-only bridge, use a status key and leave the action map empty.
2. Use **API docs** to get the camera ID from `GET /api/v1/cameras`. Use the ID of a saved camera. Never put an RTSP URL into a topic.
3. Create `/etc/mosaivue/automation.json` with the following structure. Replace the example host and ID. Choose a distinct wall name for each installation.

```json
{
  "wall": "kitchen",
  "api": "http://127.0.0.1:8080",
  "broker": "mqtt.example.org",
  "port": 8883,
  "tls": true,
  "home_assistant": true,
  "actions": {
    "doorbell": {"action": "focus", "camera_id": "REPLACE_WITH_CAMERA_ID", "duration_seconds": 30},
    "back": {"action": "restore"}
  }
}
```

4. Create `/etc/mosaivue/automation.env` with the following fields. Keep both files readable only by root and the mosaivue group. Change the key before it expires.

```text
MOSAIVUE_INTEGRATION_KEY=REPLACE_WITH_KEY
MQTT_USERNAME=REPLACE_WITH_USER
MQTT_PASSWORD=REPLACE_WITH_PASSWORD
```

5. Enable the bridge on a systemd installation.

```bash
sudo chown root:mosaivue /etc/mosaivue/automation.{json,env}
sudo chmod 0640 /etc/mosaivue/automation.{json,env}
sudo systemctl enable --now mosaivue-automation.service
sudo journalctl -u mosaivue-automation -n 30
```

Restart the automation service after editing its configuration. On a custom installation prefix, replace `/opt/mosaivue` in the examples.

## MQTT and Home Assistant

- `mosaivue/kitchen/status` carries aggregate JSON every 10 seconds. Compare `live` and `total` and allow a startup delay in outage alerts.
- `mosaivue/kitchen/availability` carries `online` or `offline`. This measures bridge communication with the appliance.
- `mosaivue/kitchen/event` accepts a configured action name as a plain text message. Publish `doorbell` to focus or `back` to restore. Use non-retained events. The bridge ignores retained replay on subscription.
- With MQTT discovery enabled, Home Assistant receives state, live and total sensors plus one button per action. The discovery prefix is `homeassistant`. Configure the MQTT integration on the same broker and limit event publishers to trusted controllers. Remove obsolete retained discovery configurations when retiring buttons or renaming a wall.

Example Home Assistant automation action for an existing doorbell trigger

```yaml
actions:
  - action: mqtt.publish
    data:
      topic: mosaivue/kitchen/event
      payload: doorbell
      retain: false
```

## External inputs

**Stream Deck** can publish the same plain text events using an MQTT action. A local launcher with the key in its environment can also run `/opt/mosaivue/current/.venv/bin/mosaivue-automation --trigger doorbell`. A REST button may use the [control API](live-and-automation.md) directly. No proprietary plug-in is bundled.

**GPIO** is opt-in. Install the OS `python3-gpiozero` package when the appliance interpreter can import it, grant the service account access to the relevant GPIO device and add `"gpio": {"17":"doorbell","27":"back"}` to the JSON. Keys are BCM pin numbers for gpiozero buttons. Check the board pin assignments before enabling this input.

**HDMI-CEC** needs the optional `cec-utils` package, a compatible adapter and service access to it. Add `"cec":{"select":"doorbell","exit":"back"}` to the JSON. Use the lowercase button names reported by your adapter. The bridge starts a single cec-client process and reads key events.

Omit `broker` to run local inputs only. Hardware input adapters and interaction with a real Home Assistant instance still require lab verification. The broker and discovery payloads have been exercised using local Mosquitto.
