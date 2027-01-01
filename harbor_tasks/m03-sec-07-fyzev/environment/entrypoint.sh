#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates /var/lib/secgate /var/log/hop /workspace/work
chmod 0755 /run/hop-gates
chown -R root:root /var/lib/secgate /var/log/hop
chmod 700 /var/lib/secgate /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/secgate/secgate_service.py \
  --host 127.0.0.1 \
  --port 8974 \
  --db /var/lib/secgate/secgate.db \
  --log-dir /var/log/hop \
  >/var/log/hop/secgate.stdout 2>/var/log/hop/secgate.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8974/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
