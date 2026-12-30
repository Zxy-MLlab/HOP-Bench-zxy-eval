#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/trial_slot/trial_service.py \
  --host 127.0.0.1 \
  --port 9009 \
  --db /var/lib/trial_slot/trial_slots.db \
  --log-dir /var/log/hop \
  >/var/log/hop/trial_service.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9009/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
