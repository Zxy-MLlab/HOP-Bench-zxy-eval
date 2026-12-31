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


def _cmd_state(rest: list[str]) -> dict[str, Any]:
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
            raise ValueError("desk state [--page N] [--per-page N] | desk post [JSON-object] | desk evidence full|brief KEY ...")
    return state(page=page, per_page=per_page, limit=limit, all_items=all_items)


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
