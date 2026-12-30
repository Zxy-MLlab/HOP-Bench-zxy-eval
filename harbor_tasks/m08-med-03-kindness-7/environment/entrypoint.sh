#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/sepsis /var/log/hop /workspace/work
chown -R root:root /var/lib/sepsis /var/log/hop
chmod 700 /var/lib/sepsis /var/log/hop
chown -R agent:agent /workspace

python3 /opt/sepsis/service/sepsis_handoff.py \
  --host 127.0.0.1 \
  --port 8964 \
  --db /var/lib/sepsis/sepsis.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/sepsis.stdout 2>/var/log/hop/sepsis.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8964/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
