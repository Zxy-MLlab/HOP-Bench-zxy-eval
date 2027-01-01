#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -B /tests/verifier.py \
  --hop-log-dir /var/log/hop \
  --wal-path /var/lib/socpf/state_wal.ndjson \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
jq -r '.reward' /logs/verifier/score.json > /logs/verifier/reward.txt
