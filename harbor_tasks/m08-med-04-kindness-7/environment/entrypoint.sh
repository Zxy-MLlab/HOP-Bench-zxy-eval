#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/transplant_ho /var/log/hop /workspace/work
chown -R root:root /var/lib/transplant_ho /var/log/hop
chmod -R 700 /var/lib/transplant_ho /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/transplant_ho/service/transplant_server.py \
  --host 127.0.0.1 \
  --port 8978 \
  --db /var/lib/transplant_ho/transplant.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/transplant_server.stdout 2>/var/log/hop/transplant_server.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8978/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
