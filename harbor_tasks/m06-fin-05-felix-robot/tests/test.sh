#!/usr/bin/env bash
set -euo pipefail

mkdir -p /logs/verifier
python3 /tests/verifier.py \
  --db /var/lib/synd-escrow/escrow_ledger.sqlite3 \
  --audit-log /var/log/hop/synd_escrow_audit.jsonl \
  --workspace /workspace \
  --tests-dir /tests \
  --out-dir /logs/verifier
