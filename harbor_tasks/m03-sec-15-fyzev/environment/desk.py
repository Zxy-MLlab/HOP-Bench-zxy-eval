#!/usr/local/bin/python3 -IB
"""Dispatch-table Unix-socket client for evidence and register writes."""
from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any, Callable


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    built = dict(pairs)
    if len(built) != len(pairs):
        raise ValueError("duplicate key")
    return built


def request(body: Any) -> dict[str, Any]:
    endpoint = os.environ.get("RECORDS_SOCK", "/run/records/office.sock")
    frame = json.dumps(body, allow_nan=False).encode("utf-8") + b"\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(15.0)
        conn.connect(endpoint)
        conn.sendall(frame)
        line = conn.makefile("rb").readline()
    reply = json.loads(line)
    if "error" in reply:
        raise ValueError(reply)
    return reply


def state() -> dict[str, Any]:
    return request(None)


def evidence(mode: str, keys: list[str]) -> dict[str, Any]:
    return request({"$evidence": {"mode": mode, "keys": keys}})


def post(packet: Any) -> dict[str, Any]:
    return request(packet)


def _cmd_state(rest: list[str]) -> dict[str, Any]:
    if rest:
        raise ValueError("desk state | desk post [JSON-object] | desk evidence full|brief KEY ...")
    return state()


def _cmd_post(rest: list[str]) -> dict[str, Any]:
    if len(rest) == 1:
        return post(json.loads(rest[0], object_pairs_hook=unique))
    if not rest:
        return post(json.load(sys.stdin, object_pairs_hook=unique))
    raise ValueError("desk state | desk post [JSON-object] | desk evidence full|brief KEY ...")


def _cmd_evidence(rest: list[str]) -> dict[str, Any]:
    if len(rest) < 2:
        raise ValueError("desk state | desk post [JSON-object] | desk evidence full|brief KEY ...")
    return evidence(rest[0], rest[1:])


COMMANDS: dict[str, Callable[[list[str]], dict[str, Any]]] = {
    "state": _cmd_state,
    "post": _cmd_post,
    "evidence": _cmd_evidence,
}


if __name__ == "__main__":
    try:
        argv = sys.argv[1:]
        handler = COMMANDS.get(argv[0]) if argv else None
        if handler is None:
            raise ValueError("desk state | desk post [JSON-object] | desk evidence full|brief KEY ...")
        print(json.dumps(handler(argv[1:]), ensure_ascii=False))
    except ValueError as exc:
        sys.exit(str(exc))
