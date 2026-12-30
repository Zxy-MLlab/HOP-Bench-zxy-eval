#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/az_failover /var/log/hop /workspace/work
chown -R root:root /var/lib/az_failover /var/log/hop
chmod -R 700 /var/lib/az_failover /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/az_failover/service/failover_server.py \
  --host 127.0.0.1 \
  --port 8993 \
  --db /var/lib/az_failover/failover.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/failover_server.stdout 2>/var/log/hop/failover_server.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8993/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
