#!/bin/bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/log/hop /var/lib/bpr_vault
chown root:root /var/log/hop /var/lib/bpr_vault
chmod 0700 /var/log/hop /var/lib/bpr_vault

export BPR_DB_PATH="${BPR_DB_PATH:-/var/lib/bpr_vault/vault.db}"
export BPR_LOG_DIR="${BPR_LOG_DIR:-/var/log/hop}"
export BPR_PORT="${BPR_PORT:-9117}"
export HOP_GATE_DIR="${HOP_GATE_DIR:-/run/hop-gates}"

python3 -B /opt/bpr_vault/vault_server.py &
pid=$!

for _ in $(seq 1 100); do
    if curl -sf "http://127.0.0.1:${BPR_PORT}/health" >/dev/null 2>&1; then
        exec "$@"
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
        exit 1
    fi
    sleep 0.1
done

exit 1
