#!/usr/bin/env python3
"""ThreadingTCPServer StreamRequestHandler raw HTTP service for m04-med-hf01."""
from __future__ import annotations

import argparse
import http
import json
import socketserver
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlsplit

from hf_commands import HfLedgerContext, resolve_command


class RawHttpFramer:
    """Line-oriented HTTP/1.1 request parser and response writer over buffered streams."""

    @staticmethod
    def read_request(rfile: BinaryIO) -> tuple[str, str, dict[str, Any] | None] | None:
        raw_start = rfile.readline(65536)
        if not raw_start:
            return None
        start_line = raw_start.decode("iso-8859-1").rstrip("\r\n")
        tokens = start_line.split(" ")
        if len(tokens) < 2:
            return None
        verb = tokens[0].upper()
        route = urlsplit(tokens[1]).path

        headers: dict[str, str] = {}
        while True:
            hdr_line = rfile.readline(65536)
            if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                break
            decoded = hdr_line.decode("iso-8859-1").rstrip("\r\n")
            if ":" in decoded:
                name, value = decoded.split(":", 1)
                headers[name.strip().lower()] = value.strip()

        content_len = int(headers.get("content-length", "0"))
        req_body: dict[str, Any] | None = None
        if verb == "POST":
            if content_len > 0:
                blob = rfile.read(content_len)
                req_body = json.loads(blob.decode("utf-8"))
            else:
                req_body = {}
        elif content_len > 0:
            rfile.read(content_len)
        return verb, route, req_body

    @staticmethod
    def write_response(wfile: BinaryIO, code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        phrase = http.HTTPStatus(code).phrase
        header_block = (
            f"HTTP/1.1 {code} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        wfile.write(header_block)
        wfile.write(encoded)
        wfile.flush()


class HfStreamTcpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, bind_addr: tuple[str, int], ctx: HfLedgerContext) -> None:
        self.ledger_ctx = ctx
        super().__init__(bind_addr, HfStreamRequestHandler)


class HfStreamRequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        parsed = RawHttpFramer.read_request(self.rfile)
        if parsed is None:
            return
        verb, route, req_body = parsed
        cmd = resolve_command(verb, route, req_body)
        ctx: HfLedgerContext = self.server.ledger_ctx  # type: ignore[attr-defined]
        status, response_doc = cmd.run(ctx)
        if not cmd.skip_audit:
            ctx.write_audit(verb, route, status, req_body)
        RawHttpFramer.write_response(self.wfile, status, response_doc)


def main() -> None:
    parser = argparse.ArgumentParser(prog="hf_stream_svc")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9047)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    cfg = parser.parse_args()
    ctx = HfLedgerContext(cfg.state_dir, cfg.log_dir)
    with HfStreamTcpServer((cfg.host, cfg.port), ctx) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
