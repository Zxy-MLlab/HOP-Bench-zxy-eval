#!/bin/bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/log/hop /var/lib/idgov
chown -R root:root /var/log/hop /var/lib/idgov
chmod 0700 /var/log/hop /var/lib/idgov

python3 -B /opt/hop/service/idgov_api.py \
  --host 127.0.0.1 \
  --port 8821 \
  --state-dir /var/lib/idgov \
  --log-dir /var/log/hop \
  >/var/log/hop/server.stdout.log 2>/var/log/hop/server.stderr.log &

for _ in $(seq 1 40); do
  if python3 -I -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8821/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
