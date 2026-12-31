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


def evidence(
    mode: str,
    keys: list[str],
    page: int | None = None,
    per_page: int | None = None,
    limit: int | None = None,
    all_items: bool = False,
) -> dict[str, Any]:
    body: dict[str, Any] = {"mode": mode, "keys": keys}
    body.update(_pagination_params(page=page, per_page=per_page, limit=limit, all_items=all_items))
    return request({"$evidence": body})


def post(packet: Any) -> dict[str, Any]:
    return request(packet)


def _parse_state_tail(tail: list[str], usage: str) -> dict[str, Any]:
    page = per_page = limit = None
    all_items = False
    i = 0
    while i < len(tail):
        tok = tail[i]
        if tok == "--all" or tok in ("all=1", "all=true"):
            all_items = True
            i += 1
        elif tok in ("--page", "--per-page", "--limit") and i + 1 < len(tail):
            val = int(tail[i + 1])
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
            raise ValueError(usage)
    return state(page=page, per_page=per_page, limit=limit, all_items=all_items)


def _run_cli(argv: list[str]) -> dict[str, Any]:
    usage = "desk state [--page N] [--per-page N] | desk post [JSON-object] | desk evidence full|brief KEY ..."
    if not argv:
        raise ValueError(usage)
    verb, tail = argv[0], argv[1:]
    if verb == "state":
        return _parse_state_tail(tail, usage)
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
