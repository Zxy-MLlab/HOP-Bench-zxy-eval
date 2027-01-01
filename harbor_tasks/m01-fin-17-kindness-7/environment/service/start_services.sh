#!/bin/bash
set -euo pipefail

mkdir -p /var/lib/wire-desk /var/log/hop /run/hop-gates
chown root:root /var/lib/wire-desk /var/log/hop
chmod 0700 /var/lib/wire-desk /var/log/hop
chmod 0755 /run/hop-gates

python3 -IB /opt/wire-desk/service/wire_http_service.py &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8717/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
