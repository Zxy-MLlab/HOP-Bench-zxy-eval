#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates /var/lib/syndln /var/log/hop /workspace/work
chmod 0755 /run/hop-gates
chown -R root:root /var/lib/syndln /var/log/hop
chmod 750 /var/lib/syndln /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/syndln/service/covenant_desk.py \
  --host 127.0.0.1 \
  --port 8904 \
  --db /var/lib/syndln/state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8904/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
