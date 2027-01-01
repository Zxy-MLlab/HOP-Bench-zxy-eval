#!/bin/bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/exc-gov && chmod 0755 /run/exc-gov
mkdir -p /var/lib/exc_gov /var/log/hop
chown -R root:root /opt/exc_gov /var/lib/exc_gov /var/log/hop
chmod 0700 /opt/exc_gov /var/lib/exc_gov /var/log/hop

python3 -B /opt/exc_gov/exc_governor.py &
pid=$!

for _ in $(seq 1 100); do
    if exc-ctl ready >/dev/null 2>&1; then
        exec "$@"
    fi
    kill -0 "$pid" 2>/dev/null
    sleep 0.1
done

echo "exc_governor failed to become ready" >&2
exit 1
