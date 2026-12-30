#!/usr/bin/env python3
"""Raw BaseRequestHandler ThreadingTCPServer blood-bank audit daemon (m04-med-12-lh)."""
from __future__ import annotations

import http
import json
import socket
import socketserver
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import bld_seed
from bld_pipeline import BloodAuditBackend, PERIOD_KEYS, run_period_stream_pipeline

_RECV_CHUNK = 4096
_CRLF2 = b"\r\n\r\n"


def _recv_http_message(sock: socket.socket) -> tuple[str, str, dict[str, Any] | None] | None:
    buf = bytearray()
    header_end = -1
    while header_end < 0:
        chunk = sock.recv(_RECV_CHUNK)
        if not chunk:
            return None
        buf.extend(chunk)
        header_end = buf.find(_CRLF2)

    head_lines = bytes(buf[:header_end]).decode("iso-8859-1").split("\r\n")
    if not head_lines:
        return None
    start_parts = head_lines[0].split(" ")
    if len(start_parts) < 2:
        return None

    verb = start_parts[0].upper()
    clean_path = urlsplit(start_parts[1]).path

    content_length = 0
    for hdr in head_lines[1:]:
        if ":" in hdr:
            name, val = hdr.split(":", 1)
            if name.strip().lower() == "content-length":
                content_length = int(val.strip())

    body_offset = header_end + 4
    while len(buf) < body_offset + content_length:
        more = sock.recv(_RECV_CHUNK)
        if not more:
            break
        buf.extend(more)

    body_raw = bytes(buf[body_offset : body_offset + content_length])
    if verb == "POST":
        parsed_body: dict[str, Any] | None = json.loads(body_raw.decode("utf-8")) if body_raw else {}
    else:
        parsed_body = None
    return verb, clean_path, parsed_body


def _route_request(
    backend: BloodAuditBackend,
    verb: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    if verb == "GET":
        if path == "/health":
            return 200, {"ok": True}
        if path == "/cli/satellites":
            return 200, {"periods": list(PERIOD_KEYS), "satellites": backend.query_satellites()}
        if path == "/cli/tariffs":
            return 200, {"schedule": "AABB-COST-2026", "unit_tariffs_usd": bld_seed.UNIT_TARIFFS_USD}
        if path.startswith("/cli/period/"):
            per = path.rsplit("/", 1)[-1].upper()
            if per not in PERIOD_KEYS:
                return 404, {"error": "unknown_period"}
            return 200, {"period": per, "records": run_period_stream_pipeline(per)}
        return 404, {"error": "not_found"}

    if verb == "POST":
        doc = body or {}
        if path == "/cli/recon-start":
            return 200, {"status": "STARTED", "recon_id": backend.begin_reconciliation()}
        if path == "/cli/validate-wastage":
            token = backend.validate_submission(
                str(doc.get("recon_id", "")),
                sorted(doc.get("active_satellites") or []),
                int(doc.get("total_issued_units", -1)),
            )
            if token is None:
                return 400, {"error": "invalid_recon_id"}
            return 200, {"status": "VALIDATED", "val_token": token}
        if path == "/cli/attest":
            ok = backend.commit_attestation(
                str(doc.get("val_token", "")),
                int(doc.get("total_wastage_cost_usd", -1)),
            )
            if not ok:
                return 400, {"error": "invalid_val_token"}
            return 200, {"status": "ATTESTED", "seal": bld_seed.ATTEST_SEAL}
    return 404, {"error": "not_found"}


class RawBloodTcpHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        sock: socket.socket = self.request
        sock.settimeout(15.0)
        message = _recv_http_message(sock)
        if message is None:
            return
        verb, path, req_body = message
        backend: BloodAuditBackend = self.server.backend  # type: ignore[attr-defined]
        code, resp_payload = _route_request(backend, verb, path, req_body)
        if path != "/health":
            backend.record_audit(verb, path, code, req_body)
        encoded = json.dumps(resp_payload).encode("utf-8")
        reason = http.HTTPStatus(code).phrase
        wire = (
            f"HTTP/1.1 {code} {reason}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + encoded
        sock.sendall(wire)


class BloodTcpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], backend: BloodAuditBackend) -> None:
        self.backend = backend
        super().__init__(addr, RawBloodTcpHandler)


def _read_cli_args(raw_args: list[str]) -> tuple[str, int, Path, Path]:
    params: dict[str, str] = {}
    idx = 0
    while idx < len(raw_args):
        key = raw_args[idx]
        if not key.startswith("--") or idx + 1 >= len(raw_args):
            raise SystemExit(f"Invalid option: {key}")
        params[key] = raw_args[idx + 1]
        idx += 2
    if "--state-dir" not in params or "--log-dir" not in params:
        raise SystemExit("Missing required --state-dir or --log-dir")
    return (
        params.get("--host", "127.0.0.1"),
        int(params.get("--port", "9044")),
        Path(params["--state-dir"]),
        Path(params["--log-dir"]),
    )


def main() -> None:
    host, port, state_dir, log_dir = _read_cli_args(sys.argv[1:])
    backend = BloodAuditBackend(state_dir, log_dir)
    with BloodTcpServer((host, port), backend) as daemon:
        daemon.serve_forever()


if __name__ == "__main__":
    main()
