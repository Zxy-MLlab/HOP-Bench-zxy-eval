#!/usr/bin/env bash
set -euo pipefail
python3 /opt/iam_stream/iam_daemon.py \
  --host 127.0.0.1 \
  --port 9050 \
  --state-dir /var/lib/iam_stream \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9050/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
