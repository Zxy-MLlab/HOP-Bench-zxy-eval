#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/margin_roll /var/log/hop /workspace/work
chown -R root:root /var/lib/margin_roll /var/log/hop
chmod -R 700 /var/lib/margin_roll /var/log/hop
chown -R agent:agent /workspace

python3 /opt/margin_roll/service/margin_roll_daemon.py \
  --host 127.0.0.1 \
  --port 8976 \
  --db /var/lib/margin_roll/margin_roll.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/margin_roll.stdout 2>/var/log/hop/margin_roll.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8976/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
