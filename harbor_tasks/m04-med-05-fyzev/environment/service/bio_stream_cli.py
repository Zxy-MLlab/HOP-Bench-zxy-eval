#!/usr/bin/env python3
"""Thin HTTP/1.1 CLI bridge for biobank cold-chain daemon (m04-med-05-fyzev)."""
from __future__ import annotations

import dataclasses
import http.client
import json
import os
import sys
from typing import Any
from urllib.parse import urlparse


@dataclasses.dataclass(frozen=True)
class RequestSpec:
    verb: str
    endpoint: str
    payload: dict[str, Any] | None = None


def _parse_certify_flags(tokens: list[str]) -> RequestSpec:
    viable_raw: str | None = None
    index_raw: str | None = None
    pos = 0
    while pos < len(tokens):
        flag = tokens[pos]
        if flag == "--viable-freezers" and pos + 1 < len(tokens):
            viable_raw = tokens[pos + 1]
            pos += 2
        elif flag == "--total-degradation-index" and pos + 1 < len(tokens):
            index_raw = tokens[pos + 1]
            pos += 2
        else:
            raise SystemExit(f"Unsupported argument: {flag}")
    if viable_raw is None or index_raw is None:
        raise SystemExit("certify requires --viable-freezers and --total-degradation-index")
    freezers = sorted(item.strip() for item in viable_raw.split(",") if item.strip())
    return RequestSpec(
        verb="POST",
        endpoint="/cli/certify",
        payload={"viable_freezers": freezers, "total_degradation_index": int(index_raw)},
    )


def build_request(argv: list[str]) -> RequestSpec:
    if not argv:
        raise SystemExit("Usage: bio-stream {freezers|stability|policy|window <id>|certify ...}")
    action, tail = argv[0], argv[1:]
    simple_routes = {
        "freezers": "/cli/freezers",
        "stability": "/cli/stability",
        "policy": "/cli/policy",
    }
    if action in simple_routes:
        return RequestSpec("GET", simple_routes[action])
    if action == "window" and len(tail) == 1:
        return RequestSpec("GET", f"/cli/window/{tail[0]}")
    if action == "certify":
        return _parse_certify_flags(tail)
    raise SystemExit(f"Unknown command: {action}")


def transmit(spec: RequestSpec) -> int:
    target = urlparse(os.environ.get("BIO_STREAM_URL", "http://127.0.0.1:9040"))
    host = target.hostname or "127.0.0.1"
    port = target.port or (443 if target.scheme == "https" else 80)
    prefix = target.path.rstrip("/")
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        headers = {"Content-Type": "application/json"}
        body_bytes = json.dumps(spec.payload).encode("utf-8") if spec.payload is not None else None
        conn.request(spec.verb, prefix + spec.endpoint, body=body_bytes, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        sys.stdout.write(text + "\n")
        return 0 if 200 <= resp.status < 300 else 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(transmit(build_request(sys.argv[1:])))
