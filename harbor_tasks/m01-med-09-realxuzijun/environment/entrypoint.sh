#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/lib/onc_trial /var/log/hop
chmod 0700 /var/lib/onc_trial /var/log/hop

python3 -B /opt/onc_trial/onc_trial_daemon.py \
  --host 127.0.0.1 \
  --port 9009 \
  --state-dir /var/lib/onc_trial \
  --log-dir /var/log/hop \
  >/var/log/hop/onc_trial_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9009/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
