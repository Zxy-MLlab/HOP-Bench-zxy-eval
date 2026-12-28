#!/usr/bin/env python3
"""Call a public diligence tool through the environment's local service."""

import argparse
import json
import os
import sys
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool")
    parser.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args()
    base = os.environ.get("HOP_SERVICE_URL", "http://127.0.0.1:8087")
    try:
        if args.tool == "ready":
            request = Request(f"{base}/ready")
        else:
            payload = {"op": args.tool, "args": json.loads(args.arguments)}
            request = Request(f"{base}/call", data=json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=30) as response:
            result = json.load(response)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
