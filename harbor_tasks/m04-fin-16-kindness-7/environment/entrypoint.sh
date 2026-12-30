#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/whr_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/whr_stream /var/log/hop
chmod 700 /var/lib/whr_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/whr_stream/service/whr_daemon.py \
  --host 127.0.0.1 \
  --port 9038 \
  --state-dir /var/lib/whr_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/whr_stream.stdout 2>/var/log/hop/whr_stream.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9038/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
