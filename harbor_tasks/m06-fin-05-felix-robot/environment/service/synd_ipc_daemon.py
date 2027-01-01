#!/usr/bin/env python3
"""Asyncio Unix-socket IPC daemon for Syndicated Loan Escrow Closeout (SYND-ESC-2026Q4-05)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import signal
import sys

from escrow_ledger import SyndicateEscrowLedger

DEFAULT_SOCK = Path("/run/synd-escrow/gateway.sock")
DEFAULT_DB = Path("/var/lib/synd-escrow/escrow_ledger.sqlite3")
DEFAULT_LOG = Path("/var/log/hop/synd_escrow_audit.jsonl")


class UnixIpcBroker:
    def __init__(self, sock_path: Path, ledger: SyndicateEscrowLedger) -> None:
        self.sock_path = sock_path
        self.ledger = ledger

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readline(), timeout=15.0)
            if not raw:
                return
            try:
                frame = json.loads(raw.decode("utf-8"))
                if not isinstance(frame, dict):
                    raise ValueError("Frame must be a JSON object.")
                method = str(frame.get("method", "GET"))
                path = str(frame.get("path", "/"))
                headers = frame.get("headers") if isinstance(frame.get("headers"), dict) else {}
                body = frame.get("body") if isinstance(frame.get("body"), dict) else {}
                status, payload = self.ledger.handle_request(method, path, headers, body)
            except (ValueError, TypeError) as exc:
                status, payload = 400, {"error": f"Malformed IPC frame: {exc}", "code": "MALFORMED_FRAME"}

            response_line = (json.dumps({"status": status, "body": payload}, ensure_ascii=False) + "\n").encode("utf-8")
            writer.write(response_line)
            await writer.drain()
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def serve_forever(self) -> None:
        self.sock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.sock_path.parent.chmod(0o755)
        except OSError:
            pass
        if self.sock_path.exists():
            self.sock_path.unlink()

        server = await asyncio.start_unix_server(self.handle_client, path=str(self.sock_path), limit=512 * 1024)
        os.chmod(self.sock_path, 0o666)

        stop_event = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass

        async with server:
            await stop_event.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=Path(os.environ.get("SYND_ESCROW_SOCK", str(DEFAULT_SOCK))))
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("SYND_ESCROW_DB", str(DEFAULT_DB))))
    parser.add_argument("--audit-log", type=Path, default=Path(os.environ.get("SYND_ESCROW_AUDIT_LOG", str(DEFAULT_LOG))))
    parser.add_argument("--mode", default=None)
    args = parser.parse_args()

    os.umask(0o077)
    ledger = SyndicateEscrowLedger(db_path=args.db, audit_log_path=args.audit_log, mode=args.mode)
    broker = UnixIpcBroker(sock_path=args.socket, ledger=ledger)
    try:
        asyncio.run(broker.serve_forever())
    finally:
        ledger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
