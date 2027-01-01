#!/usr/bin/env python3
"""Asyncio Protocol HTTP server with @route decorators for m06-med-03-felix-robot."""
from __future__ import annotations

import argparse
import asyncio
import json
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import rad_seed as seed
from rad_ledger import LedgerOutcome, RadLedger

RouteHandler = Callable[[RadLedger, dict[str, Any] | None], LedgerOutcome]
ROUTE_REGISTRY: dict[tuple[str, str], RouteHandler] = {}
INCIDENT_PREFIX = "/api/rad/incident/"


def route(method: str, path: str) -> Callable[[RouteHandler], RouteHandler]:
    def register(fn: RouteHandler) -> RouteHandler:
        ROUTE_REGISTRY[(method.upper(), path)] = fn
        return fn

    return register


@route("GET", "/health")
def health_endpoint(_ledger: RadLedger, _body: dict[str, Any] | None) -> LedgerOutcome:
    return LedgerOutcome(200, {"ok": True})


@route("GET", "/api/rad/orders")
def orders_endpoint(ledger: RadLedger, _body: dict[str, Any] | None) -> LedgerOutcome:
    return LedgerOutcome(200, {"queue_id": seed.QUEUE_ID, "orders": ledger.live_orders()})


@route("GET", "/api/rad/vault")
def vault_endpoint(ledger: RadLedger, _body: dict[str, Any] | None) -> LedgerOutcome:
    return LedgerOutcome(200, ledger.vault_info()._asdict())


@route("GET", "/api/rad/locks")
def locks_endpoint(ledger: RadLedger, _body: dict[str, Any] | None) -> LedgerOutcome:
    items = [lk._asdict() for lk in ledger.list_locks()]
    return LedgerOutcome(200, {"locks": items})


@route("POST", "/api/rad/locks/reclaim")
def reclaim_lock_endpoint(ledger: RadLedger, body: dict[str, Any] | None) -> LedgerOutcome:
    lock_id = str((body or {}).get("lock_id", ""))
    return ledger.reclaim_lock(lock_id)


@route("GET", "/api/rad/dispatched")
def dispatched_endpoint(ledger: RadLedger, _body: dict[str, Any] | None) -> LedgerOutcome:
    items = [entry._asdict() for entry in ledger.list_dispatched()]
    return LedgerOutcome(200, {"dispatched": items})


@route("POST", "/api/rad/allocate")
def allocate_endpoint(ledger: RadLedger, body: dict[str, Any] | None) -> LedgerOutcome:
    oid = str((body or {}).get("order_id", ""))
    return ledger.allocate_order(oid)


@route("POST", "/api/rad/dispatch")
def dispatch_endpoint(ledger: RadLedger, body: dict[str, Any] | None) -> LedgerOutcome:
    oid = str((body or {}).get("order_id", ""))
    ver = (body or {}).get("version")
    return ledger.dispatch_order(oid, int(ver) if ver is not None else None)


@route("POST", "/api/rad/close-queue")
def close_queue_endpoint(ledger: RadLedger, _body: dict[str, Any] | None) -> LedgerOutcome:
    return ledger.close_queue()


class RadHttpProtocol(asyncio.Protocol):
    """Low-level asyncio.Protocol framing single HTTP/1.1 JSON requests."""

    def __init__(self, ledger: RadLedger) -> None:
        self._ledger = ledger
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
        head_text = self._buf[:marker].decode("iso-8859-1")
        lines = head_text.split("\r\n")
        req_parts = lines[0].split()
        if len(req_parts) < 2:
            self._finish(400, {"error": "bad_request"})
            return
        method = req_parts[0].upper()
        path = urlsplit(req_parts[1]).path
        hdrs: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                hdrs[k.strip().lower()] = v.strip()
        need = int(hdrs.get("content-length", "0") or "0")
        body_start = marker + 4
        if len(self._buf) < body_start + need:
            return
        self._handled = True
        raw_body = bytes(self._buf[body_start : body_start + need])
        req_obj: dict[str, Any] | None = None
        if method == "POST":
            try:
                req_obj = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                self._finish(400, {"error": "invalid_json"})
                return

        if method == "GET" and path.startswith(INCIDENT_PREFIX):
            inc_id = path[len(INCIDENT_PREFIX) :].strip("/")
            outcome = self._ledger.get_incident(inc_id)
        else:
            handler = ROUTE_REGISTRY.get((method, path))
            if handler is None:
                outcome = LedgerOutcome(404, {"error": "not_found"})
            else:
                outcome = handler(self._ledger, req_obj)

        if path != "/health":
            self._ledger.log_event(method, path, outcome.status, req_obj, outcome.note)
        self._finish(outcome.status, outcome.payload)

    def _finish(self, code: int, payload: dict[str, Any]) -> None:
        if self._transport is None:
            return
        body = json.dumps(payload).encode("utf-8")
        phrase = HTTPStatus(code).phrase
        frame = (
            f"HTTP/1.1 {code} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii") + body
        self._transport.write(frame)
        self._transport.close()


async def run_server(host: str, port: int, ledger: RadLedger) -> None:
    loop = asyncio.get_running_loop()
    srv = await loop.create_server(lambda: RadHttpProtocol(ledger), host, port)
    async with srv:
        await srv.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description="Radiology 2PC Asyncio Route Server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9022)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    opts = ap.parse_args()
    ledger = RadLedger(opts.db_path, opts.log_dir)
    asyncio.run(run_server(opts.host, opts.port, ledger))


if __name__ == "__main__":
    main()
