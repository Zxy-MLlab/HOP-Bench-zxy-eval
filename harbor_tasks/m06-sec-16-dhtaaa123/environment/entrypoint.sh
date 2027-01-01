#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/hsm-escrow && chmod 0755 /run/hsm-escrow

SOCK_PATH="${HSM_ESCROW_SOCK:-/run/hsm-escrow/rpc.sock}"
python3 -B /opt/hsm_2pc/hsm_uds_rpc.py \
  --socket-path "${SOCK_PATH}" \
  --db-path /var/lib/hsm_2pc/hsm_escrow.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &

for _ in $(seq 1 50); do
  if python3 -B -c "
import json, socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.settimeout(1.0)
s.connect(sys.argv[1])
s.sendall(b'{\"jsonrpc\":\"2.0\",\"id\":0,\"method\":\"hsm.health\",\"params\":{}}\n')
resp = json.loads(s.recv(4096).decode())
assert resp.get('result', {}).get('body', {}).get('ok') is True
" "${SOCK_PATH}" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
