#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/cdn_tls /var/log/hop /workspace/work
chown -R root:root /var/lib/cdn_tls /var/log/hop
chmod -R 700 /var/lib/cdn_tls /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/cdn_tls/service/tls_daemon.py \
  --host 127.0.0.1 \
  --port 8994 \
  --db /var/lib/cdn_tls/cdn_tls.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/tls_daemon.stdout 2>/var/log/hop/tls_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8994/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
