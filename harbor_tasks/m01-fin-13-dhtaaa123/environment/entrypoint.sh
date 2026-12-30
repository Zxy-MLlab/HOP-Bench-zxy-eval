#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/cat_reins/cat_reins_server.py \
  --host 127.0.0.1 \
  --port 9005 \
  --db /var/lib/cat_reins/reinsurance.db \
  --log-dir /var/log/hop \
  >/var/log/hop/cat_reins_server.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9005/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
