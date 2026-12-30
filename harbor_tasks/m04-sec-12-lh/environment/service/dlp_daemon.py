#!/usr/bin/env python3
"""StreamRequestHandler ThreadingTCPServer with HTTP framer for DLP daemon (m04-sec-12-lh)."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from email.parser import BytesHeaderParser
from http import HTTPStatus
import json
from pathlib import Path
import socketserver
from typing import Any
from urllib.parse import urlsplit

from dlp_commands import DlpCommandBus, ProbeHealthCmd, parse_command


@dataclass(slots=True)
class FramedHttpRequest:
    method: str
    path: str
    json_body: dict[str, Any] | None


def parse_stream_frame(rfile: Any) -> FramedHttpRequest | None:
    """Read an HTTP/1.1 request frame using BytesHeaderParser over StreamRequestHandler.rfile."""
    req_line = rfile.readline(16384)
    if not req_line:
        return None
    parts = req_line.decode("latin-1").strip().split()
    if len(parts) < 2:
        return None

    header_chunks: list[bytes] = []
    while True:
        row = rfile.readline(16384)
        if not row or row in (b"\r\n", b"\n"):
            break
        header_chunks.append(row)

    parsed_headers = BytesHeaderParser().parsebytes(b"".join(header_chunks))
    cl_raw = parsed_headers.get("Content-Length", "0")
    content_len = int(cl_raw) if str(cl_raw).strip().isdigit() else 0

    verb = parts[0].upper()
    route = urlsplit(parts[1]).path
    raw_payload = rfile.read(content_len) if content_len > 0 else b""
    body_obj = (json.loads(raw_payload.decode("utf-8")) if raw_payload else {}) if verb == "POST" else None
    return FramedHttpRequest(method=verb, path=route, json_body=body_obj)


def build_handler_class(bus: DlpCommandBus) -> type[socketserver.StreamRequestHandler]:
    class BoundDlpStreamHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            frame = parse_stream_frame(self.rfile)
            if frame is None:
                return
            cmd = parse_command(frame.method, frame.path, frame.json_body)
            code, payload = bus.handle(cmd)
            if not isinstance(cmd, ProbeHealthCmd):
                bus.log_exchange(frame.method, frame.path, code, frame.json_body)

            blob = json.dumps(payload).encode("utf-8")
            reason = HTTPStatus(code).phrase
            header_lines = "\r\n".join(
                (
                    f"HTTP/1.1 {code} {reason}",
                    "Content-Type: application/json",
                    f"Content-Length: {len(blob)}",
                    "Connection: close",
                    "",
                    "",
                )
            )
            self.wfile.write(header_lines.encode("ascii") + blob)
            self.wfile.flush()

    return BoundDlpStreamHandler


def start_tcp_service(host: str, port: int, state_dir: Path, log_dir: Path) -> None:
    bus = DlpCommandBus(state_dir, log_dir)
    handler_cls = build_handler_class(bus)
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer((host, port), handler_cls)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


def main() -> None:
    cli = argparse.ArgumentParser(prog="dlp_daemon")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9053)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    ns = cli.parse_args()
    start_tcp_service(ns.host, ns.port, ns.state_dir, ns.log_dir)


if __name__ == "__main__":
    main()
