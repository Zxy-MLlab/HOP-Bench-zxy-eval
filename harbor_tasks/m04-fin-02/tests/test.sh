#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/verifier
python3 /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --state-dir /var/lib/bondarc \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
jq -r '.reward' /logs/verifier/score.json > /logs/verifier/reward.txt
