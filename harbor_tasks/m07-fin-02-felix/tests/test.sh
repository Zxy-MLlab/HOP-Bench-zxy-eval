#!/usr/bin/env bash
set -euo pipefail
python3 /tests/verifier.py \
  --hop-log-dir "${HOP_LOG_DIR:-/logs/hop}" \
  --workspace "/workspace" \
  --tests-dir "/tests" \
  --out-dir "/logs/verifier" \
  --service-url "${HOP_SERVICE_URL:-http://127.0.0.1:8087}"
