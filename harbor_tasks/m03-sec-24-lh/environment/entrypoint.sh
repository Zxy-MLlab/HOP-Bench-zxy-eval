#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/lib/fwcab/audit_repo /var/log/hop /workspace/work
chown -R root:root /var/lib/fwcab /var/log/hop
chmod 700 /var/lib/fwcab /var/lib/fwcab/audit_repo /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/fwcab/service/cab_gateway.py \
  --host 127.0.0.1 \
  --port 8912 \
  --repo-dir /var/lib/fwcab/audit_repo \
  --state-file /var/lib/fwcab/gate_state.json \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8912/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
