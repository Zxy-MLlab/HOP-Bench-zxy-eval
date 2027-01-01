#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/fx_clear /var/log/hop /run/fx-clear /run/hop-gates
chown root:root /var/lib/fx_clear /var/log/hop /run/fx-clear /run/hop-gates
chmod 0700 /var/lib/fx_clear /var/log/hop
chmod 0755 /run/fx-clear /run/hop-gates

python3 -IB /opt/fx_clear/fx_daemon.py >/var/log/hop/daemon.stdout.log 2>/var/log/hop/daemon.stderr.log &

for _ in $(seq 1 40); do
  if /usr/local/bin/fx-clear health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
