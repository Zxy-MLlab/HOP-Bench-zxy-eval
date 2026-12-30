#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/mtp_ho /var/log/hop /workspace/work
chown -R root:root /var/lib/mtp_ho /var/log/hop
chmod -R 700 /var/lib/mtp_ho /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/mtp_ho/service/mtp_daemon.py \
  --host 127.0.0.1 \
  --port 8981 \
  --db /var/lib/mtp_ho/mtp.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/mtp_daemon.stdout 2>/var/log/hop/mtp_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8981/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
