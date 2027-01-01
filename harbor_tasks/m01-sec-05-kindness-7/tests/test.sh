#!/bin/bash
set -euo pipefail
exec python3 -B "$(dirname "$0")/verifier.py" \
  --hop-log-dir "${HOP_LOG_DIR:-${HOP_LOG:-/var/log/hop}}" \
  --db-path "${EXC_GOV_DB:-/var/lib/exc_gov/policy_exceptions.db}" \
  --out-dir "${HOP_VERIFIER_DIR:-/logs/verifier}"
