#!/bin/bash
set -euo pipefail
mkdir -p /run/hop-gates /var/log/hop /var/lib/clrcorr
chmod 0755 /run/hop-gates
chmod 0700 /var/log/hop /var/lib/clrcorr
chown root:root /var/log/hop /var/lib/clrcorr

python3 -I /opt/hop/service/crash_recovery_srv.py \
  --host 127.0.0.1 \
  --port 8825 \
  --state-dir /var/lib/clrcorr \
  --log-dir /var/log/hop \
  >/var/log/hop/server.stdout.log 2>/var/log/hop/server.stderr.log &

for _ in $(seq 1 50); do
  if python3 -I -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8825/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
