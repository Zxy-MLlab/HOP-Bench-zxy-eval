#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/patch_ring /var/log/hop /workspace/work
chown -R root:root /var/lib/patch_ring /var/log/hop
chmod -R 700 /var/lib/patch_ring /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/patch_ring/service/patch_ring_server.py \
  --host 127.0.0.1 \
  --port 8987 \
  --db /var/lib/patch_ring/patch_ring.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/patch_ring.stdout 2>/var/log/hop/patch_ring.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8987/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
