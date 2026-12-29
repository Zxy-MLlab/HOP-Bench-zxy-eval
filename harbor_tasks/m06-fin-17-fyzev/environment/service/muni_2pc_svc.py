#!/usr/bin/env python3
"""ThreadingTCPServer + StreamRequestHandler 2PC daemon for m06-fin-17-fyzev."""
from __future__ import annotations

import argparse
from email.parser import BytesHeaderParser
from http.client import responses as REASON_MAP
import json
from pathlib import Path
import socketserver
from typing import Any, BinaryIO
from urllib.parse import urlsplit

from muni_commands import ClearingLedger, parse_command


class RawHttpCodec:
    """Minimal HTTP/1.1 wire reader and response serializer over raw byte streams."""

    @staticmethod
    def read_request(rfile: BinaryIO) -> tuple[str, str, dict[str, Any] | None] | None:
        req_line = rfile.readline()
        if not req_line:
            return None
        segs = req_line.decode("latin-1").strip().split()
        if len(segs) < 2:
            return None
        verb, raw_target = segs[0].upper(), segs[1]
        route = urlsplit(raw_target).path

        hdr_chunks: list[bytes] = []
        while True:
            ln = rfile.readline()
            if ln in (b"\r\n", b"\n", b""):
                break
            hdr_chunks.append(ln)
        headers = BytesHeaderParser().parsebytes(b"".join(hdr_chunks))
        nbytes = int(headers.get("Content-Length", "0") or "0")
        raw_body = rfile.read(nbytes) if nbytes > 0 else b""
        payload: dict[str, Any] | None = (
            (json.loads(raw_body.decode("utf-8")) if raw_body else {})
            if verb == "POST"
            else None
        )
        return verb, route, payload

    @staticmethod
    def write_response(wfile: BinaryIO, code: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body).encode("utf-8")
        reason = REASON_MAP.get(code, "OK")
        block = (
            f"HTTP/1.1 {code} {reason}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        wfile.write(block)
        wfile.write(encoded)
        wfile.flush()


class MuniTcpDaemon(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        bind_addr: tuple[str, int],
        handler_cls: type[socketserver.BaseRequestHandler],
        ledger: ClearingLedger,
    ) -> None:
        self.ledger = ledger
        super().__init__(bind_addr, handler_cls)


class MuniConnectionHandler(socketserver.StreamRequestHandler):
    server: MuniTcpDaemon

    def handle(self) -> None:
        req = RawHttpCodec.read_request(self.rfile)
        if req is None:
            return
        verb, route, payload = req
        reply = parse_command(verb, route, payload).execute(self.server.ledger)
        if not reply.quiet:
            self.server.ledger.append_audit(verb, route, reply.code, payload, reply.note)
        RawHttpCodec.write_response(self.wfile, reply.code, reply.body)


def main() -> None:
    cli = argparse.ArgumentParser(description="Municipal Bond Coupon 2PC TCP Daemon")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9019)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    args = cli.parse_args()

    ledger = ClearingLedger(args.state_dir, args.log_dir)
    with MuniTcpDaemon((args.host, args.port), MuniConnectionHandler, ledger) as daemon:
        daemon.serve_forever()


if __name__ == "__main__":
    main()
