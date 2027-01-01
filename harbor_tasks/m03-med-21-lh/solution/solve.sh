#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py --cli /usr/local/bin/rxdea-cli --socket /run/rxdea/vault.sock --workspace /workspace
