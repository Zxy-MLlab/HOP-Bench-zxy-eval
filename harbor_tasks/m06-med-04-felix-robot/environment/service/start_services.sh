#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/blood-bank && chmod 0755 /run/blood-bank
mkdir -p /var/lib/blood_bank /var/log/hop
chown root:root /var/lib/blood_bank /var/log/hop
chmod 0700 /var/lib/blood_bank /var/log/hop

SOCK_PATH="${BLOOD_BANK_SOCK:-/run/blood-bank/lis.sock}"
python3 -B /opt/blood_bank/blood_uds_daemon.py \
  --socket-path "${SOCK_PATH}" \
  --db-path /var/lib/blood_bank/lis.sqlite3 \
  --log-dir "${HOP_LOG_DIR:-/var/log/hop}" \
  >/var/log/hop/daemon.stdout 2>&1 &
daemon_pid=$!

for _ in $(seq 1 80); do
  if blood-cli ready >/dev/null 2>&1; then
    exec "$@"
  fi
  kill -0 "${daemon_pid}"
  sleep 0.1
done

echo "Blood bank LIS daemon failed to become ready" >&2
exit 1
