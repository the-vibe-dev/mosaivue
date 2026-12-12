# Mosaivue roadmap

## 0.2.0b1 development

| Area | Implemented | Validation still needed |
| --- | --- | --- |
| Wall operation | Saved and applied generations, playback acceptance, rollback, playlist resume and coordinated rotation | Cold boot, camera interruption and physical playback |
| Viewing and controls | Browser live view, snapshot fallback, accounts, activity, local API docs and editor improvements | Browser and codec coverage under simultaneous HDMI load |
| Displays | X11 output configuration, separate screen instances, optional reflow and OMX crop and labels | HDMI modes, color, overscan, blanking and Pi overlays |
| Cameras and automation | Passive announcements, ONVIF Media2 and PTZ controls, MQTT, Home Assistant discovery and external inputs | Vendor cameras, physical PTZ, CEC, GPIO and controller integration |
| Installation and recovery | Runtime constraints, package inventories, encrypted appliance backups and failed-upgrade recovery | Distribution CI, reboot and restoration on each appliance |
| Release preparation | Source and Debian packaging, checksums, provenance workflow and hardware evidence checks | Published artifact attestation and verification after qualification |

## Next milestone

Follow the [hardware test plan](docs/hardware-test-plan.md) on Pi 3, Pi 4 and Ubuntu. Each needs a clean observation of at least 24 hours on the same candidate. Keep 72-hour endurance runs and ROCK Pi and Pi 5 results as additional coverage. See [build verification](BUILD-VERIFICATION.md) for the limits of the software tests.

Longer-term work includes fleet management, broader codec support and independent direct DRM outputs. Revisit a native renderer if measurements show a playback requirement the current backends cannot meet.

## Completed in b5

Atomic guarded layout saves, UUID-aware activation/restore, metadata revision tokens, recoverable reload/save-copy conflicts, complete display-profile assignment/editing, profile-aware schematics and explicit referenced-profile deletion are implemented. Decoder policy now uses serialized atomic writes, exact verified-choice retention, retryable source-bound persistence and retention after installer probe failure. The sampler/analyzer separates source/output runs and rotating counters. See the [changelog](CHANGELOG.md) and [build verification](BUILD-VERIFICATION.md); detailed review findings are retained locally outside Git.

Earlier onboarding, schedules, templates, configuration integrity, typed settings, bounded previews, mobile controls, renderer recovery and installer corrections remain included. Supplied b4 evidence now includes eight browser workflows, Pi 3 reboot recovery, and visually confirmed Ubuntu/ROCK Pi output. The final-source 24h observations had no completed result in the upload. These observations support b4, not automatic b5 qualification.
