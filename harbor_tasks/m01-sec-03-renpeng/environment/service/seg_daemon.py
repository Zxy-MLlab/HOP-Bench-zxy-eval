#!/usr/bin/env python3
"""Socketserver ThreadingTCPServer with raw HTTP/1.1 framing for m01-sec-03-renpeng."""
from __future__ import annotations

import argparse
import http
import json
import socketserver
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlsplit

from seg_commands import CommandBus, SegContext


def read_http_request(rfile: BinaryIO, wfile: BinaryIO) -> tuple[str, str, bytes] | None:
    first = rfile.readline(65536)
    if not first:
        return None
    parts = first.decode("iso-8859-1").strip().split(" ")
    if len(parts) < 2:
        return ("", "", b"")
    method = parts[0].upper()
    path = urlsplit(parts[1]).path

    headers: dict[str, str] = {}
    while True:
        raw_line = rfile.readline(65536)
        if raw_line in (b"", b"\r\n", b"\n"):
            break
        decoded = raw_line.decode("iso-8859-1").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    if headers.get("expect", "").lower() == "100-continue":
        wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        wfile.flush()

    body_len = int(headers.get("content-length", "0") or "0")
    payload = rfile.read(body_len) if body_len > 0 else b""
    return method, path, payload


def write_http_json(wfile: BinaryIO, status: int, body: dict[str, Any]) -> None:
    try:
        phrase = http.HTTPStatus(status).phrase
    except ValueError:
        phrase = "OK"
    encoded = (json.dumps(body, indent=2) + "\n").encode("utf-8")
    frame = (
        f"HTTP/1.1 {status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(encoded)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + encoded
    wfile.write(frame)
    wfile.flush()


class SegTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], bus: CommandBus) -> None:
        self.bus = bus
        super().__init__(server_address, SegStreamHandler)


class SegStreamHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        parsed = read_http_request(self.rfile, self.wfile)
        if parsed is None:
            return
        method, path, raw_body = parsed
        if not method:
            write_http_json(self.wfile, 400, {"error": "malformed_request"})
            return

        if method == "GET" and path == "/health":
            write_http_json(self.wfile, 200, {"status": "ok", "service": "seg_daemon"})
            return

        if method == "POST" and path == "/cmd":
            text = raw_body.decode("utf-8") if raw_body else "{}"
            try:
                envelope = json.loads(text)
            except Exception:
                write_http_json(self.wfile, 400, {"error": "invalid_json"})
                return
            if not isinstance(envelope, dict):
                write_http_json(self.wfile, 400, {"error": "invalid_json"})
                return
            cmd_name = str(envelope.get("cmd", ""))
            cmd_args = envelope.get("args") or {}
            status, reply = self.server.bus.invoke(cmd_name, cmd_args)  # type: ignore[attr-defined]
            write_http_json(self.wfile, status, reply)
            return

        write_http_json(self.wfile, 404, {"error": "not_found"})


def main() -> None:
    parser = argparse.ArgumentParser(description="Zero-trust micro-segmentation TCP daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9012)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/seg_loop/segmentation.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    opts = parser.parse_args()

    bus = CommandBus(SegContext(opts.db, opts.log_dir))
    server = SegTCPServer((opts.host, opts.port), bus)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
