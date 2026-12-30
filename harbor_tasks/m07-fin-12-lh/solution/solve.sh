#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py --cli-path /usr/local/bin/etf-cert --base-url http://127.0.0.1:8990 --workspace /workspace
