#!/usr/bin/env bash
set -euo pipefail
python3 -B /solution/oracle.py \
  --cli /usr/local/bin/iam-jit-ctl \
  --socket /run/iam-jit/broker.sock \
  --workspace /workspace
