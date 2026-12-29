#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/geno_broker /var/log/hop /workspace/work
chown -R root:root /var/lib/geno_broker /var/log/hop
chmod 700 /var/lib/geno_broker /var/log/hop
chown -R agent:agent /workspace

python3 /opt/geno_broker/broker_daemon.py \
  --host 127.0.0.1 \
  --port 8973 \
  --db /var/lib/geno_broker/sequencing.db \
  --log-dir /var/log/hop \
  >/var/log/hop/geno_broker.stdout 2>/var/log/hop/geno_broker.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8973/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
