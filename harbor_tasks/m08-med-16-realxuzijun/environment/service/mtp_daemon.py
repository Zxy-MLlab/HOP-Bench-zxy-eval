#!/usr/bin/env python3
"""ThreadingTCPServer + custom HTTP framer + command-pattern daemon for Trauma MTP (m08-med-16-realxuzijun)."""
from __future__ import annotations

import argparse
import json
import socket
import socketserver
import sqlite3
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlparse

from mtp_commands import (
    BaseMtpCmd,
    CheckpointCmd,
    ErrorCmd,
    FinalizeCmd,
    HandoffCmd,
    HealthCmd,
    MtpLedger,
    OpenCmd,
    OrdersCmd,
    StatusCmd,
)

HEADER_DELIM = b"\r\n\r\n"
RECV_CHUNK = 4096


def recv_http_frame(sock: socket.socket) -> tuple[str, str, dict[str, str], bytes] | None:
    """Read a single HTTP/1.x request frame directly from a TCP socket."""
    buf = bytearray()
    while HEADER_DELIM not in buf:
        chunk = sock.recv(RECV_CHUNK)
        if not chunk:
            return None
        buf.extend(chunk)
        if len(buf) > 1_048_576:
            return None

    sep_idx = buf.index(HEADER_DELIM)
    head_raw = bytes(buf[:sep_idx]).decode("iso-8859-1")
    body_buf = bytearray(buf[sep_idx + len(HEADER_DELIM) :])

    lines = head_raw.split("\r\n")
    if not lines:
        return None
    req_parts = lines[0].split(" ", 2)
    if len(req_parts) < 2:
        return None
    method = req_parts[0].upper()
    path = urlparse(req_parts[1]).path

    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            name, val = line.split(":", 1)
            headers[name.strip().lower()] = val.strip()

    expected_len = 0
    if "content-length" in headers:
        try:
            expected_len = max(0, int(headers["content-length"]))
        except ValueError:
            expected_len = 0

    while len(body_buf) < expected_len:
        more = sock.recv(min(RECV_CHUNK, expected_len - len(body_buf)))
        if not more:
            break
        body_buf.extend(more)

    return method, path, headers, bytes(body_buf[:expected_len])


def encode_http_frame(status: int, payload: dict) -> bytes:
    """Serialize a JSON payload into an HTTP/1.1 wire response."""
    body = json.dumps(payload, indent=2).encode("utf-8")
    phrase = HTTPStatus(status).phrase
    header = (
        f"HTTP/1.1 {status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    return header + body


def build_command(method: str, path: str, body_bytes: bytes) -> BaseMtpCmd:
    if method == "GET":
        if path == "/health":
            return HealthCmd()
        if path == "/api/mtp/status":
            return StatusCmd()
        if path == "/api/mtp/opening":
            return OpenCmd()
        if path.startswith("/api/mtp/orders/"):
            return OrdersCmd(path.split("/")[-1])
        if path.startswith("/api/mtp/checkpoint/"):
            return CheckpointCmd(path.split("/")[-1])
        return ErrorCmd(404, "not_found")

    if method == "POST":
        try:
            parsed = json.loads(body_bytes.decode("utf-8"))
        except Exception:
            parsed = None
        if not isinstance(parsed, dict):
            return ErrorCmd(400, "invalid_json")
        if path == "/api/mtp/handoff":
            return HandoffCmd(parsed)
        if path == "/api/mtp/close":
            return FinalizeCmd(parsed)
        return ErrorCmd(404, "not_found")

    return ErrorCmd(404, "not_found")


class MtpTcpHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(15.0)
        frame = recv_http_frame(self.request)
        if frame is None:
            return
        method, path, _headers, body_bytes = frame
        cmd = build_command(method, path, body_bytes)

        ledger: MtpLedger = self.server.ledger  # type: ignore[attr-defined]
        if isinstance(cmd, HealthCmd):
            wire = encode_http_frame(200, {"status": "ok", "service": "mtp_ho"})
            self.request.sendall(wire)
            return

        with ledger.mutex, sqlite3.connect(str(ledger.db_path)) as conn:
            result = cmd.run(ledger, conn)
            wire = encode_http_frame(result.status, result.body)
            self.request.sendall(wire)
            if result.audit:
                ledger.write_audit(method, path, result.status, result.detail)


class MtpDaemonServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, bind_addr: tuple[str, int], ledger: MtpLedger) -> None:
        self.ledger = ledger
        super().__init__(bind_addr, MtpTcpHandler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Trauma MTP TCP Command Daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8981)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/mtp_ho/mtp.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = parser.parse_args()

    ledger = MtpLedger(args.db, args.log_dir, args.workspace)
    with MtpDaemonServer((args.host, args.port), ledger) as daemon:
        try:
            daemon.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
