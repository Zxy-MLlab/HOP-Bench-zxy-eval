#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /logs/verifier && chmod 0755 /logs/verifier
mkdir -p /var/log/hop /var/lib/curve-archive
chown root:root /var/log/hop /var/lib/curve-archive
chmod 0700 /var/log/hop /var/lib/curve-archive

export CURVE_HOST="${CURVE_HOST:-127.0.0.1}"
export CURVE_PORT="${CURVE_PORT:-9115}"
export CURVE_DB_PATH="${CURVE_DB_PATH:-/var/lib/curve-archive/ledger.sqlite3}"
export CURVE_DATASET_PATH="${CURVE_DATASET_PATH:-/opt/curve-archive/treasury_dataset.json}"
export CURVE_AUDIT_LOG="${CURVE_AUDIT_LOG:-/var/log/hop/curve_audit.jsonl}"

python3 -IB /opt/curve-archive/curve_http_engine.py >/var/log/hop/curve_service.log 2>&1 &
svc_pid=$!

for _ in $(seq 1 80); do
    if /usr/local/bin/curve-cli health >/dev/null 2>&1; then
        exec "$@"
    fi
    if ! kill -0 "$svc_pid" 2>/dev/null; then
        echo "curve_http_engine exited prematurely" >&2
        exit 1
    fi
    sleep 0.1
done

echo "curve_http_engine did not become ready in time" >&2
exit 1
