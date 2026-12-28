#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/soctl /var/log/hop /workspace/work
chown -R root:root /var/lib/soctl /var/log/hop
chmod 700 /var/lib/soctl /var/log/hop
chown -R agent:agent /workspace

python3 /opt/soctl/service/soc_timeline_daemon.py \
  --host 127.0.0.1 \
  --port 8965 \
  --state-dir /var/lib/soctl \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/soctl.stdout 2>/var/log/hop/soctl.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8965/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
