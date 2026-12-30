#!/usr/bin/env python3
"""Zero-secret thin CLI client for whr-stream (m04-fin-16-kindness-7)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class RequestSpec:
    method: str
    endpoint: str
    payload: dict[str, Any] | None = None


class WarehouseClient:
    def __init__(self, base_url: str) -> None:
        self._base = base_url.rstrip("/")

    def execute(self, spec: RequestSpec) -> str:
        encoded = json.dumps(spec.payload).encode("utf-8") if spec.payload is not None else None
        req = urllib.request.Request(
            f"{self._base}{spec.endpoint}",
            data=encoded,
            method=spec.method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as response:
            return response.read().decode("utf-8")


def _build_finalize_spec(ns: argparse.Namespace) -> RequestSpec:
    lots = sorted(item.strip() for item in ns.active_lots.split(",") if item.strip())
    return RequestSpec("POST", "/cli/finalize", {"active_lots": lots, "total_accrual_usd": ns.total_accrual_usd})


COMMAND_BUILDERS: dict[str, Callable[[argparse.Namespace], RequestSpec]] = {
    "lots": lambda _ns: RequestSpec("GET", "/cli/lots"),
    "tariffs": lambda _ns: RequestSpec("GET", "/cli/tariffs"),
    "grade-rules": lambda _ns: RequestSpec("GET", "/cli/grade-rules"),
    "stream": lambda ns: RequestSpec("GET", f"/cli/stream/{ns.month}"),
    "finalize": _build_finalize_spec,
}


def parse_cli() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="whr-stream")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for static_cmd in ("lots", "tariffs", "grade-rules"):
        sub.add_parser(static_cmd)
    sp_stream = sub.add_parser("stream")
    sp_stream.add_argument("month")
    sp_fin = sub.add_parser("finalize")
    sp_fin.add_argument("--active-lots", required=True)
    sp_fin.add_argument("--total-accrual-usd", type=int, required=True)
    return parser.parse_args()


def main() -> None:
    ns = parse_cli()
    client = WarehouseClient(os.environ.get("WHR_STREAM_URL", "http://127.0.0.1:9038"))
    spec = COMMAND_BUILDERS[ns.cmd](ns)
    try:
        sys.stdout.write(client.execute(spec) + "\n")
    except urllib.error.HTTPError as err:
        sys.stdout.write(err.read().decode("utf-8") + "\n")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
