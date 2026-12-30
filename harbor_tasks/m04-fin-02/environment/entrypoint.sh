#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/bondarc /var/log/hop /workspace/work
chown -R root:root /var/lib/bondarc /var/log/hop
chmod 700 /var/lib/bondarc /var/log/hop
chown -R agent:agent /workspace

python3 /opt/bondarc/service/bond_archive_daemon.py \
  --host 127.0.0.1 \
  --port 8962 \
  --state-dir /var/lib/bondarc \
  --log-dir /var/log/hop \
  >/var/log/hop/bondarc.stdout 2>/var/log/hop/bondarc.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8962/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
