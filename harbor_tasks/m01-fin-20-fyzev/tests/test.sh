#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -IB /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --db-path /var/lib/carbon_clearing/ledger.db \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
