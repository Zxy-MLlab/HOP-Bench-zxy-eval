#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/synd-escrow && chmod 0755 /run/synd-escrow
mkdir -p /var/lib/synd-escrow && chmod 0700 /var/lib/synd-escrow
mkdir -p /var/log/hop && chmod 0700 /var/log/hop

python3 /opt/synd-escrow/synd_ipc_daemon.py \
  --socket /run/synd-escrow/gateway.sock \
  --db /var/lib/synd-escrow/escrow_ledger.sqlite3 \
  --audit-log /var/log/hop/synd_escrow_audit.jsonl &
daemon_pid=$!

for _ in {1..100}; do
  if synd-cli health >/dev/null 2>&1; then
    exec "$@"
  fi
  kill -0 "$daemon_pid"
  sleep 0.1
done

echo "Syndicated loan escrow IPC daemon failed to become ready" >&2
exit 1
