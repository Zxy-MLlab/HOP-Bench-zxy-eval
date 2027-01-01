#!/bin/bash
set -euo pipefail

mkdir -p /run/hop-gates /run/archive-vault /var/lib/archive /var/log/hop
chmod 0755 /run/hop-gates /run/archive-vault
chmod 0700 /var/lib/archive /var/log/hop

PYTHONPATH=/opt/archive_vault python3 -IB /opt/archive_vault/archive_vault_daemon.py \
  >/var/log/hop/daemon.stdout.log 2>/var/log/hop/daemon.stderr.log &

for _ in $(seq 1 60); do
  if /usr/local/bin/archive-cli health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
