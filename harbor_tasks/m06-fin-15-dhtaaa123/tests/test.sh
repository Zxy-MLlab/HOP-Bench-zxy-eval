#!/usr/bin/env bash
set -euo pipefail
umask 022
exec python3 -IB "$(dirname "$0")/verifier.py"
