#!/bin/bash
set -euo pipefail
exec python3 -I -B "$(dirname "$0")/verifier.py" --hop-log-dir "${HOP_LOG:-/logs/hop}" --out-dir "${HOP_VERIFIER_DIR:-/logs/verifier}"
