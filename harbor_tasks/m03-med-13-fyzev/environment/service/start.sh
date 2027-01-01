#!/bin/bash
set -euo pipefail
umask 077

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
install -d -m 0755 -o root -g root /logs/verifier
install -d -m 0700 -o root -g root /var/lib/emr-wal
install -d -m 0700 -o root -g root /var/log/hop

python3 -IB /opt/emr-service/emr_daemon.py &
service=$!

for i in $(seq 1 80); do
    if /usr/local/bin/emr-cli health >/dev/null 2>&1; then
        umask 022
        exec "$@"
    fi
    kill -0 "$service"
    sleep 0.1
done

echo "emr_daemon failed to start" >&2
exit 1
