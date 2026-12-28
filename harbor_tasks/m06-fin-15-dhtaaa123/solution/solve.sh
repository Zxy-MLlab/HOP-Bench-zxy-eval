#!/bin/bash
set -euo pipefail
exec python3 -IB "$(dirname "$0")/oracle.py"
