#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -IB /tests/verifier.py --hop-log-dir /logs/hop --state-path /var/lib/carbon-git/state.json --workspace /workspace --tests-dir /tests --out-dir /logs/verifier
