#!/usr/bin/env bash
# Run only in a disposable container with the just-installed test wall.
set -euo pipefail
[[ "$EUID" == 0 && -f /.mosaivue-install-test && -f /.dockerenv ]] || {
  echo 'This fixture needs a disposable Docker test installation.' >&2
  exit 2
}
cd /work
before="$(readlink -f /opt/mosaivue/current)"
db=/var/lib/mosaivue/mosaivue.db
sqlite3 "$db" 'CREATE TABLE mv_rollback_probe(v INTEGER); INSERT INTO mv_rollback_probe VALUES(101);'
sha256sum /etc/mosaivue/master.key /etc/mosaivue/config.json >/tmp/baseline
sed '/^CURRENT_CHANGED=1$/a sqlite3 /var/lib/mosaivue/mosaivue.db "DROP TABLE mv_rollback_probe"; echo forced-failure >&2; exit 22' installer/install-local.sh >installer/test-fail.sh
if bash installer/test-fail.sh --skip-packages --non-interactive --no-start >/tmp/failure.log 2>&1; then
  echo "Expected failed update" >&2
  exit 1
fi
grep -q forced-failure /tmp/failure.log
test "$(readlink -f /opt/mosaivue/current)" = "$before"
test "$(sqlite3 "$db" 'SELECT max(v) FROM mv_rollback_probe;')" = 101
sha256sum --check /tmp/baseline >/dev/null
echo "Rollback verified"
unlink installer/test-fail.sh
bash installer/install-local.sh --skip-packages --non-interactive --no-start >/tmp/upgrade.log 2>&1
test "$(readlink -f /opt/mosaivue/current)" != "$before"
sha256sum --check /tmp/baseline >/dev/null
test "$(sqlite3 "$db" 'SELECT max(v) FROM mv_rollback_probe;')" = 101
runuser -u mosaivue -- /usr/local/bin/mosaivue version
echo "Upgrade verified"
