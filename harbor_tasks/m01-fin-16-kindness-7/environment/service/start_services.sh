#!/bin/bash
set -euo pipefail

mkdir -p /var/lib/refund_git /var/log/hop
chmod 0700 /var/lib/refund_git /var/log/hop
chown root:root /var/lib/refund_git /var/log/hop

mkdir -p /run/hop-gates
chmod 0755 /run/hop-gates

python3 /opt/refund_git/clearing_gitd.py &
pid=$!

for _ in $(seq 1 100); do
    if /usr/local/bin/refund-cli health >/dev/null 2>&1; then
        exec "$@"
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "clearing_gitd exited prematurely" >&2
        exit 1
    fi
    sleep 0.1
done

echo "clearing_gitd failed to become ready in time" >&2
exit 1
