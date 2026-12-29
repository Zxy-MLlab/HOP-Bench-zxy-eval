#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/k8s_rot /var/log/hop /workspace/work
chown -R root:root /var/lib/k8s_rot /var/log/hop
chmod 700 /var/lib/k8s_rot /var/log/hop
chown -R agent:agent /workspace

python3 /opt/k8s_rot/rotation_gate.py \
  --host 127.0.0.1 \
  --port 8974 \
  --db /var/lib/k8s_rot/k8s_secrets.db \
  --log-dir /var/log/hop \
  >/var/log/hop/k8s_rot.stdout 2>/var/log/hop/k8s_rot.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8974/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
