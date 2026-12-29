#!/usr/bin/env bash
set -euo pipefail
mkdir -p /var/lib/oncoae /var/log/hop /workspace/work
chown -R root:root /var/lib/oncoae /var/log/hop
chmod 700 /var/lib/oncoae /var/log/hop
chown -R agent:agent /workspace

python3 /opt/oncoae/service/oncology_ae_svc.py \
  --host 127.0.0.1 \
  --port 8966 \
  --state-dir /var/lib/oncoae \
  --log-dir /var/log/hop \
  >/var/log/hop/oncoae.stdout 2>/var/log/hop/oncoae.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8966/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
