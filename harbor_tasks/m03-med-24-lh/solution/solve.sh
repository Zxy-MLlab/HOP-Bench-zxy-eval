#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py \
  --cli /usr/local/bin/ventctl \
  --socket /run/icuvent/ventd.sock \
  --workspace /workspace
