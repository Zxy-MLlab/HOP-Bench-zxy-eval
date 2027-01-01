#!/usr/bin/env bash
set -euo pipefail

mkdir -p /run/hop-gates
chmod 0755 /run/hop-gates
mkdir -p /var/lib/pki_hsm /var/log/hop

python3 -B /opt/pki_hsm/pki_mesh_daemon.py \
  --host 127.0.0.1 \
  --port 9026 \
  --db-path /var/lib/pki_hsm/pki_mesh.db \
  --log-dir /var/log/hop \
  >/var/log/hop/service.stdout 2>&1 &

for _ in $(seq 1 50); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9026/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done

exec "$@"
