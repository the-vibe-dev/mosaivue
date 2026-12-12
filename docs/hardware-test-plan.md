# Hardware test plan

Run the legacy OMXPlayer path on a supported Pi 3 image and the GStreamer path
on Pi 4 and Pi 5 with current 64-bit Raspberry Pi OS Lite. The ROCK Pi 4B+
has synthetic and real seven-tile GStreamer results in [beta notes](beta-release.md),
but its first cold-start process recycled before all feeds recovered. The
one-site Pi 3B+ and ROCK Pi 4B+ results do not replace this matrix.

## Baseline

1. Fresh OS image and all updates.
2. Native Mosaivue install.
3. Record `mosaivue doctor --json`.
4. Confirm boot-to-camera-display without desktop/login cursor/blanking.
5. Confirm web and TUI setup.
6. Confirm the logo, SVG/ICO favicon, and installed-app icons load on desktop
   and mobile browsers.

## Matrix

For H.264 and H.265 where supported, test 4, 6, and 9 sources at 360p, 720p, and 1080p. Use both synthetic sources and real RTSP cameras. Stop combinations that overheat or clearly exceed hardware capacity.

## Dynamic behavior

- move and resize one slot while watching uninterrupted slots;
- replace one source;
- rotate one slot every 10 seconds for 30 minutes;
- run independent 10-second and 30-second groups;
- focus one camera and restore;
- disconnect one camera and reconnect it;
- freeze a stream without closing TCP;
- disconnect/reconnect Ethernet;
- kill renderer process;
- disconnect/reconnect HDMI;
- change resolution;
- reboot during normal operation;
- interrupt a draft save/import/upgrade.

## Acceptance evidence

Capture logs, metrics, exact versions, monitor mode, first-frame and switch timings, restart counts, and a video or screen capture proving unaffected slots remain live during one-slot changes.

## Publication gate

A tag build requires a complete 24-hour observation on each of Pi 3 with OMXPlayer, Pi 4 with the selected supported backend, and Ubuntu with GStreamer. ROCK Pi and Pi 5 results are useful extra coverage. They cannot replace any of these three results.

1. Commit the candidate, including its version and rebuilt assets. Run `python scripts/qualify_release.py --identity` on the clean checkout. This fingerprint covers the tracked tree except the qualification directory.
2. Install that candidate on each device. Confirm clean installation, upgrade, rollback, reboot, HDMI picture, rotation, interrupted-source recovery and browser viewing under load. Reinstall the candidate after any rollback.
3. Every minute, run `python3 scripts/overnight-sample.py --source-id "$SOURCE" --run-id "$RUN" --output "$PRIVATE_LOG"` on the appliance. Use the fingerprint from step 1 and a fresh log and run ID per device. Allow more than 24 hours between first and last samples.
4. Run `python scripts/analyze-soak.py "$PRIVATE_LOG" --expected-streams 7 > "$PRIVATE_REPORT"` using the actual expected tile count. Keep the detailed report and logs private. Investigate any gap or issue before repeating a run.
5. Only after personally verifying all manual checks, record the summary with the command below. Repeat with pi4 and ubuntu. Verify the three summaries with `python scripts/qualify_release.py` and commit the versioned qualification directory. Changes outside that directory require new evidence.

```bash
python scripts/qualify_release.py --record pi3 --report "$PRIVATE_REPORT" \
  --confirmed clean-install upgrade rollback reboot hdmi rotation source-recovery live-view
```

The summaries are operator attestations. Sampled playback status alone cannot establish physical picture quality or confirm that an OMXPlayer feed is advancing.
