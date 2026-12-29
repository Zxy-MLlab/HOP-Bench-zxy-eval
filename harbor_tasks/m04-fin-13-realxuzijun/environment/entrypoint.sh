#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/imb_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/imb_stream /var/log/hop
chmod 700 /var/lib/imb_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/imb_stream/service/imb_stream_svc.py \
  --host 127.0.0.1 \
  --port 9036 \
  --state-dir /var/lib/imb_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/imb_stream.stdout 2>/var/log/hop/imb_stream.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9036/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
