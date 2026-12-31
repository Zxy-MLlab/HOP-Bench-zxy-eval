#!/usr/bin/env bash
set -euo pipefail

python3 /opt/fx_gate/fx_gateway.py \
  --host 127.0.0.1 \
  --port 8970 \
  --db /var/lib/fx_gate/treasury.db \
  --log-dir /var/log/hop \
  >/var/log/hop/fx_gateway.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:8970/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
