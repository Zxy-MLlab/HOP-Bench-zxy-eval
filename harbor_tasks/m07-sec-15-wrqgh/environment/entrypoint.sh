#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/siem_gate /var/log/hop /workspace/work
chown -R root:root /var/lib/siem_gate /var/log/hop
chmod -R 700 /var/lib/siem_gate /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/siem_gate/service/siem_server.py \
  --host 127.0.0.1 \
  --port 8999 \
  --db /var/lib/siem_gate/siem_gate.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/siem_server.stdout 2>/var/log/hop/siem_server.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8999/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
