#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/fwcab /var/log/hop /workspace/work
chown -R root:root /var/lib/fwcab /var/log/hop
chmod 750 /var/lib/fwcab /var/log/hop
chown -R agent:agent /workspace

python3 /opt/fwcab/service/firewall_cab.py \
  --host 127.0.0.1 \
  --port 8912 \
  --db /var/lib/fwcab/state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8912/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
