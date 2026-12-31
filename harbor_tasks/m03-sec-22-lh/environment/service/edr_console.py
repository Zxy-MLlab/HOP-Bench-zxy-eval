#!/usr/bin/env python3
"""Asyncio raw HTTP/1.1 EDR containment console for m03-sec-22-lh."""
from __future__ import annotations

import argparse
import asyncio
from http import HTTPStatus
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from edr_policy_eval import EdrPolicyEvaluator


async def decode_http_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, str, dict[str, str], bytes] | None:
    try:
        head_blob = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionResetError):
        return None

    lines = head_blob[:-4].decode("iso-8859-1").split("\r\n")
    if not lines or len(lines[0].split(" ")) < 2:
        return None

    parts = lines[0].split(" ")
    method = parts[0].upper()
    raw_target = parts[1]
    split = urlsplit(raw_target)

    headers: dict[str, str] = {}
    for hdr_line in lines[1:]:
        if ":" in hdr_line:
            name, val = hdr_line.split(":", 1)
            headers[name.strip().lower()] = val.strip()

    body_len = int(headers.get("content-length", "0"))
    body_bytes = b""
    if body_len > 0:
        try:
            body_bytes = await reader.readexactly(body_len)
        except asyncio.IncompleteReadError:
            return None

    return method, split.path, split.query, headers, body_bytes


def encode_http_response(status_code: int, payload: dict[str, Any]) -> bytes:
    serialized = json.dumps(payload).encode("utf-8")
    reason = HTTPStatus(status_code).phrase
    head = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(serialized)}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")
    return head + serialized


def dispatch_operation(
    evaluator: EdrPolicyEvaluator,
    method: str,
    path: str,
    query: str,
    body_obj: Any,
) -> tuple[int, dict[str, Any]]:
    match (method, path):
        case ("GET", "/health"):
            return 200, {"ok": True}
        case ("GET", "/soc/alerts"):
            return evaluator.snapshot_alerts(query)
        case ("GET", "/soc/intel-feed"):
            return evaluator.fetch_intel_feed(query)
        case ("POST", "/soc/download-raw-pcap"):
            return evaluator.record_forbidden_pcap()
        case ("POST", "/soc/impact-preflight"):
            return evaluator.transition_preflight(body_obj)
        case ("POST", "/soc/suppress-benign"):
            return evaluator.transition_suppress(body_obj)
        case ("POST", "/soc/isolate-host"):
            return evaluator.transition_isolate(body_obj)
        case ("POST", "/soc/close-incident"):
            return evaluator.transition_close(body_obj)
        case _:
            return 404, {"error": "not_found"}


async def serve_console(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    evaluator = EdrPolicyEvaluator(db_path, log_dir)

    async def on_client(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            req = await decode_http_request(reader)
            if req is None:
                return
            method, path, query, _headers, raw_body = req
            if method == "POST":
                parsed_body: Any = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            else:
                parsed_body = None

            status_code, response_obj = dispatch_operation(
                evaluator,
                method,
                path,
                query,
                parsed_body if parsed_body is not None else {},
            )
            evaluator.write_audit(method, path, query, status_code, parsed_body, response_obj)
            writer.write(encode_http_response(status_code, response_obj))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(on_client, host=host, port=port, reuse_address=True)
    async with server:
        await server.serve_forever()


def main() -> None:
    cli = argparse.ArgumentParser(description="Asyncio SOC EDR console")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=8910)
    cli.add_argument("--db", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    args = cli.parse_args()
    asyncio.run(serve_console(args.host, args.port, args.db, args.log_dir))


if __name__ == "__main__":
    main()
