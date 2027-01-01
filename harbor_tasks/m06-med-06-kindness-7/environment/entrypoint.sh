#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
python3 -B /opt/cssd_wal/cssd_http_daemon.py \
  --host 127.0.0.1 \
  --port 9023 \
  --wal-path /var/lib/cssd_wal/release_wal.ndjson \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9023/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
