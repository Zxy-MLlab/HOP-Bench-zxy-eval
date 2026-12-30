#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/mesh_pub /var/log/hop /workspace/work
chown -R root:root /var/lib/mesh_pub /var/log/hop
chmod -R 700 /var/lib/mesh_pub /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/mesh_pub/service/mesh_daemon.py \
  --host 127.0.0.1 \
  --port 8998 \
  --db /var/lib/mesh_pub/mesh_pub.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/mesh_daemon.stdout 2>/var/log/hop/mesh_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8998/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
