#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/lib/ioc_2pc /var/log/hop

python3 -B /opt/ioc_2pc/ioc_http_daemon.py \
  --host 127.0.0.1 \
  --port 9030 \
  --wal-path /var/lib/ioc_2pc/ioc_wal.ndjson \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &

for _ in $(seq 1 50); do
  if python3 -B -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9030/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
