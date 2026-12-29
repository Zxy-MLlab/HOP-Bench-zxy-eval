#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/k8s_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/k8s_stream /var/log/hop
chmod -R 700 /var/lib/k8s_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/k8s_stream/service/k8s_daemon.py \
  --host 127.0.0.1 \
  --port 9048 \
  --state-dir /var/lib/k8s_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/k8s_daemon.stdout 2>/var/log/hop/k8s_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9048/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
