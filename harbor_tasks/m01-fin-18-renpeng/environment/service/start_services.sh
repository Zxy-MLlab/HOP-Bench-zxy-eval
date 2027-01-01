#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/refund-desk /var/log/hop /run/hop-gates
chown root:root /var/lib/refund-desk /var/log/hop
chmod 0700 /var/lib/refund-desk /var/log/hop
chmod 0755 /run/hop-gates
python3 -IB /opt/refund-desk/service/clearing_server.py &
for _ in $(seq 1 50); do
  curl -sf http://127.0.0.1:8792/health >/dev/null 2>&1 && break
  sleep 0.1
done
exec "$@"
