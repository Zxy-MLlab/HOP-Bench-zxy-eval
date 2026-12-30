#!/bin/bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -IB /tests/verifier.py --hop-log-dir /logs/hop --wal-path /var/lib/refund-desk/events.ndjson --workspace /workspace --tests-dir /tests --out-dir /logs/verifier
