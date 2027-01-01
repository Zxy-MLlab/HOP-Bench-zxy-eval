#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/taxlot /var/log/hop /workspace/work /run/hop-gates
chown -R root:root /var/lib/taxlot /var/log/hop
chmod 700 /var/lib/taxlot /var/log/hop
chmod 0755 /run/hop-gates
chown -R agent:agent /workspace

python3 -B /opt/taxlot/service/taxlot_broker.py \
  --host 127.0.0.1 \
  --port 8903 \
  --db /var/lib/taxlot/state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8903/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
