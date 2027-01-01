#!/bin/bash
set -eu
install -d -m 0700 /logs/hop
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
python3 -B /opt/hop/service/simulator.py &
pid=$!
for i in {1..100}; do
    if hop ready >/dev/null 2>&1; then exec "$@"; fi
    kill -0 "$pid"
    sleep 0.1
done
exit 1
