#!/bin/bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /var/log/hop /var/lib/vault_audit
chmod 0700 /var/log/hop /var/lib/vault_audit
chown root:root /var/log/hop /var/lib/vault_audit

export HOP_LOG_DIR="${HOP_LOG_DIR:-/var/log/hop}"
export VAULT_DB_PATH="${VAULT_DB_PATH:-/var/lib/vault_audit/audit.db}"
export SERVICE_URL="${SERVICE_URL:-http://127.0.0.1:8781}"

python3 -B /opt/vault_audit/vault_server.py &
srv_pid=$!

for _ in $(seq 1 100); do
    if /usr/local/bin/vault-audit ready >/dev/null 2>&1; then
        exec "$@"
    fi
    kill -0 "$srv_pid" 2>/dev/null || exit 1
    sleep 0.1
done

echo "vault_server failed to become ready" >&2
exit 1
