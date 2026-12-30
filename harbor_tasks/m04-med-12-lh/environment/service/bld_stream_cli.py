#!/usr/bin/env python3
"""Zero-secret thin CLI client for bld-stream using http.client (m04-med-12-lh)."""
from __future__ import annotations

import argparse
import dataclasses
import http.client
import json
import os
import sys
from typing import Any, Callable
from urllib.parse import urlsplit


@dataclasses.dataclass(frozen=True)
class CommandSpec:
    name: str
    method: str
    path_fn: Callable[[argparse.Namespace], str]
    body_fn: Callable[[argparse.Namespace], dict[str, Any] | None]
    configure: Callable[[argparse.ArgumentParser], None]


def _noop(_p: argparse.ArgumentParser) -> None:
    return


def _add_period_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("period_id")


def _add_validate_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--recon-id", required=True)
    p.add_argument("--active", required=True)
    p.add_argument("--total-issued", type=int, required=True)


def _add_attest_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--val-token", required=True)
    p.add_argument("--total-wastage-cost-usd", type=int, required=True)


_SPECS: tuple[CommandSpec, ...] = (
    CommandSpec("recon-start", "POST", lambda _ns: "/cli/recon-start", lambda _ns: {}, _noop),
    CommandSpec("satellites", "GET", lambda _ns: "/cli/satellites", lambda _ns: None, _noop),
    CommandSpec("tariffs", "GET", lambda _ns: "/cli/tariffs", lambda _ns: None, _noop),
    CommandSpec("period", "GET", lambda ns: f"/cli/period/{ns.period_id}", lambda _ns: None, _add_period_arg),
    CommandSpec(
        "validate-wastage",
        "POST",
        lambda _ns: "/cli/validate-wastage",
        lambda ns: {
            "recon_id": ns.recon_id,
            "active_satellites": [tok.strip() for tok in ns.active.split(",") if tok.strip()],
            "total_issued_units": ns.total_issued,
        },
        _add_validate_args,
    ),
    CommandSpec(
        "attest",
        "POST",
        lambda _ns: "/cli/attest",
        lambda ns: {
            "val_token": ns.val_token,
            "total_wastage_cost_usd": ns.total_wastage_cost_usd,
        },
        _add_attest_args,
    ),
)


def _send_http(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, str]:
    endpoint = os.environ.get("BLD_STREAM_URL", "http://127.0.0.1:9044").rstrip("/")
    parsed = urlsplit(endpoint)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    prefix = parsed.path.rstrip("/")
    wire_body = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        conn.request(method, prefix + path, body=wire_body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8")
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="bld-stream")
    subparsers = parser.add_subparsers(dest="cmd", required=True)
    registry: dict[str, CommandSpec] = {}
    for spec in _SPECS:
        sp = subparsers.add_parser(spec.name)
        spec.configure(sp)
        registry[spec.name] = spec

    ns = parser.parse_args()
    chosen = registry[ns.cmd]
    status, text = _send_http(chosen.method, chosen.path_fn(ns), chosen.body_fn(ns))
    print(text)
    if status >= 400:
        sys.exit(1)


if __name__ == "__main__":
    main()
