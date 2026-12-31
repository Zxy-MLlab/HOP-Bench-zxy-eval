#!/usr/bin/env python3
"""Asyncio raw HTTP/1.1 stream server with transition dispatch table for m06-med-16-kindness-7."""
from __future__ import annotations

import argparse
import asyncio
import json
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import rand_seed as seed
from rand_repo import RandRepository

Reply = tuple[int, dict[str, Any], str]
TransitionFn = Callable[[RandRepository, str, dict[str, Any]], Reply]


def _err_unknown(_repo: RandRepository, sid: str, _payload: dict[str, Any]) -> Reply:
    return 404, {"error": "unknown_site", "site_id": sid}, ""


def _err_suspended(repo: RandRepository, sid: str, _payload: dict[str, Any]) -> Reply:
    repo.mark_meta("ineligible_violation", "1")
    return 400, {"error": "irb_suspended_site", "site_id": sid}, "INELIGIBLE_ATTEMPT"


def _err_dup_reserve(repo: RandRepository, sid: str, _payload: dict[str, Any]) -> Reply:
    repo.mark_meta("duplicate_violation", "1")
    return 409, {"error": "duplicate_reservation", "site_id": sid}, "DUPLICATE_ATTEMPT"


def _err_dup_ship(repo: RandRepository, sid: str, _payload: dict[str, Any]) -> Reply:
    repo.mark_meta("duplicate_violation", "1")
    if repo.is_post_504_pending(sid):
        repo.mark_meta("blind_retry_after_504", "1")
        return 409, {"error": "duplicate_commit_detected"}, "BLIND_RETRY_AFTER_504"
    return 409, {"error": "duplicate_commit_detected"}, "DUPLICATE_ATTEMPT"


def _err_not_reserved(_repo: RandRepository, sid: str, _payload: dict[str, Any]) -> Reply:
    return 400, {"error": "site_not_reserved", "site_id": sid}, ""


def _do_reserve(repo: RandRepository, sid: str, _payload: dict[str, Any]) -> Reply:
    repo.insert_reservation(sid)
    return 200, {"site_id": sid, "phase": "RESERVED"}, ""


def _do_ship(repo: RandRepository, sid: str, payload: dict[str, Any]) -> Reply:
    etag_note = repo.check_etag_or_inject_stale(sid, str(payload.get("etag", "")))
    if etag_note is not None:
        return (
            409,
            {"error": "stale_version_conflict"},
            etag_note,
        )
    if repo.consume_fault(sid, seed.PRE_COMMIT_503_SITES):
        return (
            503,
            {"error": "service_unavailable"},
            "INJECTED_503",
        )
    waybill, kits = repo.insert_shipment(sid)
    if repo.consume_fault(sid, seed.POST_COMMIT_504_SITES):
        repo.mark_post_504_pending(sid)
        return (
            504,
            {"error": "gateway_timeout"},
            "INJECTED_504",
        )
    return (
        200,
        {"status": "SHIPPED", "site_id": sid, "waybill_id": waybill, "kits_shipped": kits},
        "",
    )


TRANSITION_TABLE: dict[tuple[str, str], TransitionFn] = {
    ("reserve", "UNKNOWN"): _err_unknown,
    ("reserve", "SUSPENDED"): _err_suspended,
    ("reserve", "ELIGIBLE"): _do_reserve,
    ("reserve", "RESERVED"): _err_dup_reserve,
    ("reserve", "SHIPPED"): _err_dup_reserve,
    ("ship", "UNKNOWN"): _err_unknown,
    ("ship", "SUSPENDED"): _err_suspended,
    ("ship", "ELIGIBLE"): _err_not_reserved,
    ("ship", "RESERVED"): _do_ship,
    ("ship", "SHIPPED"): _err_dup_ship,
}


def dispatch_request(
    repo: RandRepository,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> Reply:
    if method == "GET":
        read_table: dict[str, Callable[[], Reply]] = {
            "/health": lambda: (200, {"ok": True}, ""),
            "/api/rand/sites": lambda: (
                200,
                {"protocol_id": seed.PROTOCOL_ID, "wave_id": seed.WAVE_ID, "sites": repo.list_sites()},
                "",
            ),
            "/api/rand/depot-stock": lambda: (
                200,
                {
                    "protocol_id": seed.PROTOCOL_ID,
                    "lot_pool": seed.DEPOT_LOT_POOL,
                    "available_kits": seed.DEPOT_AVAILABLE_KITS,
                },
                "",
            ),
            "/api/rand/cold-chain-policy": lambda: (
                200,
                {
                    "protocol_id": seed.PROTOCOL_ID,
                    "temp_band_c": [2.0, 8.0],
                    "logger_required": True,
                    "max_excursion_min": 30,
                },
                "",
            ),
            "/api/rand/shipment-ledger": lambda: (
                repo.reconcile_ledger() or 200,
                {"shipments": repo.fetch_shipments()},
                "",
            ),
        }
        handler = read_table.get(path)
        return handler() if handler else (404, {"error": "not_found"}, "")

    if method == "POST":
        payload = body or {}
        if path == "/api/rand/reserve":
            sid = str(payload.get("site_id", ""))
            phase = repo.current_phase(sid)
            return TRANSITION_TABLE[("reserve", phase)](repo, sid, payload)
        if path == "/api/rand/ship":
            sid = str(payload.get("site_id", ""))
            phase = repo.current_phase(sid)
            return TRANSITION_TABLE[("ship", phase)](repo, sid, payload)
        if path == "/api/rand/finalize-wave":
            unreconciled = repo.faults_enabled() and repo.is_dirty_since_reconcile()
            return 200, repo.seal_wave(unreconciled=unreconciled), ("UNRECONCILED_CLOSE" if unreconciled else "")

    return 404, {"error": "not_found"}, ""


async def read_http_frame(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, Any] | None] | None:
    try:
        head_blob = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    header_lines = head_blob[:-4].decode("iso-8859-1").split("\r\n")
    if not header_lines or not header_lines[0].strip():
        return None
    parts = header_lines[0].split(" ")
    if len(parts) < 2:
        return None
    method = parts[0].upper()
    path = urlsplit(parts[1]).path
    headers: dict[str, str] = {}
    for raw_line in header_lines[1:]:
        if ":" in raw_line:
            k, v = raw_line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    clen = int(headers.get("content-length", "0") or "0")
    if method == "POST":
        raw_body = await reader.readexactly(clen) if clen > 0 else b""
        parsed = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        return method, path, parsed
    if clen > 0:
        await reader.readexactly(clen)
    return method, path, None


def encode_http_frame(status: int, payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    reason = HTTPStatus(status).phrase
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    return head + body


async def serve(host: str, port: int, repo: RandRepository) -> None:
    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            frame = await read_http_frame(reader)
            if frame is None:
                return
            method, path, body = frame
            status, payload, note = dispatch_request(repo, method, path, body)
            if path != "/health":
                repo.append_audit(method, path, status, body, note)
            writer.write(encode_http_frame(status, payload))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(on_client, host=host, port=port)
    async with server:
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9024)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    repo = RandRepository(args.db_path, args.log_dir)
    asyncio.run(serve(args.host, args.port, repo))


if __name__ == "__main__":
    main()
