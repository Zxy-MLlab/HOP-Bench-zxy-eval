#!/bin/bash
set -euo pipefail
mkdir -p /logs/hop /var/lib/tierfee
chmod 0700 /logs/hop /var/lib/tierfee
python3 -I /opt/hop/service/ledger_http.py --host 127.0.0.1 --port 8822 --db /var/lib/tierfee/tierfee.db --log-dir /logs/hop >/logs/hop/server.stdout.log 2>/logs/hop/server.stderr.log &
for _ in $(seq 1 40); do
  if python3 -I -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8822/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
