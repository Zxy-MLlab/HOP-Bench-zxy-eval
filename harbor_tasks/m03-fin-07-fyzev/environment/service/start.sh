#!/bin/bash
set -euo pipefail
umask 077
install -d -m 0755 -o root -g root /logs/verifier
install -d -m 0755 -o records /run/records
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
runuser -u records -- python3 -IB /opt/records/store.py &
service=$!
for i in {1..80}; do
    if test -S /run/records/office.sock && /usr/local/bin/desk state >/dev/null; then
        umask 022
        exec "$@"
    fi
    kill -0 "$service"
    sleep .1
done
exit 1
