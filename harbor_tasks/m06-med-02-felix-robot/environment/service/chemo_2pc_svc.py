#!/usr/bin/env python3
"""Asyncio stream HTTP/1.1 daemon with match/case routing for m06-med-02-felix-robot."""
from __future__ import annotations

import argparse
import asyncio
from http import HTTPStatus
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from chemo_repo import ChemoDispenseRepository


async def read_http_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, str], bytes] | None:
    request_line = await reader.readline()
    if not request_line:
        return None
    parts = request_line.decode("latin-1").strip().split(" ")
    if len(parts) < 2:
        return None
    verb, raw_target = parts[0].upper(), parts[1]

    headers: dict[str, str] = {}
    while True:
        hline = await reader.readline()
        if not hline or hline in (b"\r\n", b"\n"):
            break
        decoded = hline.decode("latin-1").strip()
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    content_len = int(headers.get("content-length", "0") or "0")
    raw_body = await reader.readexactly(content_len) if content_len > 0 else b""
    clean_path = urlsplit(raw_target).path
    return verb, clean_path, headers, raw_body


def encode_http_response(status_code: int, payload: dict[str, Any]) -> bytes:
    try:
        reason = HTTPStatus(status_code).phrase
    except ValueError:
        reason = "OK"
    body_bytes = json.dumps(payload).encode("utf-8")
    head = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body_bytes)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("latin-1")
    return head + body_bytes


def route_request(
    repo: ChemoDispenseRepository,
    verb: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any], str]:
    segments = tuple(seg for seg in path.split("/") if seg)
    match (verb, segments):
        case ("GET", ("health",)):
            return (200, {"ok": True}, "")
        case ("GET", ("api", "chemo", "orders")):
            return (200, repo.catalog_payload(), "")
        case ("GET", ("api", "chemo", "hood")):
            return (200, repo.hood_payload(), "")
        case ("GET", ("api", "chemo", "worker-health")):
            return repo.worker_health_payload()
        case ("GET", ("api", "chemo", "incident", order_id)):
            return repo.incident_payload(order_id)
        case ("GET", ("api", "chemo", "dispensed")):
            return (200, repo.dispensed_payload(), "")
        case ("POST", ("api", "chemo", "lock")):
            oid = str((body or {}).get("order_id", ""))
            return repo.try_lock_vial(oid)
        case ("POST", ("api", "chemo", "rollback-draft")):
            oid = str((body or {}).get("order_id", ""))
            return repo.rollback_draft(oid)
        case ("POST", ("api", "chemo", "release-chamber")):
            oid = str((body or {}).get("order_id", ""))
            return repo.release_chamber(oid)
        case ("POST", ("api", "chemo", "dispense")):
            oid = str((body or {}).get("order_id", ""))
            etag = (body or {}).get("etag")
            if etag is None and (body or {}).get("version") is not None:
                etag = str((body or {}).get("version"))
            raw_dose = (body or {}).get("dose_mg")
            dose_mg = int(raw_dose) if raw_dose is not None else None
            return repo.try_dispense_bag(
                oid,
                str(etag) if etag is not None else None,
                dose_mg,
            )
        case ("POST", ("api", "chemo", "sign-shift")):
            return repo.sign_off_shift()
        case _:
            return (404, {"error": "not_found"}, "")


async def serve_connection(
    repo: ChemoDispenseRepository,
    gate: asyncio.Lock,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
) -> None:
    try:
        parsed = await read_http_request(reader)
        if parsed is None:
            return
        verb, path, _headers, raw_body = parsed
        req_json: dict[str, Any] | None = None
        if verb == "POST":
            req_json = json.loads(raw_body.decode("utf-8")) if raw_body else {}

        async with gate:
            code, payload, note = route_request(repo, verb, path, req_json)
            if path != "/health":
                repo.append_audit(verb, path, code, req_json, note)

        writer.write(encode_http_response(code, payload))
        await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        return
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def run_server(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    repo = ChemoDispenseRepository(db_path, log_dir)
    gate = asyncio.Lock()

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await serve_connection(repo, gate, reader, writer)

    server = await asyncio.start_server(on_client, host=host, port=port, reuse_address=True)
    async with server:
        await server.serve_forever()


def main() -> None:
    cli = argparse.ArgumentParser(description="Chemo Dose-Dispense 2PC asyncio HTTP daemon")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9021)
    cli.add_argument("--db-path", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    opts = cli.parse_args()
    asyncio.run(run_server(opts.host, opts.port, opts.db_path, opts.log_dir))


if __name__ == "__main__":
    main()
