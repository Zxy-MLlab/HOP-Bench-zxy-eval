#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/rpm_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/rpm_stream /var/log/hop
chmod -R 700 /var/lib/rpm_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/rpm_stream/service/rpm_daemon.py \
  --host 127.0.0.1 \
  --port 9046 \
  --state-dir /var/lib/rpm_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/rpm_daemon.stdout 2>/var/log/hop/rpm_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9046/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
