#!/bin/bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/chart_scan && chmod 0755 /run/chart_scan
mkdir -p /var/lib/chart_scan /var/log/hop
chown root:root /var/lib/chart_scan /var/log/hop
chmod 0700 /var/lib/chart_scan /var/log/hop

python3 -IB /opt/chart_scan/scan_socketd.py &
DAEMON_PID=$!

for _ in $(seq 1 50); do
    if /usr/local/bin/chart-scan-cli health >/dev/null 2>&1; then
        break
    fi
    sleep 0.1
done

cleanup() {
    kill "$DAEMON_PID" 2>/dev/null || true
}
trap cleanup TERM INT EXIT

cd /workspace
"$@" &
CMD_PID=$!
wait -n "$DAEMON_PID" "$CMD_PID"
