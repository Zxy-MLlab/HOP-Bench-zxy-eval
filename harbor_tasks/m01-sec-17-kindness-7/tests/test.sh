#!/bin/bash
set -euo pipefail
exec python3 -B "$(dirname "$0")/verifier.py" \
  --hop-log-dir "${BPR_LOG_DIR:-${HOP_LOG:-${HOP_LOG_DIR:-/var/log/hop}}}" \
  --out-dir "${HOP_VERIFIER_DIR:-/logs/verifier}" \
  --workspace "${HOP_WORKSPACE:-/workspace}" \
  --db-path "${BPR_DB_PATH:-/var/lib/bpr_vault/vault.db}"
