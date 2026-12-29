#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/ssi_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/ssi_stream /var/log/hop
chmod -R 700 /var/lib/ssi_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/ssi_stream/service/ssi_stream_svc.py \
  --host 127.0.0.1 \
  --port 9043 \
  --state-dir /var/lib/ssi_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/ssi_stream.stdout 2>/var/log/hop/ssi_stream.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9043/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
