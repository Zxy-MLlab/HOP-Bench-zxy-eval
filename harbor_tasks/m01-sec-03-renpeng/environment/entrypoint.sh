#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/zt-kms && chmod 0755 /run/zt-kms

python3 /opt/zt_kms/zt_kms_daemon.py \
  --socket /run/zt-kms/control.sock \
  --db /var/lib/zt_kms/zt_kms.db \
  --log-dir /var/log/hop \
  >/var/log/hop/zt_kms_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if /usr/local/bin/zt-kms health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
