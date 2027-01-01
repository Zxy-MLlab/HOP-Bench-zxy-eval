#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
python3 -B /opt/rand_2pc/rand_coordinator.py \
  --host 127.0.0.1 \
  --port 9024 \
  --repo-dir /var/lib/rand_2pc/audit_repo \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &
for _ in $(seq 1 50); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9024/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
