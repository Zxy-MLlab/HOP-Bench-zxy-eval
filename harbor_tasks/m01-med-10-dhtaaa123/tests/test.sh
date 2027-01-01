#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -I /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --db-path /var/lib/lab/pathology.db \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
