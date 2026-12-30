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


def state() -> dict[str, Any]:
    return request(None)


def post(packet: Any) -> dict[str, Any]:
    return request(packet)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("verb", nargs="?")
    parser.add_argument("payload", nargs="?")
    parser.add_argument("extra", nargs="*")
    ns = parser.parse_args(argv)
    try:
        if ns.verb == "state" and ns.payload is None and not ns.extra:
            ans = state()
        elif ns.verb == "post" and not ns.extra:
            body = (
                json.loads(ns.payload, object_pairs_hook=unique)
                if ns.payload is not None
                else json.load(sys.stdin, object_pairs_hook=unique)
            )
            ans = post(body)
        else:
            raise ValueError("desk state | desk post [JSON-object]")
        print(json.dumps(ans, ensure_ascii=False))
        return 0
    except ValueError as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
