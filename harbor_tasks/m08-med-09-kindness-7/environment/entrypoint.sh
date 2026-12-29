#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/chemo_cont /var/log/hop /workspace/work
chown -R root:root /var/lib/chemo_cont /var/log/hop
chmod -R 700 /var/lib/chemo_cont /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/chemo_cont/service/chemo_server.py \
  --host 127.0.0.1 \
  --port 8980 \
  --db /var/lib/chemo_cont/chemo.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/chemo_server.stdout 2>/var/log/hop/chemo_server.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8980/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
