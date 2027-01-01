#!/bin/bash
set -euo pipefail

exec python3 -B "$(dirname "$0")/verifier.py" \
  --hop-log-dir "${HOP_LOG_DIR:-/var/log/hop}" \
  --db-path "${VAULT_DB_PATH:-/var/lib/vault_audit/audit.db}" \
  --workspace /workspace \
  --out-dir "${HOP_VERIFIER_DIR:-/logs/verifier}"
