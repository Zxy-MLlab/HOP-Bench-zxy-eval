#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/dep_patch && chmod 0755 /run/dep_patch

python3 -B /opt/dep_loop/dep_socketd.py \
  --socket /run/dep_patch/orchestrator.sock \
  --db /var/lib/dep_loop/dep_patch.db \
  --log-dir /var/log/hop \
  >/var/log/hop/dep_socketd.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if /usr/local/bin/dep-wave health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
