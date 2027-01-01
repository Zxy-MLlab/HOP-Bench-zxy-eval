#!/usr/bin/env python3
"""Unix-domain-socket JSON-RPC 2.0 daemon for Blood Bank LIS."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socketserver
import sys
from typing import Any

from blood_db import TransfusionLedger


class _UdsRpcServer(socketserver.ThreadingUnixStreamServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, sock_path: str, ledger: TransfusionLedger) -> None:
        self.ledger = ledger
        super().__init__(sock_path, _RpcConnHandler)


class _RpcConnHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(262144)
        if not raw:
            return
        req_id: Any = None
        try:
            frame = json.loads(raw.decode("utf-8"))
            if not isinstance(frame, dict):
                raise ValueError("JSON-RPC frame must be a JSON object.")
            req_id = frame.get("id")
            method = str(frame.get("method") or "")
            params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
            outcome = self.server.ledger.dispatch(method, params)  # type: ignore[attr-defined]
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "http_status": outcome.http_status,
                    "body": outcome.body,
                },
            }
        except Exception as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "http_status": 400,
                    "body": {"error": str(exc), "code": "MALFORMED_RPC"},
                },
            }
        encoded = (json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8")
        self.wfile.write(encoded)
        self.wfile.flush()


def run_daemon(socket_path: Path, db_path: Path, log_dir: Path) -> int:
    os.umask(0o077)
    log_dir.mkdir(parents=True, exist_ok=True)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(socket_path.parent, 0o755)
    except OSError:
        pass
    if socket_path.exists():
        socket_path.unlink()

    ledger = TransfusionLedger(db_path=db_path, log_dir=log_dir)
    server = _UdsRpcServer(str(socket_path), ledger)
    os.chmod(socket_path, 0o666)

    def _shutdown(_signum: int, _frame: Any) -> None:
        server.shutdown()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        ledger.close()
        if socket_path.exists():
            try:
                socket_path.unlink()
            except OSError:
                pass
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--socket-path", type=Path, default=Path("/run/blood-bank/lis.sock"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/blood_bank/lis.sqlite3"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()
    return run_daemon(args.socket_path, args.db_path, args.log_dir)


if __name__ == "__main__":
    raise SystemExit(main())
