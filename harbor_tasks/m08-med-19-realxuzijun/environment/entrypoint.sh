#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/path_chain /var/log/hop /workspace/work
chown -R root:root /var/lib/path_chain /var/log/hop
chmod -R 700 /var/lib/path_chain /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/path_chain/service/path_server.py \
  --host 127.0.0.1 \
  --port 8984 \
  --db /var/lib/path_chain/path_chain.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/path_server.stdout 2>/var/log/hop/path_server.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8984/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
