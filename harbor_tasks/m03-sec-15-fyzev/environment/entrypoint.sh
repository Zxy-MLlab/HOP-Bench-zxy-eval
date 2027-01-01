#!/bin/bash
set -euo pipefail
umask 077

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
install -d -m 0755 -o root -g root /logs/verifier
install -d -m 0755 -o root -g root /run/vault_guard
install -d -m 0700 -o root -g root /var/lib/vault_guard /var/log/hop

python3 -IB /opt/vault_guard/vault_daemon.py &
daemon_pid=$!

for _ in $(seq 1 80); do
    if test -S /run/vault_guard/vault.sock && /usr/local/bin/vaultctl status >/dev/null 2>&1; then
        umask 022
        exec "$@"
    fi
    kill -0 "$daemon_pid"
    sleep 0.1
done
exit 1
