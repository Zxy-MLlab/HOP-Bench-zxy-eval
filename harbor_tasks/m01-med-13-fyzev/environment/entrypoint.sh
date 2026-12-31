#!/usr/bin/env bash
set -euo pipefail
install -d -m 0755 /run/hop-gates
mkdir -p /var/lib/medsign /var/log/hop /workspace/work
chown -R root:root /var/lib/medsign /var/log/hop
chmod 700 /var/lib/medsign /var/log/hop
python3 /opt/medsign/service/init_signoff_repo.py --state-dir /var/lib/medsign --workspace /workspace
chown -R agent:agent /workspace

python3 /opt/medsign/service/medsign_daemon.py \
  --host 127.0.0.1 \
  --port 8951 \
  --state-dir /var/lib/medsign \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/daemon.stdout 2>/var/log/hop/daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8951/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
