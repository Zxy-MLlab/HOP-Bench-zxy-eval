#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/curve-desk /logs/hop /run/hop-gates
chmod 0700 /var/lib/curve-desk /logs/hop
chmod 0755 /run/hop-gates
python3 -IB /opt/curve-desk/service/curve_engine.py &
for _ in $(seq 1 40); do
  curl -sf http://127.0.0.1:8798/health >/dev/null 2>&1 && break
  sleep 0.1
done
exec "$@"
