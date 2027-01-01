#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/kms-custody && chmod 0755 /run/kms-custody
mkdir -p /var/lib/kmsrot /var/log/hop /workspace/work
chown -R root:root /var/lib/kmsrot /var/log/hop
chmod 700 /var/lib/kmsrot /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/kmsrot/service/kmsd.py \
  --socket /run/kms-custody/kmsd.sock \
  --db /var/lib/kmsrot/custody.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if /usr/local/bin/kmsctl health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
