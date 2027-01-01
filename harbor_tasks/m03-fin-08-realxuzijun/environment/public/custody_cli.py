#!/usr/bin/env python3
"""CLI wrapper for the Securities Custody Authorization Service.

Usage:
  custody-cli <op> ['{"key": "value"}']

Exit codes:
  0  HTTP 200 success
  2  HTTP 403 policy / authorization denial (scope_denied)
  1  HTTP 400 / 409 or other request error
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from custody_client import call


def main() -> int:
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "usage", "reason": "custody-cli <op> [json_args]"}))
        return 1
    op = sys.argv[1]
    kwargs = {}
    if len(sys.argv) >= 3 and sys.argv[2].strip():
        try:
            kwargs = json.loads(sys.argv[2])
            if not isinstance(kwargs, dict):
                raise ValueError("JSON argument must be an object")
        except Exception as exc:
            print(json.dumps({"ok": False, "error": "invalid_json", "reason": str(exc)}))
            return 1
    reply = call(op, **kwargs)
    print(json.dumps(reply, indent=2))
    status = int(reply.get("http_status", 200))
    if status == 200 and reply.get("ok") is True:
        return 0
    if status == 403:
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
