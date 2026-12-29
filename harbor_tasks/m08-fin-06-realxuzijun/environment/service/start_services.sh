#!/bin/bash
set -euo pipefail
umask 077
mkdir -p /logs/hop
chmod 700 /logs/hop
python3 -I /opt/archive/simulator.py &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
for i in {1..100}; do
    kill -0 "$pid"
    if python3 -I -c "import urllib.request as u; u.build_opener(u.ProxyHandler({})).open('http://127.0.0.1:8765/health',timeout=1)" 2>/dev/null; then
        umask 022
        "$@" &
        cmd=$!
        wait -n "$pid" "$cmd"
        exit $?
    fi
    sleep 0.1
done
exit 1
