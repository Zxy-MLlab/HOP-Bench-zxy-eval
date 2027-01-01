#!/usr/bin/env python3
"""Asyncio Unix Domain Socket IPC daemon for Audit Archive Allocation Recovery."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

_SERVICE_DIR = str(Path(__file__).resolve().parent)
if _SERVICE_DIR not in sys.path:
    sys.path.insert(0, _SERVICE_DIR)

from vault_store import IpcReply, VaultRepository, append_event_line, utc_iso

SOCKET_PATH = Path(os.environ.get("ARCHIVE_SOCKET", "/run/archive-vault/vault.sock"))
SCENARIO_PATH = Path(os.environ.get("ARCHIVE_SCENARIO", "/opt/archive_vault/scenario.json"))
DB_PATH = Path(os.environ.get("ARCHIVE_DB_PATH", "/var/lib/archive/vault.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
SHIFT_CALL_BUDGET = int(os.environ.get("ARCHIVE_CALL_BUDGET", "80"))


class ArchiveIpcDaemon:
    def __init__(self, repo: VaultRepository, audit_log: Path) -> None:
        self.repo = repo
        self.audit_log = audit_log
        self.call_count = 0

    def dispatch(self, payload: dict[str, Any]) -> IpcReply:
        op = str(payload.get("op", "")).strip()
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        headers = payload.get("headers") if isinstance(payload.get("headers"), dict) else {}

        if op == "health":
            return self.repo.op_health()

        self.call_count += 1
        if self.call_count > SHIFT_CALL_BUDGET:
            self.repo._record_fault(
                "shift_circuit_breaker_tripped",
                op,
                {"calls": self.call_count, "budget": SHIFT_CALL_BUDGET},
            )
            reply = IpcReply(429, {"error": "shift_circuit_breaker_tripped", "budget": SHIFT_CALL_BUDGET}, {})
            self._audit(op, params, headers, reply)
            return reply

        if_match = headers.get("If-Match") or headers.get("if-match")
        routes = {
            "handover": lambda: self.repo.op_handover(),
            "approvals": lambda: self.repo.op_approvals(
                str(params.get("batch", "")).strip(),
                str(params.get("consistency", "default")).strip(),
            ),
            "journal": lambda: self.repo.op_journal(str(params.get("batch", "")).strip()),
            "handoff": lambda: self.repo.op_handoff(
                str(params.get("batch", "")).strip(),
                int(params.get("cursor", 0)),
            ),
            "locks": lambda: self.repo.op_locks(
                str(params["batch"]).strip() if params.get("batch") else None
            ),
            "release_lock": lambda: self.repo.op_release_lock(str(params.get("lock_id", "")).strip()),
            "incident": lambda: self.repo.op_incident(str(params.get("batch", "")).strip()),
            "post": lambda: self.repo.op_post_allocations(
                str(params.get("batch", "")).strip(),
                params.get("allocations"),
                if_match,
            ),
            "amend": lambda: self.repo.op_amend_allocation(
                str(params.get("batch", "")).strip(),
                str(params.get("shard_id", "")).strip(),
                params.get("expected_mib"),
                params.get("target_mib"),
                if_match,
            ),
            "confirm": lambda: self.repo.op_confirm_batch(
                str(params.get("batch", "")).strip(),
                if_match,
            ),
            "balance": lambda: self.repo.op_balance(),
        }

        handler = routes.get(op)
        reply = handler() if handler else IpcReply(404, {"error": "unknown_operation", "op": op}, {})
        reply.headers["X-Shift-Calls-Remaining"] = str(max(0, SHIFT_CALL_BUDGET - self.call_count))
        self._audit(op, params, headers, reply)
        return reply

    def _audit(self, op: str, params: dict[str, Any], headers: dict[str, Any], reply: IpcReply) -> None:
        append_event_line(
            self.audit_log,
            {
                "timestamp": utc_iso(),
                "op": op,
                "params": params,
                "request_headers": headers,
                "status_code": reply.status,
                "response_headers": reply.headers,
                "response_body": reply.body,
            },
        )

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
            if not raw:
                return
            try:
                req = json.loads(raw.decode("utf-8"))
                if not isinstance(req, dict):
                    raise ValueError("request must be JSON object")
                reply = self.dispatch(req)
            except Exception as exc:
                reply = IpcReply(400, {"error": "malformed_ipc_request", "detail": str(exc)}, {})

            envelope = {
                "status": reply.status,
                "headers": reply.headers,
                "body": reply.body,
            }
            writer.write((json.dumps(envelope, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


async def serve_forever() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(SOCKET_PATH.parent, 0o755)
    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()

    repo = VaultRepository(SCENARIO_PATH, DB_PATH, LOG_DIR)
    daemon = ArchiveIpcDaemon(repo, LOG_DIR / "ipc_audit.jsonl")
    server = await asyncio.start_unix_server(daemon.handle_client, path=str(SOCKET_PATH))
    os.chmod(SOCKET_PATH, 0o666)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    async with server:
        await stop_event.wait()

    if SOCKET_PATH.exists():
        SOCKET_PATH.unlink()


def main() -> None:
    try:
        asyncio.run(serve_forever())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
