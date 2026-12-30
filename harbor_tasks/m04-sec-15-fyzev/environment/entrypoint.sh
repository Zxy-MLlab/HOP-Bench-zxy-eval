#!/usr/bin/env bash
set -euo pipefail
python3 /opt/apigw_stream/apigw_daemon.py \
  --host 127.0.0.1 \
  --port 9055 \
  --state-dir /var/lib/apigw_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9055/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
