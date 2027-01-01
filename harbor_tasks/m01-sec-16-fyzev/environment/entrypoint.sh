#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/soc-loop && chmod 0755 /run/soc-loop
mkdir -p /var/lib/soc_loop /var/log/hop
chmod 0700 /var/lib/soc_loop /var/log/hop

python3 -B /opt/soc_loop/soc_daemon.py \
  --sock "${SOC_LOOP_SOCK:-/run/soc-loop/daemon.sock}" \
  --db /var/lib/soc_loop/soc_triage.db \
  --log-dir /var/log/hop \
  >/var/log/hop/soc_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if /usr/local/bin/soc-loop health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
