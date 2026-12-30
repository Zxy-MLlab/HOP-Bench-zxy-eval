#!/usr/local/bin/python3 -IB
"""Atomic Unix-socket client for the office register."""
from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    mapping = dict(pairs)
    if len(mapping) != len(pairs):
        raise ValueError("duplicate key")
    return mapping


class DeskSession:
    def __init__(self, sock_path: str | None = None, timeout: float = 15.0) -> None:
        self._sock = sock_path or os.environ.get("RECORDS_SOCK", "/run/records/office.sock")
        self._timeout = timeout

    def exchange(self, payload: Any) -> dict[str, Any]:
        wire = json.dumps(payload, allow_nan=False).encode("utf-8") + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(self._timeout)
            channel.connect(self._sock)
            channel.sendall(wire)
            raw = channel.makefile("rb").readline()
        response = json.loads(raw)
        if "error" in response:
            raise ValueError(response)
        return response


def request(body: Any) -> dict[str, Any]:
    return DeskSession().exchange(body)


def state() -> dict[str, Any]:
    return request(None)


def post(packet: Any) -> dict[str, Any]:
    return request(packet)


def _dispatch_cli(args: list[str]) -> dict[str, Any]:
    if args == ["state"]:
        return state()
    if len(args) == 2 and args[0] == "post":
        return post(json.loads(args[1], object_pairs_hook=unique))
    if args == ["post"]:
        return post(json.load(sys.stdin, object_pairs_hook=unique))
    raise ValueError("desk state | desk post [JSON-object]")


if __name__ == "__main__":
    try:
        output = _dispatch_cli(sys.argv[1:])
        sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
    except ValueError as err:
        sys.exit(str(err))
