#!/bin/bash
set -euo pipefail
python3 -B /solution/oracle.py --base-url http://127.0.0.1:8821 --workspace /workspace --cli-bin /usr/local/bin/idgov-cli
