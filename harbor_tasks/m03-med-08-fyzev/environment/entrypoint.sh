#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/ehr_guard/ehr_daemon.py \
  --host 127.0.0.1 \
  --port 8971 \
  --db /var/lib/ehr_guard/cohorts.db \
  --log-dir /var/log/hop \
  >/var/log/hop/ehr_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:8971/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
