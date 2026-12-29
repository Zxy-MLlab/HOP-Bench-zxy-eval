#!/usr/bin/env python3
"""Asyncio stream raw HTTP/1.1 HSM quota daemon with match/case router (m04-sec-16-kindness-7)."""
from __future__ import annotations

import argparse
import asyncio
import http
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hsm_stream_repo import HsmStreamRepository


def route_request(
    repo: HsmStreamRepository,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    segments = [seg for seg in path.split("/") if seg]
    data = body or {}

    match (method, segments):
        case ("GET", ["health"]):
            return 200, {"ok": True}
        case ("GET", ["api", "hsm", "partitions"]):
            return 200, repo.partitions_snapshot()
        case ("GET", ["api", "hsm", "cycle", raw_cid]):
            cid = raw_cid.upper()
            stream_doc = repo.generate_cycle_payload(cid)
            if stream_doc is None:
                return 404, {"error": "unknown_cycle"}
            return 200, stream_doc
        case ("POST", ["api", "hsm", "confirm", raw_cid]):
            cid = raw_cid.upper()
            directive_id = str(data.get("directive_id", ""))
            if not repo.record_confirmation(cid, directive_id):
                return 404, {"error": "unknown_cycle"}
            return 200, {"cycle": cid, "confirmed": True}
        case ("POST", ["api", "hsm", "audit-quotas"]):
            total = repo.record_quota_audit(int(data.get("total_quota_units", -1)))
            return 200, {"status": "AUDITED", "total_quota_units": total}
        case ("POST", ["api", "hsm", "compliance"]):
            active = list(data.get("active_partitions") or [])
            zeroized = list(data.get("zeroized_partitions") or [])
            repo.record_compliance(active, zeroized)
            return 200, {"status": "COMPLIANT"}
        case ("POST", ["api", "hsm", "archive-seal"]):
            seal = repo.record_archive_seal(int(data.get("total_quota_units", -1)))
            return 200, {"status": "SEALED", "archive_seal": seal}
        case _:
            return 404, {"error": "not_found"}


async def read_http_frame(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, Any] | None] | None:
    try:
        head_bytes = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionResetError):
        return None

    head_lines = head_bytes[:-4].decode("iso-8859-1").split("\r\n")
    if not head_lines or not head_lines[0].strip():
        return None
    parts = head_lines[0].split(" ", 2)
    if len(parts) < 2:
        return None
    method = parts[0].upper()
    path = urlsplit(parts[1]).path

    headers: dict[str, str] = {}
    for line in head_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    content_len = int(headers.get("content-length", "0") or "0")
    body: dict[str, Any] | None = None
    if method == "POST":
        if content_len > 0:
            raw_body = await reader.readexactly(content_len)
            body = json.loads(raw_body.decode("utf-8"))
        else:
            body = {}
    elif content_len > 0:
        await reader.readexactly(content_len)
    return method, path, body


def serialize_http_response(status: int, payload: dict[str, Any]) -> bytes:
    raw_json = json.dumps(payload).encode("utf-8")
    reason = http.HTTPStatus(status).phrase
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(raw_json)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    return head + raw_json


async def handle_client(
    repo: HsmStreamRepository,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    try:
        frame = await read_http_frame(reader)
        if frame is None:
            return
        method, path, body = frame
        status, reply_obj = route_request(repo, method, path, body)
        if path != "/health":
            repo.log_exchange(method, path, status, body)
        writer.write(serialize_http_response(status, reply_obj))
        await writer.drain()
    except Exception:
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def serve_async(host: str, port: int, state_dir: Path, log_dir: Path) -> None:
    repo = HsmStreamRepository(state_dir, log_dir)
    server = await asyncio.start_server(
        lambda r, w: handle_client(repo, r, w),
        host=host,
        port=port,
    )
    async with server:
        await server.serve_forever()


def main() -> None:
    cli = argparse.ArgumentParser(description="Asyncio HSM quota streaming daemon")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9056)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    opts = cli.parse_args()
    try:
        asyncio.run(serve_async(opts.host, opts.port, opts.state_dir, opts.log_dir))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
