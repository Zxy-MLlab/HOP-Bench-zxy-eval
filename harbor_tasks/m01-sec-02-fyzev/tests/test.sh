#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -B /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --state-dir /var/lib/idgov \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
