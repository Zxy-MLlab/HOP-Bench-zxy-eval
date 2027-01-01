#!/bin/bash
set -euo pipefail
mkdir -p /run/hop-gates /run/adc-ipc /var/lib/pharmacy /var/log/hop
chmod 0755 /run/hop-gates /run/adc-ipc
chmod 0700 /var/lib/pharmacy /var/log/hop

python3 -I /opt/adc_service/server.py >/var/log/hop/server.stdout.log 2>/var/log/hop/server.stderr.log &
for _ in $(seq 1 40); do
  if /usr/local/bin/adc-cli health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
exec "$@"
