#!/usr/bin/env bash
set -euo pipefail
python3 /solution/oracle.py --cli /usr/local/bin/freezer-sql --state-dir /var/lib/colddb --workspace /workspace
