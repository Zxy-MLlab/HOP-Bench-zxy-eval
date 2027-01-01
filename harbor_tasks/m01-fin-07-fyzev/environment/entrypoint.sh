#!/usr/bin/env bash
set -euo pipefail
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates

if [ ! -d /workspace/drawdown_audit_repo/.git ]; then
  python3 -B /opt/rev_draw/init_audit_repo.py --repo /workspace/drawdown_audit_repo
  chown -R agent:agent /workspace/drawdown_audit_repo
fi

python3 -B /opt/rev_draw/rev_draw_daemon.py \
  --host 127.0.0.1 \
  --port 9004 \
  --db /var/lib/rev_draw/syndicate.db \
  --log-dir /var/log/hop \
  --repo-dir /workspace/drawdown_audit_repo \
  >/var/log/hop/rev_draw_daemon.stdout.log 2>&1 &

for _ in $(seq 1 40); do
  if curl -sf http://127.0.0.1:9004/health >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

exec "$@"
