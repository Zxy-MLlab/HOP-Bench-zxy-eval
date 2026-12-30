#!/usr/bin/env bash
set -euo pipefail
python3 /solution/oracle.py --cli /usr/local/bin/medsign-cli --state-dir /var/lib/medsign --workspace /workspace
