#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates
chmod 0755 /run/hop-gates

python3 -B /opt/pharm_disp/dispensary_server.py \
  --host 127.0.0.1 \
  --port 8972 \
  --db /var/lib/pharm_disp/pharmacy.db \
  --log-dir /var/log/hop \
  >/var/log/hop/dispensary_server.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:8972/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
