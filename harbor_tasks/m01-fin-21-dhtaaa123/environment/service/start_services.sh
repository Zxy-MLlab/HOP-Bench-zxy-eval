#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/yc-desk /var/log/hop /run/hop-gates
chown root:root /var/lib/yc-desk /var/log/hop
chmod 0700 /var/lib/yc-desk /var/log/hop
chmod 0755 /run/hop-gates
python3 -IB /opt/yc-desk/service/yc_register_daemon.py &
for _ in $(seq 1 50); do
  curl -sf http://127.0.0.1:8798/health >/dev/null 2>&1 && break
  sleep 0.1
done
exec "$@"
