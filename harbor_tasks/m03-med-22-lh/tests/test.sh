#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -B /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --git-repo /var/lib/pacs_audit/ledger \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
jq -r '.reward' /logs/verifier/score.json > /logs/verifier/reward.txt
