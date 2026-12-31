#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 /opt/fw_bucket/fw_bucket_service.py \
  --host 127.0.0.1 \
  --port 9011 \
  --db /var/lib/fw_bucket/ratelimit.db \
  --log-dir /var/log/hop \
  >/var/log/hop/fw_bucket.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9011/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
