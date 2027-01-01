#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py --base-url "http://127.0.0.1:8903" --workspace /workspace --cli /usr/local/bin/taxlot-ctl
