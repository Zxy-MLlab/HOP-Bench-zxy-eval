#!/usr/bin/env python3
"""Asyncio Protocol HTTP/1.1 vaccine immunogenicity server with @route decorators (m04-med-09-realxuzijun)."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import imm_seed
from imm_engine import ImmunogenicityEngine

RouteFn = Callable[[ImmunogenicityEngine, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]]
_ROUTE_REGISTRY: list[tuple[str, tuple[str, ...], RouteFn]] = []


def route(method: str, template: str) -> Callable[[RouteFn], RouteFn]:
    """Decorator registering an HTTP verb and slash-delimited route template."""
    verb = method.upper()
    parts = tuple(seg for seg in template.split("/") if seg)

    def decorator(fn: RouteFn) -> RouteFn:
        _ROUTE_REGISTRY.append((verb, parts, fn))
        return fn

    return decorator


@route("GET", "/health")
def handle_health(_eng: ImmunogenicityEngine, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"ok": True}


@route("GET", "/api/imm/arms")
def handle_arms(eng: ImmunogenicityEngine, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"intervals": list(imm_seed.INTERVALS), "arms": eng.query_arms()}


@route("GET", "/api/imm/assay-calibration")
def handle_calibration(_eng: ImmunogenicityEngine, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"adjuvant_potency_weight": dict(imm_seed.ASSAY_CALIBRATION)}


@route("GET", "/api/imm/dsmb-criteria")
def handle_criteria(_eng: ImmunogenicityEngine, _params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, dict(imm_seed.DSMB_CRITERIA)


@route("GET", "/api/imm/stream/{interval}")
def handle_stream(eng: ImmunogenicityEngine, params: dict[str, str], _body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    iv = params["interval"].upper()
    records = eng.build_interval_records(iv)
    if records is None:
        return 404, {"error": "unknown_interval"}
    return 200, {"interval": iv, "records": records}


@route("POST", "/api/imm/lock-check")
def handle_lock_check(_eng: ImmunogenicityEngine, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    arms = sorted(body.get("evaluable_arms") or [])
    return 200, {"lock_token": imm_seed.LOCK_TOKEN, "evaluable_count": len(arms)}


@route("POST", "/api/imm/signoff")
def handle_signoff(eng: ImmunogenicityEngine, _params: dict[str, str], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    arms = sorted(body.get("evaluable_arms") or [])
    total = int(body.get("total_immunogenicity_score", -1))
    tok = str(body.get("lock_token", ""))
    receipt = eng.persist_signoff(arms, total, tok)
    return 200, {"status": "SIGNED_OFF", "seal": receipt.seal}


def match_registered_route(method: str, path: str) -> tuple[RouteFn | None, dict[str, str]]:
    incoming = tuple(seg for seg in path.split("/") if seg)
    for verb, pattern, fn in _ROUTE_REGISTRY:
        if verb != method or len(pattern) != len(incoming):
            continue
        captured: dict[str, str] = {}
        matched = True
        for pat_seg, got_seg in zip(pattern, incoming):
            if pat_seg.startswith("{") and pat_seg.endswith("}"):
                captured[pat_seg[1:-1]] = got_seg
            elif pat_seg != got_seg:
                matched = False
                break
        if matched:
            return fn, captured
    return None, {}


class ImmHttpProtocol(asyncio.Protocol):
    """Low-level asyncio.Protocol parsing HTTP/1.1 requests incrementally from TCP chunks."""

    def __init__(self, engine: ImmunogenicityEngine) -> None:
        self._engine = engine
        self._transport: asyncio.Transport | None = None
        self._buf = bytearray()
        self._head_parsed = False
        self._method = ""
        self._path = ""
        self._body_offset = 0
        self._content_length = 0
        self._finished = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def data_received(self, data: bytes) -> None:
        if self._finished:
            return
        self._buf.extend(data)
        if not self._head_parsed:
            sep_idx = self._buf.find(b"\r\n\r\n")
            if sep_idx < 0:
                return
            self._parse_headers(bytes(self._buf[:sep_idx]))
            self._body_offset = sep_idx + 4
            self._head_parsed = True

        if len(self._buf) < self._body_offset + self._content_length:
            return
        self._finished = True
        raw_body = bytes(self._buf[self._body_offset : self._body_offset + self._content_length])
        self._dispatch_and_reply(raw_body)

    def _parse_headers(self, raw_head: bytes) -> None:
        lines = raw_head.decode("iso-8859-1").split("\r\n")
        req_parts = lines[0].split(" ", 2)
        self._method = req_parts[0].upper() if req_parts else "GET"
        self._path = urlsplit(req_parts[1]).path if len(req_parts) >= 2 else "/"
        hdrs: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        self._content_length = int(hdrs.get("content-length", "0") or "0")

    def _dispatch_and_reply(self, raw_body: bytes) -> None:
        req_json: dict[str, Any] | None = None
        if self._method == "POST":
            req_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}

        fn, params = match_registered_route(self._method, self._path)
        if fn is None:
            status, payload = 404, {"error": "not_found"}
        else:
            status, payload = fn(self._engine, params, req_json or {})

        if self._path != "/health":
            self._engine.record_audit(self._method, self._path, status, req_json)

        wire_body = json.dumps(payload).encode("utf-8")
        phrase = http.HTTPStatus(status).phrase
        wire_head = (
            f"HTTP/1.1 {status} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(wire_body)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii")
        if self._transport is not None:
            self._transport.write(wire_head + wire_body)
            self._transport.close()


async def run_protocol_server(host: str, port: int, state_dir: Path, log_dir: Path) -> None:
    engine = ImmunogenicityEngine(state_dir, log_dir)
    loop = asyncio.get_running_loop()
    srv = await loop.create_server(lambda: ImmHttpProtocol(engine), host=host, port=port)
    async with srv:
        await srv.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description="Vaccine immunogenicity asyncio.Protocol HTTP service")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9041)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    try:
        asyncio.run(run_protocol_server(args.host, args.port, args.state_dir, args.log_dir))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
