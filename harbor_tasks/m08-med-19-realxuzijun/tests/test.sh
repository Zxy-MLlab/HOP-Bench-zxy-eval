#!/usr/bin/env bash
set -euo pipefail
mkdir -p /logs/verifier
python3 -B /tests/verifier.py --out-dir /logs/verifier
