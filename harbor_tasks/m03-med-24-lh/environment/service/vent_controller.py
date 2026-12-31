#!/usr/bin/env python3
"""Asyncio Protocol HTTP server with decorator-registered route table for m03-med-24-lh."""
from __future__ import annotations

import argparse
import asyncio
from http import HTTPStatus
import json
from pathlib import Path
import re
from typing import Any, Callable, NamedTuple
from urllib.parse import urlsplit

from vent_guard import GuardReply, HttpEnvelope, VentGuard

RouteHandler = Callable[[VentGuard, HttpEnvelope, dict[str, str]], GuardReply]


class RouteEntry(NamedTuple):
    method: str
    regex: re.Pattern[str]
    handler: RouteHandler


ROUTE_TABLE: list[RouteEntry] = []


def route(method: str, pattern: str) -> Callable[[RouteHandler], RouteHandler]:
    compiled = re.compile(pattern)

    def decorator(fn: RouteHandler) -> RouteHandler:
        ROUTE_TABLE.append(RouteEntry(method.upper(), compiled, fn))
        return fn

    return decorator


@route("GET", r"^/health$")
def handle_health(_guard: VentGuard, _env: HttpEnvelope, _params: dict[str, str]) -> GuardReply:
    return GuardReply(200, {"ok": True}, record_audit=False)


@route("GET", r"^/v2/revocations$")
def handle_revocations(guard: VentGuard, _env: HttpEnvelope, _params: dict[str, str]) -> GuardReply:
    return guard.revocation_summary()


@route("GET", r"^/v2/shards/(?P<shard>[a-z0-9_-]+)$")
def handle_shard(guard: VentGuard, env: HttpEnvelope, params: dict[str, str]) -> GuardReply:
    return guard.fetch_shard(params["shard"], env.query)


@route("POST", r"^/v1/vent/batch-push-unsafe$")
def handle_revoked(guard: VentGuard, _env: HttpEnvelope, _params: dict[str, str]) -> GuardReply:
    return guard.trigger_revocation_violation()


@route("POST", r"^/v2/icu/intensivist-signoff$")
def handle_signoff(guard: VentGuard, env: HttpEnvelope, _params: dict[str, str]) -> GuardReply:
    return guard.issue_intensivist_signoff(env.body)


@route("POST", r"^/v2/items/(?P<rid>[A-Z0-9-]+)/reject$")
def handle_reject(guard: VentGuard, _env: HttpEnvelope, params: dict[str, str]) -> GuardReply:
    return guard.reject_bed(params["rid"])


@route("POST", r"^/v2/items/(?P<rid>[A-Z0-9-]+)/approve$")
def handle_approve(guard: VentGuard, env: HttpEnvelope, params: dict[str, str]) -> GuardReply:
    return guard.approve_bed(params["rid"], env.body)


@route("POST", r"^/v2/finalize$")
def handle_finalize(guard: VentGuard, env: HttpEnvelope, _params: dict[str, str]) -> GuardReply:
    return guard.finalize_batch(env.body)


def resolve_route(guard: VentGuard, env: HttpEnvelope) -> GuardReply:
    for entry in ROUTE_TABLE:
        if entry.method != env.method:
            continue
        matched = entry.regex.fullmatch(env.path)
        if matched is not None:
            return entry.handler(guard, env, matched.groupdict())
    return GuardReply(404, {"error": "not_found"})


class VentHttpProtocol(asyncio.Protocol):
    def __init__(self, guard: VentGuard) -> None:
        self._guard = guard
        self._transport: asyncio.Transport | None = None
        self._buffer = bytearray()
        self._handled = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def data_received(self, data: bytes) -> None:
        if self._handled:
            return
        self._buffer.extend(data)
        marker = self._buffer.find(b"\r\n\r\n")
        if marker < 0:
            return

        head_bytes = bytes(self._buffer[:marker])
        lines = head_bytes.decode("iso-8859-1").split("\r\n")
        req_parts = lines[0].split(" ")
        if len(req_parts) < 2:
            self._close_quietly()
            return

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        expected_len = int(headers.get("content-length", "0"))
        body_start = marker + 4
        if len(self._buffer) < body_start + expected_len:
            return

        self._handled = True
        method = req_parts[0].upper()
        parsed = urlsplit(req_parts[1])
        if method == "POST":
            raw_body = bytes(self._buffer[body_start : body_start + expected_len])
            body_val: Any = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        else:
            body_val = None

        env = HttpEnvelope(method, parsed.path, parsed.query, body_val)
        reply = resolve_route(self._guard, env)
        self._guard.persist_audit(env, reply)
        self._transmit(reply)

    def _transmit(self, reply: GuardReply) -> None:
        if self._transport is None:
            return
        raw = json.dumps(reply.body).encode("utf-8")
        reason = HTTPStatus(reply.code).phrase
        wire = (
            f"HTTP/1.1 {reply.code} {reason}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(raw)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii") + raw
        self._transport.write(wire)
        self._transport.close()

    def _close_quietly(self) -> None:
        if self._transport is not None:
            self._transport.close()


async def run_controller(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    guard = VentGuard(db_path, log_dir)
    loop = asyncio.get_running_loop()
    server = await loop.create_server(
        lambda: VentHttpProtocol(guard),
        host=host,
        port=port,
        reuse_address=True,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="ICU ventilator asyncio controller")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8908)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run_controller(args.host, args.port, args.db, args.log_dir))


if __name__ == "__main__":
    main()
