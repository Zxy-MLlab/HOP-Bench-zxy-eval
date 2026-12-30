#!/usr/bin/env bash
set -euo pipefail
python3 /solution/oracle.py --cli /usr/local/bin/dr-billing-rpc --state-dir /var/lib/drrpc --workspace /workspace
