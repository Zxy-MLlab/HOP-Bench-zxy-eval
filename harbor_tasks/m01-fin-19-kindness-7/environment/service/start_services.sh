#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/dispute-desk /var/log/hop /run/hop-gates
chmod 0700 /var/lib/dispute-desk /var/log/hop
chmod 0755 /run/hop-gates
python3 -IB /opt/dispute-desk/service/waterfall_httpd.py &
for _ in $(seq 1 50); do
  curl -sf http://127.0.0.1:8794/health >/dev/null 2>&1 && break
  sleep 0.1
done
exec "$@"
