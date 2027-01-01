#!/usr/bin/env python3
"""Minimal HTTP/1.1 daemon backed by hash-chained WAL NDJSON for m06-med-06-kindness-7."""
from __future__ import annotations

import argparse
import json
import socketserver
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from wal_engine import CssdWalEngine

REASON_PHRASES: dict[int, str] = {
    200: "OK",
    207: "Multi-Status",
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    423: "Locked",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


def dispatch_route(
    engine: CssdWalEngine,
    verb: str,
    target: str,
    payload: dict[str, Any] | None,
) -> tuple[int, dict[str, Any], str]:
    clean_path = target.split("?", 1)[0]
    if verb == "GET" and clean_path == "/health":
        return engine.health()
    if verb == "GET" and clean_path == "/api/cssd/catalog":
        return engine.get_catalog()
    if verb == "GET" and clean_path == "/api/cssd/autoclave":
        return engine.get_autoclave()
    if verb == "GET" and clean_path == "/api/cssd/locks":
        return engine.get_locks()
    if verb == "GET" and clean_path == "/api/cssd/ledger":
        return engine.get_ledger()
    if verb == "GET" and clean_path.startswith("/api/cssd/checkpoint/"):
        wave_id = unquote(clean_path[len("/api/cssd/checkpoint/") :])
        return engine.get_checkpoint(wave_id)
    if verb == "GET" and clean_path.startswith("/api/cssd/incident/"):
        inc_id = unquote(clean_path[len("/api/cssd/incident/") :])
        return engine.get_incident(inc_id)
    if verb == "POST" and clean_path == "/api/cssd/locks/release":
        body = payload or {}
        return engine.release_lock(str(body.get("lock_id", "")))
    if verb == "POST" and clean_path == "/api/cssd/dispatch-wave":
        body = payload or {}
        raw_kits = body.get("kit_ids")
        kit_list = [str(x) for x in raw_kits] if isinstance(raw_kits, list) else []
        return engine.dispatch_wave(
            str(body.get("wave_id", "")),
            kit_list,
            str(body.get("checkpoint_token") or "INIT"),
        )
    if verb == "POST" and clean_path == "/api/cssd/seal":
        return engine.seal_manifest()
    return 404, {"error": "route_not_found", "path": clean_path}, ""


class CssdConnectionHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw_req_line = self.rfile.readline(65536)
        if not raw_req_line:
            return
        parts = raw_req_line.decode("iso-8859-1").strip().split(" ")
        if len(parts) < 2:
            return
        verb = parts[0].upper()
        target = parts[1]

        headers: dict[str, str] = {}
        while True:
            hdr_line = self.rfile.readline(65536)
            if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                break
            k, sep, v = hdr_line.decode("iso-8859-1").partition(":")
            if sep:
                headers[k.strip().lower()] = v.strip()

        req_payload: dict[str, Any] | None = None
        if verb == "POST":
            clen = int(headers.get("content-length") or "0")
            raw_body = self.rfile.read(clen) if clen > 0 else b""
            if raw_body:
                try:
                    parsed = json.loads(raw_body.decode("utf-8"))
                    req_payload = parsed if isinstance(parsed, dict) else {}
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
            else:
                req_payload = {}

        engine: CssdWalEngine = self.server.wal_engine  # type: ignore[attr-defined]
        status, resp_obj, note = dispatch_route(engine, verb, target, req_payload)
        if target.split("?", 1)[0] != "/health":
            engine.append_audit(verb, target.split("?", 1)[0], status, req_payload, note)
        self._send_json(status, resp_obj)

    def _send_json(self, status: int, body: dict[str, Any]) -> None:
        blob = json.dumps(body, separators=(",", ":")).encode("utf-8")
        phrase = REASON_PHRASES.get(status, "Status")
        head = (
            f"HTTP/1.1 {status} {phrase}\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(blob)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        self.wfile.write(head + blob)
        self.wfile.flush()


class CssdHttpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], wal_engine: CssdWalEngine) -> None:
        self.wal_engine = wal_engine
        super().__init__(addr, CssdConnectionHandler)


def run_daemon() -> None:
    parser = argparse.ArgumentParser(description="CSSD WAL-NDJSON HTTP Daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9023)
    parser.add_argument("--wal-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    engine = CssdWalEngine(args.wal_path, args.log_dir / "cssd_audit.ndjson")
    with CssdHttpServer((args.host, args.port), engine) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    run_daemon()
