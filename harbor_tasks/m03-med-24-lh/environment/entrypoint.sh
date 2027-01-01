#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates /run/icuvent /var/lib/icuvent /var/log/hop /workspace/work
chmod 0755 /run/hop-gates /run/icuvent
chown -R root:root /opt/icuvent /var/lib/icuvent /var/log/hop
chmod 700 /opt/icuvent /var/lib/icuvent
chmod 750 /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/icuvent/service/peep_rpc_daemon.py \
  --socket /run/icuvent/ventd.sock \
  --db /var/lib/icuvent/vent_state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if /usr/local/bin/ventctl health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
