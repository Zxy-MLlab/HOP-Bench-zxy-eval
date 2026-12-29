#!/usr/bin/env bash
set -euo pipefail
python3 /opt/waf_push/waf_push_svc.py \
  --host 127.0.0.1 \
  --port 8997 \
  --state-dir /var/lib/waf_push \
  --log-dir /var/log/hop \
  >/var/log/hop/waf_push.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8997/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
