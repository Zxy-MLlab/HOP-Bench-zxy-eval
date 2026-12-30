#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py --cli /usr/local/bin/sbom-gate --base-url http://127.0.0.1:8996 --workspace /workspace
