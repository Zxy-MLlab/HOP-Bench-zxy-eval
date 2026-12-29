#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/fxwire /var/log/hop /workspace/work
chown -R root:root /var/lib/fxwire /var/log/hop
chmod 750 /var/lib/fxwire /var/log/hop
chown -R agent:agent /workspace

python3 /opt/fxwire/service/wire_gateway.py \
  --host 127.0.0.1 \
  --port 8901 \
  --db /var/lib/fxwire/state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8901/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
