#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/colddb && chmod 0755 /run/colddb
mkdir -p /var/lib/colddb /var/log/hop /workspace/work
chown -R root:root /var/lib/colddb /var/log/hop
chmod 700 /var/lib/colddb /var/log/hop

python3 /opt/colddb/service/init_freezer_db.py --state-dir /var/lib/colddb --workspace /workspace
chown -R agent:agent /workspace

python3 /opt/colddb/service/cryo_rpc_daemon.py \
  --sock /run/colddb/freezer.sock \
  --state-dir /var/lib/colddb \
  --log-dir /var/log/hop \
  >/var/log/hop/daemon.stdout 2>/var/log/hop/daemon.stderr &

for _ in $(seq 1 50); do
  if /usr/local/bin/freezer-sql health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
