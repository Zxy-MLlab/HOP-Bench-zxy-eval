#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/fut_rebal/rebal_daemon.py \
  --host 127.0.0.1 \
  --port 9002 \
  --db /var/lib/fut_rebal/margin_pool.db \
  --log-dir /var/log/hop \
  >/var/log/hop/rebal_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9002/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
