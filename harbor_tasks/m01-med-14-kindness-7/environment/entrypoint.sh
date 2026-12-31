#!/usr/bin/env bash
set -euo pipefail
install -d -m 0755 /run/hop-gates
mkdir -p /var/lib/colddb /var/log/hop /workspace/work
chown -R root:root /var/lib/colddb /var/log/hop
chmod 700 /var/lib/colddb /var/log/hop
python3 /opt/colddb/service/init_freezer_db.py --state-dir /var/lib/colddb --workspace /workspace
chown -R agent:agent /workspace

python3 /opt/colddb/service/freezer_daemon.py \
  --host 127.0.0.1 \
  --port 8952 \
  --state-dir /var/lib/colddb \
  --log-dir /var/log/hop \
  >/var/log/hop/daemon.stdout 2>/var/log/hop/daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8952/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
