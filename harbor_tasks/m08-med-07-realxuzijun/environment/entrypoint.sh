#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/nicu_shift /var/log/hop /workspace/work
chown -R root:root /var/lib/nicu_shift /var/log/hop
chmod -R 700 /var/lib/nicu_shift /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/nicu_shift/service/nicu_daemon.py \
  --host 127.0.0.1 \
  --port 8979 \
  --db /var/lib/nicu_shift/nicu_shift.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/nicu_daemon.stdout 2>/var/log/hop/nicu_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8979/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
