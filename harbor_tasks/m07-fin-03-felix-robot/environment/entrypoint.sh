#!/usr/bin/env bash
set -euo pipefail
python3 /opt/repo_signoff/repo_signoff_svc.py \
  --host 127.0.0.1 \
  --port 8989 \
  --state-dir /var/lib/repo_signoff \
  --log-dir /var/log/hop \
  >/var/log/hop/repo_signoff.stdout 2>&1 &
for _ in $(seq 1 40); do
  if python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8989/health', timeout=1)" >/dev/null 2>&1; then
    break
  fi
  sleep 0.1
done
exec "$@"
