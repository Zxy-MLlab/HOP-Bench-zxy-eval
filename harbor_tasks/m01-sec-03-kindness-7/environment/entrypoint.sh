#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/lib/fw_bucket /var/log/hop
chmod 0700 /var/lib/fw_bucket /var/log/hop

python3 -B /opt/fw_bucket/fw_bucket_service.py \
  --host 127.0.0.1 \
  --port 9011 \
  --db /var/lib/fw_bucket/ratelimit.db \
  --log-dir /var/log/hop \
  --gate-dir /run/hop-gates \
  >/var/log/hop/fw_bucket.stdout.log 2>&1 &

for _ in $(seq 1 60); do
  if /usr/local/bin/fw-bucket-cli health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
