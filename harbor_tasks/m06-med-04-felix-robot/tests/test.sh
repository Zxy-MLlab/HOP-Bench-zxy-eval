#!/usr/bin/env bash
set -euo pipefail

mkdir -p /logs/verifier
python3 -B /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
