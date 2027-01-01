#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 -B /opt/lease_loop/lease_service.py \
  --host 127.0.0.1 \
  --port 9013 \
  --wal /var/lib/lease_loop/lease_wal.ndjson \
  --gate-state /var/lib/lease_loop/gate_state.json \
  --log-dir /var/log/hop \
  >/var/log/hop/lease_service.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9013/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
