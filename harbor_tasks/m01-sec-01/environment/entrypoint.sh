#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

python3 -B /opt/bgp_scrub/scrub_server.py \
  --host 127.0.0.1 \
  --port 9010 \
  --db /var/lib/ddos_loop/scrubbing.db \
  --log-dir /var/log/hop \
  >/var/log/hop/scrub_server.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9010/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
