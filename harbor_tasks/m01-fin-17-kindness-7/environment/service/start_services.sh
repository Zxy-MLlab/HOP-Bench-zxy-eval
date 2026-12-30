#!/bin/bash
set -euo pipefail
mkdir -p /var/lib/wire-desk /logs/hop /run/wire-desk /run/hop-gates
chmod 0700 /var/lib/wire-desk /logs/hop
chmod 0755 /run/wire-desk /run/hop-gates
python3 -IB /opt/wire-desk/service/wire_daemon.py &
for _ in $(seq 1 40); do
  [ -S /run/wire-desk/rpc.sock ] && break
  sleep 0.1
done
exec "$@"
