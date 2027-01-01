#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -B /tests/verifier.py \
  --log-dir /var/log/hop \
  --state-dir /var/lib/onc_trial \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
