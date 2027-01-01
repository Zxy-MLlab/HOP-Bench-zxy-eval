#!/bin/bash
set -euo pipefail
umask 077
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
install -d -m 0755 -o root -g root /logs/verifier
install -d -m 0755 -o soar /run/soar
runuser -u soar -- python3 -IB /opt/soar/daemon.py &
service=$!
for i in {1..80}; do
    if test -S /run/soar/console.sock && /usr/local/bin/soar-cli status >/dev/null; then
        umask 022
        exec "$@"
    fi
    kill -0 "$service"
    sleep .1
done
exit 1
