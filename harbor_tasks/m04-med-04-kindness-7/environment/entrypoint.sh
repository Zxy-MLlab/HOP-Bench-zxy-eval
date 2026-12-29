#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/abx_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/abx_stream /var/log/hop
chmod 700 /var/lib/abx_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/abx_stream/service/abx_stream_svc.py \
  --host 127.0.0.1 \
  --port 9039 \
  --state-dir /var/lib/abx_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/abx_stream.stdout 2>/var/log/hop/abx_stream.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9039/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
