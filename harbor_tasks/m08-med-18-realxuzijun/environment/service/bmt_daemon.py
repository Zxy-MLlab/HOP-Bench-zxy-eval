#!/usr/bin/env python3
"""Asyncio.Protocol HTTP/1.1 daemon for Pediatric Oncology BMT Engraftment Ledger (m08-med-18-realxuzijun)."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from bmt_engine import BmtLedgerEngine


def format_http_reply(status: int, body: dict[str, Any]) -> bytes:
    try:
        reason = http.HTTPStatus(status).phrase
    except ValueError:
        reason = "OK"
    encoded = json.dumps(body, indent=2).encode("utf-8")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(encoded)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    return head + encoded


class BmtHttpProtocol(asyncio.Protocol):
    def __init__(self, engine: BmtLedgerEngine) -> None:
        self._engine = engine
        self._transport: asyncio.Transport | None = None
        self._buffer = bytearray()
        self._head_parsed = False
        self._method = ""
        self._path = ""
        self._content_length = 0
        self._body_offset = 0
        self._responded = False

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]

    def data_received(self, data: bytes) -> None:
        if self._responded or self._transport is None:
            return
        self._buffer.extend(data)

        if not self._head_parsed:
            sep = self._buffer.find(b"\r\n\r\n")
            if sep == -1:
                return
            head_bytes = bytes(self._buffer[:sep])
            self._body_offset = sep + 4
            lines = head_bytes.decode("iso-8859-1").split("\r\n")
            req_tokens = lines[0].split(" ")
            if len(req_tokens) < 2:
                self._send_and_close(400, {"error": "malformed_request"})
                return
            self._method = req_tokens[0].upper()
            self._path = urlsplit(req_tokens[1]).path
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            if headers.get("expect", "").lower() == "100-continue":
                self._transport.write(b"HTTP/1.1 100 Continue\r\n\r\n")
            try:
                self._content_length = max(0, int(headers.get("content-length", "0") or "0"))
            except ValueError:
                self._content_length = 0
            self._head_parsed = True

        if len(self._buffer) - self._body_offset < self._content_length:
            return

        raw_body = bytes(self._buffer[self._body_offset : self._body_offset + self._content_length])
        outcome = self._engine.dispatch(self._method, self._path, raw_body)
        self._send_and_close(outcome.status, outcome.body)

    def _send_and_close(self, status: int, payload: dict[str, Any]) -> None:
        if self._responded or self._transport is None:
            return
        self._responded = True
        self._transport.write(format_http_reply(status, payload))
        self._transport.close()


async def run_server(host: str, port: int, db_path: Path, log_dir: Path, workspace: Path) -> None:
    engine = BmtLedgerEngine(db_path, log_dir, workspace)
    loop = asyncio.get_running_loop()
    opts: dict[str, Any] = {}
    if os.name != "nt":
        opts["reuse_address"] = True
    server = await loop.create_server(lambda: BmtHttpProtocol(engine), host, port, **opts)
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Pediatric BMT engraftment asyncio.Protocol daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8983)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/bmt_ledger/bmt_ledger.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ns = parser.parse_args()
    try:
        asyncio.run(run_server(ns.host, ns.port, ns.db, ns.log_dir, ns.workspace))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
