#!/usr/bin/env bash
set -euo pipefail

install -d -m 0700 "${HOP_LOG_DIR:-/logs/hop}"
python3 /opt/hop/service/server.py serve --logs "${HOP_LOG_DIR:-/logs/hop}" &
server_pid=$!
for _ in {1..100}; do
  if hop ready >/dev/null 2>&1; then
    exec "$@"
  fi
  kill -0 "$server_pid"
  sleep 0.1
done
echo "Reconciliation gateway failed to become ready" >&2
exit 1
