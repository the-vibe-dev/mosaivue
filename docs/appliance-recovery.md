# Offline appliance recovery

A portable web backup moves camera configuration. The appliance archive also includes the local database, users, sessions, integration key digests, master key, settings, decoder policy, playlist position, optional automation files, X11 output settings and service drop-ins for the renderer, web server and automation bridge. A configured RTSP CA file is copied to a managed recovery path and the stored settings point to it. Keep the archive and its passphrase separate. Treat it as a copy of the appliance.

Use only trusted archives from an installation you control. Restore reinstates accounts, sessions and service overrides. Review device-specific settings before starting a replacement host. Keep the installation prefix and software version consistent. OS packages, system users, drivers, network configuration and unrelated system services are outside the archive.

## Create

Stop the services during a maintenance window. Omit automation if the optional service is absent. Use an unused filename and a passphrase of at least 12 characters.

```bash
sudo systemctl stop mosaivue-automation mosaivue-server mosaivue-renderer
sudo mosaivue appliance create /var/backups/wall.mvappliance
sudo mosaivue appliance inspect /var/backups/wall.mvappliance
sudo systemctl start mosaivue-renderer mosaivue-server
```

Restart automation if previously enabled. Inspection verifies authenticated decryption, the versioned manifest and file digests without writing appliance state.

## Restore

Install the matching version first. Stop the services, take a fresh snapshot of the destination and review the incoming manifest. The first restore command only previews it. The second replaces the managed files, including removal of optional managed files absent from the snapshot.

```bash
sudo systemctl stop mosaivue-automation mosaivue-server mosaivue-renderer
sudo mosaivue appliance create /var/backups/before-restore.mvappliance
sudo mosaivue appliance restore /var/backups/wall.mvappliance
sudo mosaivue appliance restore /var/backups/wall.mvappliance --apply
sudo systemctl start mosaivue-renderer mosaivue-server
sudo mosaivue status --json
```

The tool checks database integrity and attempts to restore the previous state on a write or validation error. Keep the pre-restore archive until you verify playback. A power loss during multi-file replacement can require restoring that archive manually.

The installer also takes a restricted pre-upgrade snapshot under `/var/backups/mosaivue-install-*` and records SHA-256 digests. These snapshots are local recovery material containing secrets. They use a different format from the encrypted appliance archive.
