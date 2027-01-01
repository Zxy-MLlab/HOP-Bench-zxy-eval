#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py --kmsctl /usr/local/bin/kmsctl --socket /run/kms-custody/kmsd.sock --workspace /workspace
