#!/usr/bin/env python3
"""Asyncio Protocol HTTP/1.1 daemon with @route decorator registry (m04-sec-11-lh)."""
from __future__ import annotations

import argparse
import asyncio
from http import HTTPStatus
import json
from pathlib import Path
import re
from typing import Any, Callable, NamedTuple
from urllib.parse import urlsplit

from egr_engine import EgressPerimeterEngine, ServiceReply


RouteHandler = Callable[[EgressPerimeterEngine, dict[str, str], dict[str, Any] | None], ServiceReply]


class RouteEntry(NamedTuple):
    verb: str
    regex: re.Pattern[str]
    handler: RouteHandler


ROUTE_REGISTRY: list[RouteEntry] = []


def route(verb: str, template: str) -> Callable[[RouteHandler], RouteHandler]:
    """Decorator registering HTTP routes supporting {param} path captures."""
    pattern_text = "^" + re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", r"(?P<\1>[^/]+)", template) + "$"
    compiled = re.compile(pattern_text)

    def register(fn: RouteHandler) -> RouteHandler:
        ROUTE_REGISTRY.append(RouteEntry(verb.upper(), compiled, fn))
        return fn

    return register


@route("GET", "/health")
def _ep_health(eng: EgressPerimeterEngine, params: dict[str, str], body: dict[str, Any] | None) -> ServiceReply:
    return ServiceReply(200, {"ok": True})


@route("GET", "/api/egress/zones")
def _ep_zones(eng: EgressPerimeterEngine, params: dict[str, str], body: dict[str, Any] | None) -> ServiceReply:
    return eng.baseline_zones()


@route("GET", "/api/egress/epoch/{epoch_id}")
def _ep_epoch(eng: EgressPerimeterEngine, params: dict[str, str], body: dict[str, Any] | None) -> ServiceReply:
    return eng.stream_epoch_flows(params["epoch_id"])


@route("POST", "/api/egress/verify/{epoch_id}")
def _ep_verify(eng: EgressPerimeterEngine, params: dict[str, str], body: dict[str, Any] | None) -> ServiceReply:
    cid = str((body or {}).get("change_id", ""))
    return eng.persist_verification(params["epoch_id"], cid)


@route("POST", "/api/egress/quotas")
def _ep_quotas(eng: EgressPerimeterEngine, params: dict[str, str], body: dict[str, Any] | None) -> ServiceReply:
    total = int((body or {}).get("total_egress_risk", -1))
    return eng.persist_quota_check(total)


@route("POST", "/api/egress/commit")
def _ep_commit(eng: EgressPerimeterEngine, params: dict[str, str], body: dict[str, Any] | None) -> ServiceReply:
    payload = body or {}
    total = int(payload.get("total_egress_risk", -1))
    zones = list(payload.get("active_zones") or [])
    return eng.persist_commit(total, zones)


def dispatch_registered_route(
    eng: EgressPerimeterEngine,
    verb: str,
    path: str,
    body: dict[str, Any] | None,
) -> ServiceReply:
    for entry in ROUTE_REGISTRY:
        if entry.verb != verb:
            continue
        matched = entry.regex.match(path)
        if matched is not None:
            return entry.handler(eng, matched.groupdict(), body)
    return ServiceReply(404, {"error": "not_found"})


def serialize_http_reply(reply: ServiceReply) -> bytes:
    try:
        phrase = HTTPStatus(reply.status).phrase
    except ValueError:
        phrase = "OK"
    body_raw = json.dumps(reply.body).encode("utf-8")
    wire_head = (
        f"HTTP/1.1 {reply.status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body_raw)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("latin-1")
    return wire_head + body_raw


class EgressHttpProtocol(asyncio.Protocol):
    """Low-level asyncio.Protocol parser and dispatcher for HTTP/1.1 requests."""

    def __init__(self, engine: EgressPerimeterEngine) -> None:
        self._engine = engine
        self._transport: asyncio.Transport | None = None
        self._buf = bytearray()
        self._handled = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def data_received(self, data: bytes) -> None:
        if self._handled:
            return
        self._buf.extend(data)
        marker = self._buf.find(b"\r\n\r\n")
        if marker < 0:
            return

        head_block = bytes(self._buf[:marker]).decode("latin-1")
        lines = head_block.split("\r\n")
        if not lines:
            self._close_now()
            return

        req_parts = lines[0].split(" ")
        if len(req_parts) < 2:
            self._close_now()
            return
        verb = req_parts[0].upper()
        path = urlsplit(req_parts[1]).path

        headers: dict[str, str] = {}
        for hdr in lines[1:]:
            if ":" in hdr:
                k, v = hdr.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        expected_len = int(headers.get("content-length", "0") or "0")
        body_start = marker + 4
        if len(self._buf) < body_start + expected_len:
            return

        self._handled = True
        raw_body = bytes(self._buf[body_start : body_start + expected_len])
        req_json: dict[str, Any] | None = None
        if verb == "POST":
            req_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}

        reply = dispatch_registered_route(self._engine, verb, path, req_json)
        if path != "/health":
            self._engine.record_audit(verb, path, reply.status, req_json)

        if self._transport is not None:
            self._transport.write(serialize_http_reply(reply))
            self._transport.close()

    def _close_now(self) -> None:
        self._handled = True
        if self._transport is not None:
            self._transport.close()


async def serve_forever(host: str, port: int, state_dir: Path, log_dir: Path) -> None:
    engine = EgressPerimeterEngine(state_dir, log_dir)
    loop = asyncio.get_running_loop()
    server = await loop.create_server(
        lambda: EgressHttpProtocol(engine),
        host=host,
        port=port,
        reuse_address=True,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description="Zero-trust egress asyncio.Protocol HTTP daemon")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9052)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    opts = ap.parse_args()
    asyncio.run(serve_forever(opts.host, opts.port, opts.state_dir, opts.log_dir))


if __name__ == "__main__":
    main()
