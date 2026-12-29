#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/pam_cert /var/log/hop /workspace/work
chown -R root:root /var/lib/pam_cert /var/log/hop
chmod -R 700 /var/lib/pam_cert /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/pam_cert/service/pam_daemon.py \
  --host 127.0.0.1 \
  --port 9000 \
  --db /var/lib/pam_cert/pam_cert.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/pam_daemon.stdout 2>/var/log/hop/pam_daemon.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:9000/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
