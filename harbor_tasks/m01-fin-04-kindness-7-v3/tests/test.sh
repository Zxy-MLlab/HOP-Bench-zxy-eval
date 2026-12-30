#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -IB /tests/verifier.py --hop-log-dir /logs/hop --db-path /var/lib/dispute-desk/pool.db --workspace /workspace --tests-dir /tests --out-dir /logs/verifier
