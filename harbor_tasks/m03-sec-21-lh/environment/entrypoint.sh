#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/iamjit /var/log/hop /workspace/work
chown -R root:root /var/lib/iamjit /var/log/hop
chmod 750 /var/lib/iamjit /var/log/hop
chown -R agent:agent /workspace

python3 /opt/iamjit/service/iam_broker.py \
  --host 127.0.0.1 \
  --port 8909 \
  --db /var/lib/iamjit/state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8909/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
