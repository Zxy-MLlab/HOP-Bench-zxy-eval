#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -IB /tests/verifier.py --hop-log-dir /logs/hop --db-path /var/lib/curve-desk/curve.db --workspace /workspace --tests-dir /tests --out-dir /logs/verifier
