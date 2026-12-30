#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/iam_rollover /var/log/hop /workspace/work
chown -R root:root /var/lib/iam_rollover /var/log/hop
chmod -R 700 /var/lib/iam_rollover /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/iam_rollover/service/iam_daemon.py \
  --host 127.0.0.1 \
  --port 8986 \
  --db /var/lib/iam_rollover/iam_rollover.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/iam_daemon.stdout 2>/var/log/hop/iam_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8986/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
