#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/sn_archive /var/log/hop /workspace/work
chown -R root:root /var/lib/sn_archive /var/log/hop
chmod 700 /var/lib/sn_archive /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/sn_archive/service/sn_daemon.py \
  --host 127.0.0.1 \
  --port 9033 \
  --state-dir /var/lib/sn_archive \
  --log-dir /var/log/hop \
  >/var/log/hop/sn_archive.stdout 2>/var/log/hop/sn_archive.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9033/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
