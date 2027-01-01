#!/bin/bash
set -euo pipefail
mkdir -p /run/hop-gates
chmod 0755 /run/hop-gates
mkdir -p /var/lib/lab /var/log/hop
chown -R root:root /var/lib/lab /var/log/hop
chmod 0700 /var/lib/lab /var/log/hop

python3 -I /opt/pathology/pathology_daemon.py >/var/log/hop/daemon.stdout.log 2>/var/log/hop/daemon.stderr.log &
for _ in $(seq 1 40); do
  if python3 -I -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8792/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done
exec "$@"
