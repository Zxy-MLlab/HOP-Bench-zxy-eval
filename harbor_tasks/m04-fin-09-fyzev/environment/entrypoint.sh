#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/fx_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/fx_stream /var/log/hop
chmod 700 /var/lib/fx_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/fx_stream/service/fx_stream_svc.py \
  --host 127.0.0.1 \
  --port 9032 \
  --state-dir /var/lib/fx_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/fx_stream.stdout 2>/var/log/hop/fx_stream.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9032/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
