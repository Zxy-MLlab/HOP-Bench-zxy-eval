#!/bin/bash
set -euo pipefail
mkdir -p /logs/hop /var/lib/outidx
chmod 0700 /logs/hop /var/lib/outidx
python3 -I /opt/hop/service/server.py --host 127.0.0.1 --port 8827 --db /var/lib/outidx/outidx.db --log-dir /logs/hop >/logs/hop/server.stdout.log 2>/logs/hop/server.stderr.log &
for _ in $(seq 1 40); do
  if python3 -I -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8827/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
