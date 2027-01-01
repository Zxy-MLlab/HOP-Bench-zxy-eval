#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates /run/vax-coldchain
chmod 0755 /run/hop-gates /run/vax-coldchain

python3 -B /opt/vax_loop/vax_daemon.py \
  --sock /run/vax-coldchain/daemon.sock \
  --db /var/lib/vax_loop/coldchain.db \
  --log-dir /var/log/hop \
  --gate-dir "${HOP_GATE_DIR:-/run/hop-gates}" \
  >/var/log/hop/vax_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if /usr/local/bin/vax-loop health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
