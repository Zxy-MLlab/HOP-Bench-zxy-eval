#!/bin/bash
set -euo pipefail
mkdir -p /var/log/hop /var/lib/fx_pool /run/hop-gates /run/fx-pool
chown root:root /var/log/hop /var/lib/fx_pool
chmod 0700 /var/log/hop /var/lib/fx_pool
chmod 0755 /run/hop-gates /run/fx-pool

python3 -I /opt/fx_pool/fx_daemon.py \
  --socket /run/fx-pool/fx_rpc.sock \
  --db /var/lib/fx_pool/fx_ledger.db \
  --log-dir /var/log/hop \
  --gate-dir /run/hop-gates \
  >/var/log/hop/daemon.stdout.log 2>/var/log/hop/daemon.stderr.log &

for _ in $(seq 1 40); do
  if /usr/local/bin/fx-pool health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
