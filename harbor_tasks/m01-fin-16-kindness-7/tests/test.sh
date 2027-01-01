#!/bin/bash
set -euo pipefail
exec python3 -B "$(dirname "$0")/verifier.py" \
  --state-dir "${CLEARING_STATE_DIR:-/var/lib/refund_git}" \
  --audit "${CLEARING_AUDIT_LOG:-/var/log/hop/clearing_trace.jsonl}" \
  --workspace "${HOP_WORKSPACE:-/workspace}" \
  --receipt "${HOP_RECEIPT_PATH:-/run/hop-evaluation/receipt.json}" \
  --out-dir "${HOP_VERIFIER_DIR:-/logs/verifier}"
