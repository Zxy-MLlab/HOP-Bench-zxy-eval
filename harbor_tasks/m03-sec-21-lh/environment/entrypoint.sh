#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/iam-jit && chmod 0755 /run/iam-jit
mkdir -p /var/lib/iamjit /var/log/hop /workspace/work
chown -R root:root /var/lib/iamjit /var/log/hop
chmod 700 /var/lib/iamjit /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/iamjit/service/uds_daemon.py \
  --socket /run/iam-jit/broker.sock \
  --db /var/lib/iamjit/iam_state.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if iam-jit-ctl health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done

exec "$@"
