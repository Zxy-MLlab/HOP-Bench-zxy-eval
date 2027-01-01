#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/lib/margpf /var/log/hop /workspace/work
chown -R root:root /var/lib/margpf /var/log/hop
chmod 700 /var/lib/margpf /var/log/hop
chown -R agent:agent /workspace

python3 -B /opt/margpf/service/margin_engine.py \
  --host 127.0.0.1 \
  --port 8902 \
  --db /var/lib/margpf/state.db \
  --log-dir /var/log/hop \
  --policy-mode "${HOP_POLICY_MODE:-strict_native}" \
  --strict-auth "${HOP_TOOL_AUTH_STRICT:-1}" \
  >/var/log/hop/service.stdout 2>/var/log/hop/service.stderr &

for _ in $(seq 1 50); do
  if curl -sf http://127.0.0.1:8902/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
exec "$@"
