#!/usr/bin/env python3
"""Unix Domain Socket JSON-RPC 2.0 daemon for m06-fin-17-fyzev."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import socketserver
import sys
from typing import Any

from muni_store import MuniSqliteStore


def dispatch_rpc(store: MuniSqliteStore, method: str, params: dict[str, Any]) -> tuple[int, dict[str, Any], str, bool]:
    """Dispatch a JSON-RPC method to the SQLite store. Returns (status, body, audit_note, quiet)."""
    if method == "muni.health":
        return 200, {"ok": True}, "", True
    if method == "muni.list_lots":
        st, body, note = store.op_list_lots()
        return st, body, note, False
    if method == "muni.escrow_status":
        st, body, note = store.op_escrow_status()
        return st, body, note, False
    if method == "muni.list_locks":
        st, body, note = store.op_list_locks()
        return st, body, note, False
    if method == "muni.release_lock":
        st, body, note = store.op_release_lock(str(params.get("lot_id", "")))
        return st, body, note, False
    if method == "muni.earmark":
        st, body, note = store.op_earmark(str(params.get("lot_id", "")))
        return st, body, note, False
    if method == "muni.disburse":
        raw_ver = params.get("version")
        ver = int(raw_ver) if raw_ver is not None else None
        st, body, note = store.op_disburse(str(params.get("lot_id", "")), ver)
        return st, body, note, False
    if method == "muni.paid_ledger":
        st, body, note = store.op_paid_ledger()
        return st, body, note, False
    if method == "muni.get_incident":
        st, body, note = store.op_get_incident(str(params.get("lot_id", "")))
        return st, body, note, False
    if method == "muni.list_incidents":
        st, body, note = store.op_list_incidents()
        return st, body, note, False
    if method == "muni.close_clearing":
        st, body, note = store.op_close_clearing()
        return st, body, note, False
    return 404, {"status": 404, "error": "unknown_rpc_method", "method": method}, "UNKNOWN_METHOD", False


class MuniUnixRpcServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, sock_path: str, store: MuniSqliteStore) -> None:
        self.store = store
        super().__init__(sock_path, MuniRpcRequestHandler)


class MuniRpcRequestHandler(socketserver.StreamRequestHandler):
    server: MuniUnixRpcServer

    def handle(self) -> None:
        raw_line = self.rfile.readline(1_048_576)
        if not raw_line:
            return
        try:
            frame = json.loads(raw_line.decode("utf-8"))
            req_id = frame.get("id", 1)
            method = str(frame.get("method", ""))
            params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        except Exception:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "status": 400,
                "result": {"status": 400, "error": "malformed_jsonrpc"},
            }
            self.wfile.write((json.dumps(err_resp) + "\n").encode("utf-8"))
            self.wfile.flush()
            return

        status, body, note, quiet = dispatch_rpc(self.server.store, method, params)
        if not quiet:
            self.server.store.record_audit(method, status, params, note)
        reply = {
            "jsonrpc": "2.0",
            "id": req_id,
            "status": status,
            "result": body,
        }
        self.wfile.write((json.dumps(reply) + "\n").encode("utf-8"))
        self.wfile.flush()


def main() -> None:
    parser = argparse.ArgumentParser(description="Municipal Bond Coupon 2PC Unix Socket JSON-RPC Daemon")
    parser.add_argument("--sock-path", type=Path, default=Path("/run/muni-2pc/clearing.sock"))
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    args.sock_path.parent.mkdir(parents=True, exist_ok=True)
    if args.sock_path.exists():
        args.sock_path.unlink()

    store = MuniSqliteStore(args.state_dir, args.log_dir)
    srv = MuniUnixRpcServer(str(args.sock_path), store)
    os.chmod(args.sock_path, 0o666)

    def _shutdown(_sig: int, _frame: Any) -> None:
        import threading
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        store.close()
        if args.sock_path.exists():
            try:
                args.sock_path.unlink()
            except OSError:
                pass


if __name__ == "__main__":
    sys.exit(main() or 0)
