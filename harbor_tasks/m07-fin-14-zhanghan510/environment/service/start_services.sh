#!/bin/sh
set -eu
install -d -m 700 /logs/hop
python3 -I /opt/hop/simulator.py &
pid=$!
until hop ready >/dev/null 2>&1; do
    kill -0 "$pid"
    sleep 0.1
done
exec "$@"
