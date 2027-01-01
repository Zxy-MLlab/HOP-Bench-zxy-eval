#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates /var/lib/kms_gate /var/log/hop /workspace/work
chmod 0755 /run/hop-gates
chown -R root:root /var/lib/kms_gate /var/log/hop
chmod 700 /var/lib/kms_gate /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/kms_gate/kms_daemon.py \
  --host 127.0.0.1 \
  --port 8975 \
  --db /var/lib/kms_gate/kms_vault.db \
  --log-dir /var/log/hop \
  >/var/log/hop/kms_gate.stdout 2>/var/log/hop/kms_gate.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8975/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
