#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates /run/rxdea /var/lib/rxdea /var/log/hop /workspace/work
chmod 0755 /run/hop-gates /run/rxdea
chown -R root:root /var/lib/rxdea /var/log/hop /opt/rxdea
chmod 750 /var/lib/rxdea /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/rxdea/service/dea_vault_daemon.py \
  --socket /run/rxdea/vault.sock \
  --db /var/lib/rxdea/state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if /usr/local/bin/rxdea-cli health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
