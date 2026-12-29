#!/usr/bin/env bash
set -euo pipefail

mkdir -p /var/lib/ransom_wave /var/log/hop /workspace/work
chown -R root:root /var/lib/ransom_wave /var/log/hop
chmod -R 700 /var/lib/ransom_wave /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/ransom_wave/service/wave_server.py \
  --host 127.0.0.1 \
  --port 8985 \
  --db /var/lib/ransom_wave/ransom_wave.db \
  --log-dir /var/log/hop \
  --workspace /workspace \
  >/var/log/hop/ransom_wave.stdout 2>/var/log/hop/ransom_wave.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8985/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
