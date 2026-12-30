#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/vault_close /var/log/hop /workspace/work
chown -R root:root /var/lib/vault_close /var/log/hop
chmod -R 700 /var/lib/vault_close /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/vault_close/service/vault_daemon.py \
  --host 127.0.0.1 \
  --port 8992 \
  --db /var/lib/vault_close/vault.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/vault_daemon.stdout 2>/var/log/hop/vault_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8992/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
