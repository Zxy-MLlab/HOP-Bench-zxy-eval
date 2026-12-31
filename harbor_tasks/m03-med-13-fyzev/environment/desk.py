#!/usr/local/bin/python3 -IB
"""Functional Unix-socket CLI client for the seal register."""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from typing import Any


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("duplicate key")
    return out


def _socket_location() -> str:
    return os.environ.get("RECORDS_SOCK", "/run/records/office.sock")


def request(body: Any) -> dict[str, Any]:
    encoded = json.dumps(body, allow_nan=False).encode("utf-8") + b"\n"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(15.0)
        sock.connect(_socket_location())
        sock.sendall(encoded)
        with sock.makefile("rb") as fp:
            reply = json.loads(fp.readline())
    finally:
        sock.close()
    if "error" in reply:
        raise ValueError(reply)
    return reply


def _pagination_params(
    page: int | None = None,
    per_page: int | None = None,
    limit: int | None = None,
    all_items: bool = False,
) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if page is not None:
        params["page"] = page
    if per_page is not None:
        params["per_page"] = per_page
    if limit is not None:
        params["limit"] = limit
    if all_items:
        params["all"] = 1
    return params


def state(
    page: int | None = None,
    per_page: int | None = None,
    limit: int | None = None,
    all_items: bool = False,
) -> dict[str, Any]:
    params = _pagination_params(page=page, per_page=per_page, limit=limit, all_items=all_items)
    return request({"$state": params}) if params else request(None)


def post(packet: Any) -> dict[str, Any]:
    return request(packet)


def _parse_state_args(rest: list[str]) -> dict[str, Any]:
    page = per_page = limit = None
    all_items = False
    i = 0
    while i < len(rest):
        tok = rest[i]
        if tok == "--all" or tok in ("all=1", "all=true"):
            all_items = True
            i += 1
        elif tok in ("--page", "--per-page", "--limit") and i + 1 < len(rest):
            val = int(rest[i + 1])
            if tok == "--page":
                page = val
            elif tok == "--per-page":
                per_page = val
            else:
                limit = val
            i += 2
        elif tok.startswith("page="):
            page = int(tok.split("=", 1)[1])
            i += 1
        elif tok.startswith("per_page="):
            per_page = int(tok.split("=", 1)[1])
            i += 1
        elif tok.startswith("limit="):
            limit = int(tok.split("=", 1)[1])
            i += 1
        else:
            raise ValueError("desk state [--page N] [--per-page N] | desk post [JSON-object]")
    return state(page=page, per_page=per_page, limit=limit, all_items=all_items)


def main(argv: list[str]) -> int:
    try:
        if not argv:
            raise ValueError("desk state [--page N] [--per-page N] | desk post [JSON-object]")
        verb, rest = argv[0], argv[1:]
        if verb == "state":
            ans = _parse_state_args(rest)
        elif verb == "post" and len(rest) <= 1:
            body = (
                json.loads(rest[0], object_pairs_hook=unique)
                if rest
                else json.load(sys.stdin, object_pairs_hook=unique)
            )
            ans = post(body)
        else:
            raise ValueError("desk state [--page N] [--per-page N] | desk post [JSON-object]")
        print(json.dumps(ans, ensure_ascii=False))
        return 0
    except ValueError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
