#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/liq_sweep /var/log/hop /workspace/work
chown -R root:root /var/lib/liq_sweep /var/log/hop
chmod -R 700 /var/lib/liq_sweep /var/log/hop
chown -R agent:agent /workspace

python3 /opt/liq_sweep/service/liq_sweep_daemon.py \
  --host 127.0.0.1 \
  --port 8977 \
  --db /var/lib/liq_sweep/liq_sweep.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/liq_sweep.stdout 2>/var/log/hop/liq_sweep.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8977/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
