#!/usr/bin/env python3
"""Asyncio raw HTTP/1.1 firewall shadow-audit daemon with match/case router (m04-sec-20-fyzev)."""
from __future__ import annotations

import asyncio
import http
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import fw_seed
from fw_stream_repo import EPOCH_ORDER, FwStreamRepository, synthesize_epoch_bundle

_HEADER_END = b"\r\n\r\n"
_MAX_HEADER_BYTES = 65536


def _extract_cli_flags(argv: list[str]) -> tuple[str, int, Path, Path]:
    host = "127.0.0.1"
    port = 9058
    state_dir: Path | None = None
    log_dir: Path | None = None
    cursor = 0
    while cursor < len(argv):
        flag = argv[cursor]
        if flag == "--host" and cursor + 1 < len(argv):
            host = argv[cursor + 1]
            cursor += 2
        elif flag == "--port" and cursor + 1 < len(argv):
            port = int(argv[cursor + 1])
            cursor += 2
        elif flag == "--state-dir" and cursor + 1 < len(argv):
            state_dir = Path(argv[cursor + 1])
            cursor += 2
        elif flag == "--log-dir" and cursor + 1 < len(argv):
            log_dir = Path(argv[cursor + 1])
            cursor += 2
        else:
            raise SystemExit(f"Unexpected argument: {flag}")
    if state_dir is None or log_dir is None:
        raise SystemExit("Both --state-dir and --log-dir are required")
    return host, port, state_dir, log_dir


async def _read_http_frame(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, Any] | None] | None:
    try:
        head_blob = await reader.readuntil(_HEADER_END)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionResetError):
        return None

    lines = head_blob[:-4].decode("iso-8859-1").split("\r\n")
    if not lines or not lines[0]:
        return None

    parts = lines[0].split(" ")
    if len(parts) < 2:
        return None
    verb = parts[0].upper()
    clean_path = urlsplit(parts[1]).path

    headers: dict[str, str] = {}
    for raw_hdr in lines[1:]:
        if ":" in raw_hdr:
            key, val = raw_hdr.split(":", 1)
            headers[key.strip().lower()] = val.strip()

    body_len = int(headers.get("content-length", "0"))
    payload: dict[str, Any] | None = None
    if verb == "POST":
        if body_len > 0:
            raw_body = await reader.readexactly(body_len)
            payload = json.loads(raw_body.decode("utf-8"))
        else:
            payload = {}
    elif body_len > 0:
        await reader.readexactly(body_len)
    return verb, clean_path, payload


def _dispatch_route(
    repo: FwStreamRepository,
    verb: str,
    path: str,
    body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any]]:
    segments = [seg for seg in path.split("/") if seg]
    post_doc = body if body is not None else {}

    match (verb, segments):
        case ("GET", ["health"]):
            return 200, {"ok": True}
        case ("GET", ["api", "fw", "firewalls"]):
            return 200, {"firewalls": fw_seed.FIREWALLS}
        case ("GET", ["api", "fw", "scoring"]):
            return 200, {"any_any_penalty": fw_seed.ANY_ANY_PENALTY, "epochs": list(EPOCH_ORDER)}
        case ("GET", ["api", "fw", "epoch", raw_eid]):
            eid = raw_eid.upper()
            if eid not in EPOCH_ORDER:
                return 404, {"error": "unknown_epoch"}
            return 200, synthesize_epoch_bundle(eid)
        case ("POST", ["api", "fw", "verify", raw_eid]):
            eid = raw_eid.upper()
            if eid not in EPOCH_ORDER:
                return 404, {"error": "unknown_epoch"}
            repo.record_epoch_verification(eid, str(post_doc.get("amendment_id", "")))
            return 200, {"epoch": eid, "verified": True}
        case ("POST", ["api", "fw", "evaluate"]):
            total_risk = int(post_doc.get("total_shadow_risk", -1))
            repo.record_evaluation(total_risk)
            return 200, {"status": "EVALUATED", "total_shadow_risk": total_risk}
        case ("POST", ["api", "fw", "policy-gate"]):
            repo.record_policy_gate(
                post_doc.get("active_firewalls") or [],
                post_doc.get("decommissioned_firewalls") or [],
            )
            return 200, {"status": "GATE_PASSED"}
        case ("POST", ["api", "fw", "seal"]):
            repo.record_ledger_seal(int(post_doc.get("total_shadow_risk", -1)))
            return 200, {"status": "SEALED", "ledger_seal": fw_seed.LEDGER_SEAL}
        case _:
            return 404, {"error": "not_found"}


def _encode_http_response(status_code: int, payload: dict[str, Any]) -> bytes:
    body_bytes = json.dumps(payload).encode("utf-8")
    reason = http.HTTPStatus(status_code).phrase
    head = (
        f"HTTP/1.1 {status_code} {reason}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body_bytes)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    return head + body_bytes


async def _serve_async(host: str, port: int, repo: FwStreamRepository) -> None:
    async def on_connection(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            frame = await _read_http_frame(reader)
            if frame is None:
                return
            verb, path, req_body = frame
            code, resp_obj = _dispatch_route(repo, verb, path, req_body)
            if path != "/health":
                repo.append_audit(verb, path, code, req_body)
            writer.write(_encode_http_response(code, resp_obj))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server_kwargs: dict[str, Any] = {"limit": _MAX_HEADER_BYTES}
    if os.name != "nt":
        server_kwargs["reuse_address"] = True
    server = await asyncio.start_server(on_connection, host=host, port=port, **server_kwargs)
    async with server:
        await server.serve_forever()


def main() -> None:
    host, port, state_dir, log_dir = _extract_cli_flags(sys.argv[1:])
    repo = FwStreamRepository(state_dir, log_dir)
    asyncio.run(_serve_async(host, port, repo))


if __name__ == "__main__":
    main()
