#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/forensic_coc /var/log/hop /workspace/work
chown -R root:root /var/lib/forensic_coc /var/log/hop
chmod -R 700 /var/lib/forensic_coc /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/forensic_coc/service/coc_daemon.py \
  --host 127.0.0.1 \
  --port 8988 \
  --db /var/lib/forensic_coc/custody.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/forensic_coc.stdout 2>/var/log/hop/forensic_coc.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8988/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
