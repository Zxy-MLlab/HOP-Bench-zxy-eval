#!/usr/bin/env bash
set -euo pipefail

mkdir -p /logs/verifier
python3 /tests/verifier.py \
  --hop-log-dir /logs/hop \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
