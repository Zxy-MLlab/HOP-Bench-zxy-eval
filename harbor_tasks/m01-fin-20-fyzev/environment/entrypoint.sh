#!/bin/bash
set -euo pipefail

mkdir -p /var/lib/carbon_clearing /var/log/hop /run/hop-gates /run/carbon-clearing
chown -R root:root /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop
chmod 0700 /opt/carbon_clearing /var/lib/carbon_clearing /var/log/hop
chmod 0755 /run/hop-gates /run/carbon-clearing

python3 -IB /opt/carbon_clearing/clearing_daemon.py &

for _ in $(seq 1 50); do
  if /usr/local/bin/carbon-cli health >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
