#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -IB /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --wal-dir /var/lib/dispute-desk \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
