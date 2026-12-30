#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/soc_loop/soc_daemon.py \
  --host 127.0.0.1 \
  --port 9014 \
  --db /var/lib/soc_loop/soc_triage.db \
  --log-dir /var/log/hop \
  >/var/log/hop/soc_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9014/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
