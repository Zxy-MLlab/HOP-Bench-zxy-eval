#!/usr/bin/env python3
"""Raw-socket HTTP daemon for Cloud DNSSEC ZSK/DS 2PC Rollover (m06-sec-15-dhtaaa123)."""
from __future__ import annotations

import argparse
import http
import json
import socket
import socketserver
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dns_machine import DnsRolloverEngine

CHUNK_BYTES = 4096


def parse_http_frame(conn: socket.socket) -> tuple[str, str, bytes] | None:
    conn.settimeout(15.0)
    raw = bytearray()
    split_pos = -1
    while split_pos == -1:
        part = conn.recv(CHUNK_BYTES)
        if not part:
            return None
        raw.extend(part)
        split_pos = raw.find(b"\r\n\r\n")
        if len(raw) > 1_048_576:
            return None

    head = bytes(raw[:split_pos]).decode("iso-8859-1")
    body = bytearray(raw[split_pos + 4 :])
    lines = head.split("\r\n")
    req_parts = lines[0].split(" ")
    if len(req_parts) < 2:
        return ("", "", b"")
    verb = req_parts[0].upper()
    route = urlsplit(req_parts[1]).path

    hdrs: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hdrs[k.strip().lower()] = v.strip()

    if hdrs.get("expect", "").lower() == "100-continue":
        conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")

    content_len = int(hdrs.get("content-length", "0") or "0")
    while len(body) < content_len:
        more = conn.recv(min(CHUNK_BYTES, content_len - len(body)))
        if not more:
            break
        body.extend(more)
    return verb, route, bytes(body[:content_len])


def write_http_frame(conn: socket.socket, status: int, data: dict[str, Any]) -> None:
    try:
        reason = http.HTTPStatus(status).phrase
    except ValueError:
        reason = "OK"
    encoded = json.dumps(data).encode("utf-8")
    wire = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(encoded)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + encoded
    conn.sendall(wire)


class RolloverSocketServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, bind_addr: tuple[str, int], engine: DnsRolloverEngine) -> None:
        self.engine = engine
        super().__init__(bind_addr, RolloverRequestHandler)


class RolloverRequestHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        frame = parse_http_frame(self.request)
        if frame is None:
            return
        verb, route, payload_bytes = frame
        if not verb:
            write_http_frame(self.request, 400, {"error": "malformed_request"})
            return

        engine: DnsRolloverEngine = self.server.engine  # type: ignore[attr-defined]
        if verb == "GET":
            code, reply = engine.dispatch_get(route)
        elif verb == "POST":
            try:
                parsed = json.loads(payload_bytes.decode("utf-8")) if payload_bytes.strip() else {}
            except Exception:
                write_http_frame(self.request, 400, {"error": "invalid_json"})
                return
            code, reply = engine.dispatch_post(route, parsed if isinstance(parsed, dict) else {})
        else:
            code, reply = 405, {"error": "method_not_allowed"}
        write_http_frame(self.request, code, reply)


def main() -> None:
    ap = argparse.ArgumentParser(description="DNSSEC 2PC rollover HTTP/SQLite daemon")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9028)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()

    engine = DnsRolloverEngine(args.db_path, args.log_dir)
    srv = RolloverSocketServer((args.host, args.port), engine)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
