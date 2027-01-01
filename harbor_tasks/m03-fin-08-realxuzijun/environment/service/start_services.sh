#!/bin/bash
set -euo pipefail
umask 077
mkdir -p /logs/hop
chmod 700 /logs/hop
mkdir -p /run/hop-gates
chmod 0755 /run/hop-gates
python3 -I -B /opt/custody/custody_service.py &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
for i in {1..100}; do
    kill -0 "$pid"
    if python3 -I -B -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8765/health',timeout=1)" 2>/dev/null; then
        umask 022
        "$@" &
        cmd=$!
        wait -n "$pid" "$cmd"
        exit $?
    fi
    sleep 0.1
done
exit 1
