#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/fee_stream /var/log/hop /workspace/work
chown -R root:root /var/lib/fee_stream /var/log/hop
chmod 700 /var/lib/fee_stream /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/fee_stream/service/fee_stream_svc.py \
  --host 127.0.0.1 \
  --port 9037 \
  --state-dir /var/lib/fee_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/fee_stream.stdout 2>/var/log/hop/fee_stream.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9037/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
