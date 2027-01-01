#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/corridor_loop/corridor_service.py \
  --host 127.0.0.1 \
  --port 9003 \
  --db /var/lib/corridor_loop/corridor.db \
  --log-dir /var/log/hop \
  --collateral-csv /opt/corridor_loop/corridor_collateral_schedule.csv \
  >/var/log/hop/corridor_service.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9003/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
