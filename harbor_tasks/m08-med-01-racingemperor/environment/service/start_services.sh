#!/usr/bin/env bash
set -euo pipefail

LOG_DIR="${HOP_LOG_DIR:-/logs/hop}"
install -d -m 0700 "$LOG_DIR"
export HOP_LOG="$LOG_DIR"
python3 /opt/hop/service/simulator.py &
service_pid=$!
for _ in {1..150}; do
  if hop ready >/dev/null 2>&1; then
    if [[ $# -eq 0 ]]; then set -- sleep infinity; fi
    exec "$@"
  fi
  kill -0 "$service_pid"
  sleep 0.1
done
echo "Readmission review service failed to become ready" >&2
exit 1
