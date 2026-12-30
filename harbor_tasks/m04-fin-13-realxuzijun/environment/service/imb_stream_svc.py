#!/usr/bin/env python3
"""Raw BaseRequestHandler ThreadingTCPServer margin-buffer HTTP service (m04-fin-13-realxuzijun)."""
from __future__ import annotations

import argparse
import http
import json
import socket
import socketserver
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import imb_seed
from imb_pipeline import MarginLedgerGateway, run_window_pipeline


def recv_raw_http(sock: socket.socket) -> tuple[str, str, dict[str, Any] | None] | None:
    """Read an HTTP/1.1 request directly from a raw TCP socket."""
    buf = bytearray()
    header_end = -1
    while header_end < 0:
        chunk = sock.recv(4096)
        if not chunk:
            return None
        buf.extend(chunk)
        header_end = buf.find(b"\r\n\r\n")
        if len(buf) > 65536:
            return None

    head_blob = bytes(buf[:header_end]).decode("iso-8859-1")
    body_buf = bytearray(buf[header_end + 4 :])
    lines = head_blob.split("\r\n")
    req_tokens = lines[0].split(" ", 2)
    if len(req_tokens) < 2:
        return None
    verb = req_tokens[0].upper()
    path = urlsplit(req_tokens[1]).path

    content_len = 0
    for hdr_line in lines[1:]:
        if ":" in hdr_line:
            k, v = hdr_line.split(":", 1)
            if k.strip().lower() == "content-length":
                content_len = int(v.strip() or "0")

    while len(body_buf) < content_len:
        more = sock.recv(min(8192, content_len - len(body_buf)))
        if not more:
            break
        body_buf.extend(more)

    parsed_body: dict[str, Any] | None = None
    if verb == "POST":
        raw_payload = bytes(body_buf[:content_len])
        parsed_body = json.loads(raw_payload.decode("utf-8")) if raw_payload else {}
    return verb, path, parsed_body


def send_raw_http(sock: socket.socket, status: int, body: dict[str, Any]) -> None:
    raw = json.dumps(body).encode("utf-8")
    reason = http.HTTPStatus(status).phrase
    packet = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii") + raw
    sock.sendall(packet)


def evaluate_margin_request(
    gateway: MarginLedgerGateway,
    verb: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    data = body or {}
    if verb == "GET":
        if path == "/health":
            return 200, {"ok": True}
        if path == "/api/imb/accounts":
            return 200, {"windows": list(imb_seed.WINDOWS), "accounts": gateway.read_accounts()}
        if path == "/api/imb/haircuts":
            return 200, {"haircut_pct": dict(imb_seed.HAIRCUTS)}
        if path.startswith("/api/imb/windows/"):
            win = path.rsplit("/", 1)[-1].upper()
            if win not in imb_seed.WINDOWS:
                return 404, {"error": "unknown_window"}
            return 200, {"window": win, "records": run_window_pipeline(win)}
        return 404, {"error": "not_found"}

    if verb == "POST":
        if path == "/api/imb/check":
            active = list(data.get("active_accounts") or [])
            shortfall = list(data.get("shortfall_accounts") or [])
            cid = gateway.stage_check(active, shortfall)
            return 200, {"status": "CHECKED", "check_id": cid}
        if path == "/api/imb/seal":
            cid = str(data.get("check_id", ""))
            net_buf = int(data.get("net_system_buffer_k", -999999))
            if not gateway.commit_seal(cid, net_buf):
                return 400, {"error": "invalid_check_id"}
            return 200, {"status": "SEALED", "seal": imb_seed.SEAL}
        return 404, {"error": "not_found"}

    return 405, {"error": "method_not_allowed"}


class MarginSocketServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, bind_addr: tuple[str, int], gateway: MarginLedgerGateway) -> None:
        self.gateway = gateway
        super().__init__(bind_addr, MarginRawHandler)


class MarginRawHandler(socketserver.BaseRequestHandler):
    server: MarginSocketServer

    def handle(self) -> None:
        sock: socket.socket = self.request
        sock.settimeout(15.0)
        try:
            parsed = recv_raw_http(sock)
            if parsed is None:
                return
            verb, path, req_body = parsed
            code, payload = evaluate_margin_request(self.server.gateway, verb, path, req_body)
            if path != "/health":
                self.server.gateway.emit_audit(verb, path, code, req_body)
            send_raw_http(sock, code, payload)
        except Exception:
            try:
                send_raw_http(sock, 400, {"error": "bad_request"})
            except Exception:
                pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Clearinghouse margin-buffer raw TCP service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9036)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    opts = parser.parse_args()
    gw = MarginLedgerGateway(opts.state_dir, opts.log_dir)
    with MarginSocketServer((opts.host, opts.port), gw) as tcp_srv:
        try:
            tcp_srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
