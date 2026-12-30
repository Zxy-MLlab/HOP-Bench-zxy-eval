#!/usr/bin/env bash
set -euo pipefail

install -d -o hopsvc -g hopsvc -m 0700 "${HOP_LOG_DIR:-/logs/hop}"
chown hopsvc:hopsvc "${HOP_LOG_DIR:-/logs/hop}"
chmod 0700 "${HOP_LOG_DIR:-/logs/hop}"
setpriv --reuid="$(id -u hopsvc)" --regid="$(id -g hopsvc)" --clear-groups -- \
  python3 /opt/hop/service/server.py serve --logs "${HOP_LOG_DIR:-/logs/hop}" &
server_pid=$!
for _ in {1..100}; do
  if hop ready >/dev/null 2>&1; then
    exec "$@"
  fi
  kill -0 "$server_pid"
  sleep 0.1
done
echo "Service gateway failed to become ready" >&2
exit 1
