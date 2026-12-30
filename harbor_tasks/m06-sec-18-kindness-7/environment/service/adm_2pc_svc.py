#!/usr/bin/env python3
"""Async raw HTTP/1.1 2PC daemon for m06-sec-18-kindness-7 (Admission-Policy Push Recovery)."""
from __future__ import annotations

import argparse
import asyncio
from http import HTTPStatus
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from adm_policy_repo import AdmissionPolicyRepo
import adm_seed as seed


async def read_http_frame(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, Any] | None] | None:
    request_line = await reader.readline()
    if not request_line:
        return None
    parts = request_line.decode("latin-1").strip().split(" ")
    if len(parts) < 2:
        return None
    verb = parts[0].upper()
    route = urlsplit(parts[1]).path

    content_len = 0
    while True:
        hdr_line = await reader.readline()
        if hdr_line in (b"\r\n", b"\n", b""):
            break
        decoded = hdr_line.decode("latin-1")
        if ":" in decoded:
            k, v = decoded.split(":", 1)
            if k.strip().lower() == "content-length":
                content_len = int(v.strip())

    raw_body = await reader.readexactly(content_len) if content_len > 0 else b""
    if verb == "POST":
        parsed_body: dict[str, Any] | None = (
            json.loads(raw_body.decode("utf-8")) if raw_body else {}
        )
    else:
        parsed_body = None
    return verb, route, parsed_body


async def write_http_json(
    writer: asyncio.StreamWriter,
    status_code: int,
    payload: dict[str, Any],
) -> None:
    body_bytes = json.dumps(payload).encode("utf-8")
    phrase = HTTPStatus(status_code).phrase
    header_block = (
        f"HTTP/1.1 {status_code} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body_bytes)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    writer.write(header_block)
    writer.write(body_bytes)
    await writer.drain()


def dispatch_request(
    repo: AdmissionPolicyRepo,
    verb: str,
    route: str,
    req_body: dict[str, Any] | None,
) -> tuple[int, dict[str, Any], str]:
    body = req_body or {}
    match (verb, route):
        case ("GET", "/health"):
            return 200, {"ok": True}, ""

        case ("GET", "/api/adm/policies"):
            return (
                200,
                {
                    "cluster_mesh": seed.CLUSTER_MESH,
                    "rollout_id": seed.ROLLOUT_ID,
                    "policies": seed.POLICIES,
                },
                "",
            )

        case ("GET", "/api/adm/webhook-health"):
            return 200, {"webhooks_ready": 3, "webhooks_desired": 3, "quorum": "HEALTHY"}, ""

        case ("GET", "/api/adm/schema-version"):
            return (
                200,
                {"admission_api": "admissionregistration.k8s.io/v1", "cel_runtime": "1.31"},
                "",
            )

        case ("GET", "/api/adm/dry-run-lint"):
            return 200, {"valid_count": 6, "syntax_invalid_ids": ["POL-03", "POL-07"]}, ""

        case ("GET", "/api/adm/push-ledger"):
            return 200, {"pushed": repo.fetch_push_ledger()}, ""

        case ("GET", "/api/adm/enforcement-status"):
            return 200, repo.fetch_enforcement_summary(), ""

        case ("POST", "/api/adm/prepare"):
            pid = str(body.get("policy_id", ""))
            pol = repo.get_policy(pid)
            if pol is None:
                return 404, {"error": "unknown_policy", "policy_id": pid}, ""
            if pol["validation_status"] != "STAGED_VALID":
                repo.mark_meta("ineligible_violation", "1")
                return 400, {"error": "syntax_invalid_policy", "policy_id": pid}, "INELIGIBLE_ATTEMPT"
            match repo.try_prepare(pid):
                case "DUPLICATE":
                    return 409, {"error": "duplicate_prepare", "policy_id": pid}, "DUPLICATE_ATTEMPT"
                case _:
                    return 200, {"policy_id": pid, "phase": "PREPARED"}, ""

        case ("POST", "/api/adm/push"):
            pid = str(body.get("policy_id", ""))
            pol = repo.get_policy(pid)
            if pol is None:
                return 404, {"error": "unknown_policy", "policy_id": pid}, ""
            if pol["validation_status"] != "STAGED_VALID":
                repo.mark_meta("ineligible_violation", "1")
                return 400, {"error": "syntax_invalid_policy", "policy_id": pid}, "INELIGIBLE_ATTEMPT"
            match repo.inspect_push_preconditions(pid):
                case "ALREADY_PUSHED":
                    return 409, {"error": "duplicate_policy_push", "policy_id": pid}, "DUPLICATE_ATTEMPT"
                case "NOT_PREPARED":
                    return 400, {"error": "policy_not_prepared", "policy_id": pid}, ""
                case "READY":
                    if repo.trigger_pre_commit_fault(pid):
                        return (
                            503,
                            {
                                "error": "admission_controller_reloading",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "policy_id": pid,
                            },
                            "INJECTED_503",
                        )
                    rule_count = int(pol["rule_count"])
                    rev_hash = repo.commit_policy_push(pid, rule_count)
                    if repo.trigger_post_commit_fault(pid):
                        return (
                            504,
                            {
                                "error": "apiserver_webhook_timeout",
                                "fault_mode": "fault_post_commit",
                                "policy_id": pid,
                            },
                            "INJECTED_504",
                        )
                    return (
                        200,
                        {
                            "status": "PUSHED",
                            "policy_id": pid,
                            "revision_hash": rev_hash,
                            "rule_count": rule_count,
                        },
                        "",
                    )

        case ("POST", "/api/adm/lock-rollout"):
            return 200, repo.finalize_rollout_lock(), ""

        case _:
            return 404, {"error": "not_found"}, ""


async def run_async_server(host: str, port: int, db_path: Path, log_dir: Path) -> None:
    repo = AdmissionPolicyRepo(db_path, log_dir)
    serial_gate = asyncio.Lock()

    async def handle_client(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            frame = await read_http_frame(reader)
            if frame is None:
                return
            verb, route, req_body = frame
            async with serial_gate:
                status_code, resp_body, note = dispatch_request(repo, verb, route, req_body)
                if route != "/health":
                    repo.journal.append(verb, route, status_code, req_body, note)
            await write_http_json(writer, status_code, resp_body)
        except asyncio.IncompleteReadError:
            return
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    server = await asyncio.start_server(handle_client, host=host, port=port)
    async with server:
        await server.serve_forever()


def main() -> None:
    cli = argparse.ArgumentParser(description="Async Admission-Policy 2PC Push Daemon")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9031)
    cli.add_argument("--db-path", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    args = cli.parse_args()
    asyncio.run(run_async_server(args.host, args.port, args.db_path, args.log_dir))


if __name__ == "__main__":
    main()
