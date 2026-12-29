#!/usr/bin/env python3
"""Raw HTTP/1.1 StreamRequestHandler daemon over ThreadingTCPServer (m04-sec-13-lh)."""
from __future__ import annotations

import dataclasses
import email.parser
import http
import json
import socketserver
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from img_commands import WaiverArchive, resolve_command


@dataclasses.dataclass(frozen=True)
class FramedHttpRequest:
    method: str
    path: str
    headers: dict[str, str]
    body: dict[str, Any] | None


def _parse_header_block(raw_lines: list[bytes]) -> dict[str, str]:
    msg = email.parser.BytesParser().parsebytes(b"".join(raw_lines))
    return {k.lower(): v.strip() for k, v in msg.items()}


def frame_incoming_http(stream: Any) -> FramedHttpRequest | None:
    """Read request line, RFC-style header lines, and optional JSON payload."""
    req_bytes = stream.readline(16384)
    if not req_bytes or req_bytes in (b"\r\n", b"\n"):
        return None
    parts = req_bytes.decode("latin-1").strip().split()
    if len(parts) < 2:
        return None
    verb, raw_target = parts[0].upper(), parts[1]
    clean_path = urlparse(raw_target).path

    hdr_chunks: list[bytes] = []
    for _ in range(128):
        line = stream.readline(16384)
        if not line or line in (b"\r\n", b"\n"):
            break
        hdr_chunks.append(line)
    hdr_map = _parse_header_block(hdr_chunks)

    length = int(hdr_map.get("content-length", "0") or "0")
    payload: dict[str, Any] | None = None
    if verb == "POST":
        raw = stream.read(length) if length > 0 else b""
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    elif length > 0:
        stream.read(length)
    return FramedHttpRequest(verb, clean_path, hdr_map, payload)


def write_framed_http(stream: Any, code: int, document: dict[str, Any]) -> None:
    """Serialize a JSON payload as a complete HTTP/1.1 response frame."""
    body_bytes = json.dumps(document).encode("utf-8")
    status_phrase = http.HTTPStatus(code).phrase
    lines = [
        f"HTTP/1.1 {code} {status_phrase}",
        "Content-Type: application/json",
        f"Content-Length: {len(body_bytes)}",
        "Connection: close",
        "",
        "",
    ]
    stream.write("\r\n".join(lines).encode("ascii") + body_bytes)
    stream.flush()


def build_stream_handler(archive: WaiverArchive) -> type[socketserver.StreamRequestHandler]:
    class _ImgTcpStreamHandler(socketserver.StreamRequestHandler):
        rbufsize = -1
        wbufsize = 0

        def handle(self) -> None:
            try:
                req = frame_incoming_http(self.rfile)
                if req is None:
                    return
                cmd = resolve_command(req.method, req.path, req.body)
                status, response = cmd.execute(archive)
                if req.path != "/health":
                    archive.write_audit(req.method, req.path, status, req.body)
                write_framed_http(self.wfile, status, response)
            except Exception:
                try:
                    write_framed_http(self.wfile, 400, {"error": "bad_request"})
                except Exception:
                    pass

    return _ImgTcpStreamHandler


def parse_daemon_flags(argv: list[str]) -> tuple[str, int, Path, Path]:
    host = "127.0.0.1"
    port = 9054
    state_dir: Path | None = None
    log_dir: Path | None = None
    idx = 0
    while idx < len(argv):
        flag = argv[idx]
        if flag == "--host" and idx + 1 < len(argv):
            host = argv[idx + 1]
            idx += 2
        elif flag == "--port" and idx + 1 < len(argv):
            port = int(argv[idx + 1])
            idx += 2
        elif flag == "--state-dir" and idx + 1 < len(argv):
            state_dir = Path(argv[idx + 1])
            idx += 2
        elif flag == "--log-dir" and idx + 1 < len(argv):
            log_dir = Path(argv[idx + 1])
            idx += 2
        else:
            raise SystemExit(f"Unexpected option: {flag}")
    if state_dir is None or log_dir is None:
        raise SystemExit("Both --state-dir and --log-dir are required")
    return host, port, state_dir, log_dir


def run_forever() -> None:
    host, port, state_dir, log_dir = parse_daemon_flags(sys.argv[1:])
    archive = WaiverArchive(state_dir, log_dir)
    handler_cls = build_stream_handler(archive)

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer((host, port), handler_cls)
    srv.daemon_threads = True
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    run_forever()
