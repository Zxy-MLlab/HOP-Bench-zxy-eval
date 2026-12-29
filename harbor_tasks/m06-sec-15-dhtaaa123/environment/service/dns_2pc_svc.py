#!/usr/bin/env python3
"""Raw BaseRequestHandler ThreadingTCPServer for Cloud DNSSEC 2PC Rollover (m06-sec-15-dhtaaa123)."""
from __future__ import annotations

import argparse
import http
import json
import socket
import socketserver
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dns_machine import DnsRolloverMachine

RECV_CHUNK = 4096


def recv_raw_http(sock: socket.socket) -> tuple[str, str, bytes] | None:
    sock.settimeout(15.0)
    buf = bytearray()
    header_end = -1
    while header_end == -1:
        chunk = sock.recv(RECV_CHUNK)
        if not chunk:
            return None
        buf.extend(chunk)
        header_end = buf.find(b"\r\n\r\n")
        if len(buf) > 1_048_576:
            return None

    head_text = bytes(buf[:header_end]).decode("iso-8859-1")
    body_buf = bytearray(buf[header_end + 4 :])
    lines = head_text.split("\r\n")
    tokens = lines[0].split(" ")
    if len(tokens) < 2:
        return ("", "", b"")
    method = tokens[0].upper()
    path = urlsplit(tokens[1]).path

    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    if headers.get("expect", "").lower() == "100-continue":
        sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")

    need = int(headers.get("content-length", "0") or "0")
    while len(body_buf) < need:
        more = sock.recv(min(RECV_CHUNK, need - len(body_buf)))
        if not more:
            break
        body_buf.extend(more)
    return method, path, bytes(body_buf[:need])


def send_raw_http(sock: socket.socket, status: int, payload: dict[str, Any]) -> None:
    try:
        phrase = http.HTTPStatus(status).phrase
    except ValueError:
        phrase = "OK"
    body = json.dumps(payload).encode("utf-8")
    wire = (
        f"HTTP/1.1 {status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    sock.sendall(wire)


class DnsRolloverTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, bind_addr: tuple[str, int], machine: DnsRolloverMachine) -> None:
        self.machine = machine
        super().__init__(bind_addr, RawDnsHttpHandler)


class RawDnsHttpHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        parsed = recv_raw_http(self.request)
        if parsed is None:
            return
        method, path, raw_body = parsed
        if not method:
            send_raw_http(self.request, 400, {"error": "malformed_request"})
            return

        machine: DnsRolloverMachine = self.server.machine  # type: ignore[attr-defined]
        if method == "GET":
            code, reply = machine.handle_get(path)
        elif method == "POST":
            body = json.loads(raw_body.decode("utf-8")) if raw_body.strip() else {}
            code, reply = machine.handle_post(path, body if isinstance(body, dict) else {})
        else:
            code, reply = 405, {"error": "method_not_allowed"}
        send_raw_http(self.request, code, reply)


def main() -> None:
    parser = argparse.ArgumentParser(description="DNSSEC 2PC rollover TCP daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9028)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    ns = parser.parse_args()

    machine = DnsRolloverMachine(ns.db_path, ns.log_dir)
    srv = DnsRolloverTCPServer((ns.host, ns.port), machine)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
