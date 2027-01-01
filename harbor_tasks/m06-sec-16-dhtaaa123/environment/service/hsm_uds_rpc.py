#!/usr/bin/env python3
"""Unix Domain Socket JSON-RPC 2.0 daemon for m06-sec-16-dhtaaa123."""
from __future__ import annotations

import argparse
import json
import os
import signal
import socketserver
from pathlib import Path
from typing import Any

from hsm_vault_store import HsmVaultStore


class _JsonRpcUdsHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.readline(1_048_576)
        if not raw:
            return
        req_id: Any = None
        try:
            frame = json.loads(raw.decode("utf-8"))
            req_id = frame.get("id")
            rpc_method = str(frame.get("method", ""))
            params = frame.get("params")
            status, body = self.server.store.dispatch(rpc_method, params)  # type: ignore[attr-defined]
            if status == 200:
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"http_status": 200, "body": body},
                }
            else:
                reply = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32000,
                        "message": f"HTTP {status}",
                        "data": {"http_status": status, "body": body},
                    },
                }
        except Exception as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32700,
                    "message": "HTTP 400",
                    "data": {"http_status": 400, "body": {"error": "malformed_rpc", "detail": str(exc)}},
                },
            }
        self.wfile.write((json.dumps(reply, separators=(",", ":")) + "\n").encode("utf-8"))
        self.wfile.flush()


class HsmUdsRpcServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, sock_path: Path, store: HsmVaultStore) -> None:
        self.store = store
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        if sock_path.exists():
            sock_path.unlink()
        super().__init__(str(sock_path), _JsonRpcUdsHandler)
        os.chmod(sock_path, 0o666)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="HSM FIPS-L3 Escrow Unix-Socket JSON-RPC Daemon")
    ap.add_argument("--socket-path", type=Path, default=Path("/run/hsm-escrow/rpc.sock"))
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    return ap.parse_args()


def main() -> None:
    ns = parse_args()
    store = HsmVaultStore(db_path=ns.db_path, log_dir=ns.log_dir)
    srv = HsmUdsRpcServer(ns.socket_path, store)

    def _shutdown(_signum: int, _frame: Any) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    try:
        srv.serve_forever()
    except SystemExit:
        pass
    finally:
        srv.server_close()
        if ns.socket_path.exists():
            try:
                ns.socket_path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    main()
