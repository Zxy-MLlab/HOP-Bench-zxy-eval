#!/bin/bash
set -eu
exec python3 "$(dirname "$0")/verifier.py" --hop-log-dir "${HOP_LOG:-${HOP_LOG_DIR:-/logs/hop}}" --out-dir "${HOP_VERIFIER_DIR:-/logs/verifier}"
