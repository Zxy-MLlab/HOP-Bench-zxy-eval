#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/grants_wal /var/log/hop /run/hop-gates
chmod 0700 /var/lib/grants_wal /var/log/hop
chmod 0755 /run/hop-gates
python3 -I /opt/hop/service/grants_httpd.py >/var/log/hop/server.stdout.log 2>/var/log/hop/server.stderr.log &
for _ in $(seq 1 40); do
  if python3 -I -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8791/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
exec "$@"
