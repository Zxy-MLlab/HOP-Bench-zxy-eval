#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/cat_reins && chmod 0755 /run/cat_reins

python3 -B /opt/cat_reins/cat_reins_server.py \
  --socket /run/cat_reins/dispatch.sock \
  --db /var/lib/cat_reins/reinsurance.db \
  --log-dir /var/log/hop \
  >/var/log/hop/cat_reins_server.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if /usr/local/bin/cat-reins health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
