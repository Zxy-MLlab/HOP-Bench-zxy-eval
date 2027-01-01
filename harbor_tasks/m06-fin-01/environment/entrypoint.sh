#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/clr2pc /var/log/hop /workspace/work /run/hop-gates
chmod 0755 /run/hop-gates
chown -R root:root /var/lib/clr2pc /var/log/hop
chmod 700 /var/lib/clr2pc /var/log/hop
chown -R agent:agent /workspace

python3 /opt/clr2pc/service/clearing_2pc_daemon.py \
  --host 127.0.0.1 \
  --port 8963 \
  --db /var/lib/clr2pc/clearing.db \
  --log-dir /var/log/hop \
  >/var/log/hop/clr2pc.stdout 2>/var/log/hop/clr2pc.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8963/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
