#!/usr/bin/env python3
"""Raw BaseRequestHandler ThreadingTCPServer for ICU ABX surveillance (m04-med-04-kindness-7)."""
from __future__ import annotations

import argparse
from email.parser import BytesHeaderParser
from http import HTTPStatus
import json
from pathlib import Path
import socket
import socketserver
from typing import Any
from urllib.parse import urlsplit

import abx_pipeline as pipe
import abx_seed as seed


def _read_exact_socket_request(
    conn: socket.socket,
) -> tuple[str, str, dict[str, Any] | None] | None:
    acc = bytearray()
    scratch = bytearray(8192)
    view = memoryview(scratch)
    sep_pos = -1

    while sep_pos < 0:
        got = conn.recv_into(view)
        if got <= 0:
            return None
        acc.extend(view[:got])
        sep_pos = acc.find(b"\r\n\r\n")
        if len(acc) > 131072:
            return None

    head_raw = bytes(acc[:sep_pos])
    nl_pos = head_raw.find(b"\r\n")
    start_line = (head_raw[:nl_pos] if nl_pos >= 0 else head_raw).decode("latin-1")
    hdr_bytes = head_raw[nl_pos + 2 :] if nl_pos >= 0 else b""

    segments = start_line.split()
    if len(segments) < 2:
        return None
    verb = segments[0].upper()
    path = urlsplit(segments[1]).path

    msg = BytesHeaderParser().parsebytes(hdr_bytes)
    cl_val = msg.get("Content-Length", "0")
    need = int(cl_val) if str(cl_val).strip().isdigit() else 0

    body_start = sep_pos + 4
    total_target = body_start + need
    while len(acc) < total_target:
        got = conn.recv_into(view)
        if got <= 0:
            break
        acc.extend(view[:got])

    raw_body = bytes(acc[body_start:total_target])
    if verb == "POST":
        return verb, path, (json.loads(raw_body.decode("utf-8")) if raw_body else {})
    return verb, path, None


def _dispatch_abx_route(
    vault: pipe.AbxVaultState,
    verb: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    parts = tuple(p for p in path.split("/") if p)
    match (verb, parts):
        case ("GET", ("health",)):
            return (200, {"ok": True})
        case ("GET", ("api", "abx", "wards")):
            return (
                200,
                {
                    "blocks": list(pipe.SURVEILLANCE_BLOCKS),
                    "wards": pipe.fetch_ward_inventory(vault),
                },
            )
        case ("GET", ("api", "abx", "ddd-factors")):
            return (200, {"weight_by_class": seed.DDD_FACTORS})
        case ("GET", ("api", "abx", "stewardship-rules")):
            return (200, seed.STEWARDSHIP_RULES)
        case ("GET", ("api", "abx", "stream", raw_block)):
            bid = raw_block.upper()
            if bid not in pipe.SURVEILLANCE_BLOCKS:
                return (404, {"error": "unknown_block"})
            records = pipe.ThreeStageBlockPipeline(bid).collect()
            return (200, {"block": bid, "records": records})
        case ("POST", ("api", "abx", "submit")):
            doc = body or {}
            active = sorted(doc.get("active_wards") or [])
            score = int(doc.get("total_burden_score", -1))
            seal = pipe.save_surveillance_filing(vault, active, score)
            return (200, {"status": "RECORDED", "seal": seal})
        case _:
            return (404, {"error": "not_found"})


def make_raw_request_handler(vault: pipe.AbxVaultState) -> type[socketserver.BaseRequestHandler]:
    class BoundAbxRawHandler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            sock: socket.socket = self.request
            sock.settimeout(15.0)
            req = _read_exact_socket_request(sock)
            if req is None:
                return
            verb, path, body = req
            code, obj = _dispatch_abx_route(vault, verb, path, body)
            if path != "/health":
                pipe.record_http_audit(vault, verb, path, code, body)

            payload_bytes = json.dumps(obj).encode("utf-8")
            status_phrase = HTTPStatus(code).phrase
            header_text = "\r\n".join(
                [
                    f"HTTP/1.1 {code} {status_phrase}",
                    "Content-Type: application/json",
                    f"Content-Length: {len(payload_bytes)}",
                    "Connection: close",
                    "",
                    "",
                ]
            )
            sock.sendall(header_text.encode("latin-1") + payload_bytes)

    return BoundAbxRawHandler


def serve_abx_tcp(host: str, port: int, state_dir: Path, log_dir: Path) -> None:
    vault = pipe.open_surveillance_vault(state_dir, log_dir)
    handler_cls = make_raw_request_handler(vault)
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer((host, port), handler_cls)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


def main() -> None:
    cli = argparse.ArgumentParser(prog="abx_stream_svc")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9039)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    opts = cli.parse_args()
    serve_abx_tcp(opts.host, opts.port, opts.state_dir, opts.log_dir)


if __name__ == "__main__":
    main()
