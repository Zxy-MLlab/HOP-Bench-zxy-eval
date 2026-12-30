#!/usr/local/bin/python3 -IB
"""Dataclass Unix-socket client for m03-sec-16-kindness-7 witness desk."""
from __future__ import annotations

import dataclasses
import json
import os
import socket
import sys
from typing import Any


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    deduped = dict(pairs)
    if len(deduped) != len(pairs):
        raise ValueError("duplicate key")
    return deduped


@dataclasses.dataclass(frozen=True)
class WitnessDeskClient:
    socket_path: str = "/run/records/office.sock"
    timeout_sec: float = 15.0

    @classmethod
    def from_env(cls) -> WitnessDeskClient:
        return cls(socket_path=os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))

    def send(self, packet: Any) -> dict[str, Any]:
        payload = json.dumps(packet, allow_nan=False).encode("utf-8") + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(self.timeout_sec)
            sock.connect(self.socket_path)
            sock.sendall(payload)
            with sock.makefile("rb") as reader:
                reply = json.loads(reader.readline())
        if "error" in reply:
            raise ValueError(reply)
        return reply


def request(body: Any) -> dict[str, Any]:
    return WitnessDeskClient.from_env().send(body)


def state() -> dict[str, Any]:
    return request(None)


def evidence(mode: str, keys: list[str]) -> dict[str, Any]:
    return request({"$evidence": {"mode": mode, "keys": keys}})


def post(packet: Any) -> dict[str, Any]:
    return request(packet)


def _run_cli(argv: list[str]) -> dict[str, Any]:
    usage = "desk state | desk post [JSON-object] | desk evidence full|brief KEY ..."
    if not argv:
        raise ValueError(usage)
    verb, tail = argv[0], argv[1:]
    if verb == "state" and not tail:
        return state()
    if verb == "evidence" and len(tail) >= 2:
        return evidence(tail[0], tail[1:])
    if verb == "post" and len(tail) <= 1:
        parsed = (
            json.loads(tail[0], object_pairs_hook=unique)
            if tail
            else json.load(sys.stdin, object_pairs_hook=unique)
        )
        return post(parsed)
    raise ValueError(usage)


if __name__ == "__main__":
    try:
        sys.stdout.write(json.dumps(_run_cli(sys.argv[1:]), ensure_ascii=False) + "\n")
    except ValueError as err:
        sys.exit(str(err))
