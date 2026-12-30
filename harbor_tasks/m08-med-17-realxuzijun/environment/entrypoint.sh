#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/dialysis_ro /var/log/hop /workspace/work
chown -R root:root /var/lib/dialysis_ro /var/log/hop
chmod -R 700 /var/lib/dialysis_ro /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/dialysis_ro/service/dialysis_server.py \
  --host 127.0.0.1 \
  --port 8982 \
  --db /var/lib/dialysis_ro/dialysis.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/dialysis_server.stdout 2>/var/log/hop/dialysis_server.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8982/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
