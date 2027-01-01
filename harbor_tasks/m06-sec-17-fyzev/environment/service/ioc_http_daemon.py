#!/usr/bin/env python3
"""HTTP/JSON daemon for m06-sec-17-fyzev backed by hash-chained WAL NDJSON."""
from __future__ import annotations

import argparse
import json
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ioc_coordinator import SocIngestionCoordinator


class AuditSink:
    """Append-only NDJSON HTTP audit log writer."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._path = log_dir / "ioc_http_audit.ndjson"
        self._lock = threading.Lock()
        self._seq = 0

    def emit(
        self,
        method: str,
        path: str,
        status: int,
        req: dict[str, Any] | None,
        note: str,
    ) -> None:
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(time.time(), 4),
                "method": method,
                "path": path,
                "status": status,
                "req": req,
                "note": note,
            }
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
                fh.flush()


class SocHttpServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        coordinator: SocIngestionCoordinator,
        audit: AuditSink,
    ) -> None:
        super().__init__(server_address, SocRequestHandler)
        self.coordinator = coordinator
        self.audit = audit


class SocRequestHandler(BaseHTTPRequestHandler):
    server: SocHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "Multi-Status" if code == 207 else "Locked" if code == 423 else "OK"
        self.send_response(code, phrase)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> tuple[dict[str, Any] | None, bool]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}, True
        try:
            raw = self.rfile.read(length).decode("utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return None, False
            return parsed, True
        except Exception:
            return None, False

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        coord = self.server.coordinator

        if path == "/health":
            self._send_json(200, {"ok": True})
            return

        if path == "/api/ioc/bundles":
            code, body, note = coord.get_bundles()
        elif path == "/api/ioc/confidence-policy":
            code, body, note = coord.get_policy()
        elif path == "/api/ioc/siem-quota":
            code, body, note = coord.get_quota()
        elif path == "/api/ioc/rule-syntax":
            code, body, note = coord.get_syntax()
        elif path == "/api/ioc/checkpoints":
            code, body, note = coord.get_checkpoints()
        elif path == "/api/ioc/locks":
            code, body, note = coord.get_locks()
        elif path == "/api/ioc/ingest-ledger":
            code, body, note = coord.get_ingest_ledger()
        elif path.startswith("/api/ioc/status/"):
            bid = path.removeprefix("/api/ioc/status/").strip("/")
            code, body, note = coord.get_bundle_status(bid)
        elif path.startswith("/api/ioc/incident/"):
            inc_id = path.removeprefix("/api/ioc/incident/").strip("/")
            code, body, note = coord.get_incident(inc_id)
        else:
            code, body, note = 404, {"error": "not_found", "path": path}, ""

        self.server.audit.emit("GET", path, code, None, note)
        self._send_json(code, body)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        coord = self.server.coordinator
        payload, ok = self._read_body()
        if not ok or payload is None:
            self.server.audit.emit("POST", path, 400, None, "MALFORMED_JSON")
            self._send_json(400, {"error": "invalid_json_body"})
            return

        if path == "/api/ioc/stage":
            code, body, note = coord.stage_bundle(str(payload.get("bundle_id", "")))
        elif path == "/api/ioc/commit-batch":
            items = payload.get("items")
            token = payload.get("checkpoint_token")
            code, body, note = coord.commit_batch(
                str(payload.get("batch_id", "")),
                items if isinstance(items, list) else [],
                str(token) if token is not None else None,
            )
        elif path == "/api/ioc/locks/release":
            code, body, note = coord.release_lock(str(payload.get("lock_id", "")))
        elif path == "/api/ioc/activate-ruleset":
            code, body, note = coord.activate_ruleset()
        else:
            code, body, note = 404, {"error": "not_found", "path": path}, ""

        self.server.audit.emit("POST", path, code, payload, note)
        self._send_json(code, body)


def main() -> None:
    parser = argparse.ArgumentParser(description="SOC IOC 2PC WAL HTTP Daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9030)
    parser.add_argument("--wal-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    coord = SocIngestionCoordinator(args.wal_path)
    audit = AuditSink(args.log_dir)
    srv = SocHttpServer((args.host, args.port), coord, audit)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
