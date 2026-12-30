#!/usr/bin/env bash
set -euo pipefail
python3 /opt/etf_cert/etf_cert_daemon.py \
  --host 127.0.0.1 \
  --port 8990 \
  --state-dir /var/lib/etf_cert \
  --log-dir /var/log/hop \
  >/var/log/hop/etf_cert.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8990/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
