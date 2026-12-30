#!/usr/bin/env python3
"""CLI bridge for local HOP-Bench task gateway."""

from http.client import RemoteDisconnected
import argparse
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def read_handoff():
    # Read the public artifact as the caller, never with service privileges.
    import stat
    path = "/workspace/pathology_handoff.json"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
            info = os.fstat(f.fileno())
            if stat.S_ISREG(info.st_mode) and info.st_size <= 240000:
                return json.loads(f.read(240001))
    except (OSError, ValueError, RecursionError):
        pass
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool")
    parser.add_argument("arguments", nargs="?", default="{}")
    args = parser.parse_args()
    base = os.environ.get("HOP_SERVICE_URL", "http://127.0.0.1:8087")
    try:
        if args.tool == "ready":
            request = Request(f"{base}/ready")
        else:
            fields = {"handoff": read_handoff()} if args.tool == "completion" else json.loads(args.arguments)
            payload = {"op": args.tool, "args": fields}
            request = Request(
                f"{base}/call",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
        with urlopen(request, timeout=30) as response:
            result = json.load(response)
    except HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = {"error": raw or str(err), "code": f"HTTP_{err.code}"}
        body.setdefault("http_status", err.code)
        print(json.dumps(body, indent=2))
        return 1
    except (RemoteDisconnected, URLError, ConnectionError, OSError) as err:
        print(
            json.dumps(
                {
                    "error": f"Connection reset by peer: {err}",
                    "code": "CONNECTION_DROPPED",
                    "retryable": True,
                },
                indent=2,
            )
        )
        return 2
    except ValueError as err:
        print(json.dumps({"error": f"Invalid JSON arguments: {err}", "code": "INVALID_ARGS"}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
