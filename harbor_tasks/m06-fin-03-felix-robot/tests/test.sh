#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -I /tests/verifier.py \
  --hop-log-dir /logs/hop \
  --db-path /var/lib/clearing/ledger.db \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
