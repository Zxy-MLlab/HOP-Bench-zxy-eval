#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 -B /opt/lab_2pc/lab_2pc_svc.py \
  --host 127.0.0.1 \
  --port 9025 \
  --db-path /var/lib/lab_2pc/lab_courier.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &

for _ in $(seq 1 50); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9025/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
