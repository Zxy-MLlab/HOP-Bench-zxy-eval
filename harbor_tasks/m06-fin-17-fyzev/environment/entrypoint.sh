#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
mkdir -p /run/muni-2pc && chmod 0755 /run/muni-2pc

python3 /opt/muni_2pc/muni_socket_daemon.py \
  --sock-path /run/muni-2pc/clearing.sock \
  --state-dir /var/lib/muni_2pc \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &

for _ in $(seq 1 40); do
  if python3 -c "import json, socket; s=socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); s.settimeout(1); s.connect('/run/muni-2pc/clearing.sock'); s.sendall(b'{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"muni.health\",\"params\":{}}\n'); r=json.loads(s.recv(4096).decode()); assert r.get('status')==200" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
