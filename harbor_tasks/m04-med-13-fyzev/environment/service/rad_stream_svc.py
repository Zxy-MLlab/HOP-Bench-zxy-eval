#!/usr/bin/env python3
"""Asyncio Protocol HTTP/1.1 service with @route decorators for m04-med-13-fyzev."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, NamedTuple
from urllib.parse import urlsplit

import rad_seed
from rad_archive_engine import RadArchiveEngine, RouteReply, WINDOW_SLOTS

RouteHandler = Callable[[RadArchiveEngine, dict[str, str], dict[str, Any] | None], RouteReply]


class CompiledRoute(NamedTuple):
    method: str
    pattern: re.Pattern[str]
    handler: RouteHandler


class RouteRegistry:
    """Decorator-driven HTTP route collector supporting {param} path placeholders."""

    def __init__(self) -> None:
        self._routes: list[CompiledRoute] = []

    def route(self, method: str, template: str) -> Callable[[RouteHandler], RouteHandler]:
        regex_src = "^" + re.sub(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}", r"(?P<\1>[^/]+)", template) + "$"
        compiled = re.compile(regex_src)

        def decorator(fn: RouteHandler) -> RouteHandler:
            self._routes.append(CompiledRoute(method.upper(), compiled, fn))
            return fn

        return decorator

    def resolve(
        self,
        engine: RadArchiveEngine,
        method: str,
        path: str,
        body: dict[str, Any] | None,
    ) -> RouteReply:
        upper_m = method.upper()
        for entry in self._routes:
            if entry.method != upper_m:
                continue
            matched = entry.pattern.match(path)
            if matched is not None:
                return entry.handler(engine, matched.groupdict(), body)
        return RouteReply(404, {"error": "not_found"})


router = RouteRegistry()


@router.route("GET", "/health")
def _handle_health(_eng: RadArchiveEngine, _params: dict[str, str], _body: dict[str, Any] | None) -> RouteReply:
    return RouteReply(200, {"ok": True}, skip_audit=True)


@router.route("GET", "/api/rad/suites")
def _handle_suites(eng: RadArchiveEngine, _params: dict[str, str], _body: dict[str, Any] | None) -> RouteReply:
    return RouteReply(200, {"windows": list(WINDOW_SLOTS), "suites": eng.fetch_all_suites()})


@router.route("GET", "/api/rad/modality-limits")
def _handle_limits(_eng: RadArchiveEngine, _params: dict[str, str], _body: dict[str, Any] | None) -> RouteReply:
    return RouteReply(200, {"standard": "ACR-DRL-2026", "weights": rad_seed.MODALITY_WEIGHTS})


@router.route("GET", "/api/rad/windows/{window}")
def _handle_window(eng: RadArchiveEngine, params: dict[str, str], _body: dict[str, Any] | None) -> RouteReply:
    win = params["window"].upper()
    if win not in WINDOW_SLOTS:
        return RouteReply(404, {"error": "unknown_window"})
    return RouteReply(200, {"window": win, "records": eng.build_archive_window(win)})


@router.route("POST", "/api/rad/session/open")
def _handle_open(eng: RadArchiveEngine, _params: dict[str, str], _body: dict[str, Any] | None) -> RouteReply:
    return RouteReply(200, {"status": "OPENED", "session_id": eng.open_dose_session()})


@router.route("POST", "/api/rad/stage")
def _handle_stage(eng: RadArchiveEngine, _params: dict[str, str], body: dict[str, Any] | None) -> RouteReply:
    doc = body or {}
    ticket = eng.stage_dose_summary(
        str(doc.get("session_id", "")),
        sorted(doc.get("active_suites") or []),
        int(doc.get("total_exams", -1)),
    )
    if ticket is None:
        return RouteReply(400, {"error": "invalid_session"})
    return RouteReply(200, {"status": "STAGED", "stage_ticket": ticket})


@router.route("POST", "/api/rad/seal")
def _handle_seal(eng: RadArchiveEngine, _params: dict[str, str], body: dict[str, Any] | None) -> RouteReply:
    doc = body or {}
    ok = eng.commit_registry_seal(
        str(doc.get("stage_ticket", "")),
        int(doc.get("total_dose_risk_index", -1)),
    )
    if not ok:
        return RouteReply(400, {"error": "invalid_stage_ticket"})
    return RouteReply(200, {"status": "SEALED", "registry_seal": rad_seed.REGISTRY_SEAL})


class RadHttpProtocol(asyncio.Protocol):
    """Low-level asyncio.Protocol implementing incremental HTTP/1.1 framing."""

    def __init__(self, engine: RadArchiveEngine, registry: RouteRegistry) -> None:
        self._engine = engine
        self._registry = registry
        self._transport: asyncio.Transport | None = None
        self._buf = bytearray()
        self._handled = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def data_received(self, data: bytes) -> None:
        if self._handled:
            return
        self._buf.extend(data)
        self._try_process()

    def _try_process(self) -> None:
        sep_idx = self._buf.find(b"\r\n\r\n")
        if sep_idx < 0:
            return
        header_raw = bytes(self._buf[:sep_idx]).decode("iso-8859-1")
        lines = header_raw.split("\r\n")
        if not lines or " " not in lines[0]:
            self._close_now()
            return

        req_parts = lines[0].split(" ")
        verb = req_parts[0].upper()
        path = urlsplit(req_parts[1]).path

        hdr_map: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                hdr_map[k.strip().lower()] = v.strip()

        expected_len = int(hdr_map.get("content-length", "0"))
        body_start = sep_idx + 4
        if len(self._buf) < body_start + expected_len:
            return

        self._handled = True
        body_bytes = bytes(self._buf[body_start : body_start + expected_len])
        req_body: dict[str, Any] | None = None
        if verb == "POST":
            req_body = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}

        reply = self._registry.resolve(self._engine, verb, path, req_body)
        if not reply.skip_audit:
            self._engine.record_audit(verb, path, reply.status, req_body)
        self._write_reply(reply)

    def _write_reply(self, reply: RouteReply) -> None:
        if self._transport is None:
            return
        raw = json.dumps(reply.payload).encode("utf-8")
        phrase = http.HTTPStatus(reply.status).phrase
        wire = (
            f"HTTP/1.1 {reply.status} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(raw)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + raw
        self._transport.write(wire)
        self._transport.close()

    def _close_now(self) -> None:
        self._handled = True
        if self._transport is not None:
            self._transport.close()


async def _serve_forever(host: str, port: int, engine: RadArchiveEngine) -> None:
    loop = asyncio.get_running_loop()
    kwargs: dict[str, Any] = {}
    if os.name != "nt":
        kwargs["reuse_address"] = True
    server = await loop.create_server(
        lambda: RadHttpProtocol(engine, router),
        host,
        port,
        **kwargs,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    cli = argparse.ArgumentParser()
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9045)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    ns = cli.parse_args()
    engine = RadArchiveEngine(ns.state_dir, ns.log_dir)
    asyncio.run(_serve_forever(ns.host, ns.port, engine))


if __name__ == "__main__":
    main()
