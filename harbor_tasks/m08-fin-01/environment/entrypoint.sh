#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/nostro /var/log/hop /workspace/work
chown -R root:root /var/lib/nostro /var/log/hop
chmod 700 /var/lib/nostro /var/log/hop
chown -R agent:agent /workspace

python3 /opt/nostro/service/nostro_svc.py \
  --host 127.0.0.1 \
  --port 8961 \
  --db /var/lib/nostro/nostro.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/nostro.stdout 2>/var/log/hop/nostro.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8961/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
