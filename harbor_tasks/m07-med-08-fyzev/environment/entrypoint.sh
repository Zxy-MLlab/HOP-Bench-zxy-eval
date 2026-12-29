#!/usr/bin/env bash
set -euo pipefail
python3 /opt/ae_lock/ae_lock_svc.py \
  --host 127.0.0.1 \
  --port 8991 \
  --state-dir /var/lib/ae_lock \
  --log-dir /var/log/hop \
  >/var/log/hop/ae_lock.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8991/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
