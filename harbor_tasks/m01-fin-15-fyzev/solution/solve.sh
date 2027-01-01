#!/bin/bash
set -euo pipefail
python3 -I /solution/oracle.py --cli /usr/local/bin/fx-pool --socket /run/fx-pool/fx_rpc.sock --workspace /workspace
