#!/usr/bin/env python3
"""Minimal CLI bridge for the m07-fin-02 reconciliation gateway."""

from __future__ import annotations

import json
import os
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

BASE = os.environ.get("HOP_SERVICE_URL", "http://127.0.0.1:8087").rstrip("/")


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "ready":
        with urlopen(f"{BASE}/ready", timeout=5) as resp:
            print(resp.read().decode("utf-8"))
        return 0

    if len(sys.argv) < 3 or sys.argv[1] != "call":
        print("Usage: hop ready | hop call <tool_name> [json_args]", file=sys.stderr)
        return 2

    op = sys.argv[2]
    raw_args = sys.argv[3] if len(sys.argv) >= 4 else "{}"
    payload = json.dumps({"op": op, "args": json.loads(raw_args)}).encode("utf-8")
    req = Request(f"{BASE}/call", data=payload, headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=30) as resp:
            print(resp.read().decode("utf-8"))
            return 0
    except HTTPError as err:
        print(err.read().decode("utf-8", errors="replace"))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
