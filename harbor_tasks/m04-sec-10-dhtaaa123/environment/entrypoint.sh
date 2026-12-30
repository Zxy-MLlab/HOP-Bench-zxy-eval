#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/drrpc /var/log/hop /workspace/work
chown -R root:root /var/lib/drrpc /var/log/hop
chmod 700 /var/lib/drrpc /var/log/hop
chown -R agent:agent /workspace

python3 /opt/drrpc/service/dr_billing_daemon.py \
  --host 127.0.0.1 \
  --port 8953 \
  --state-dir /var/lib/drrpc \
  --log-dir /var/log/hop \
  >/var/log/hop/daemon.stdout 2>/var/log/hop/daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8953/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
