#!/usr/bin/env python3
"""Threaded WSGI HTTP daemon for m06-med-17-zhanghan510 (Pathology Cold-Courier 2PC)."""
from __future__ import annotations

import argparse
import http
import json
import re
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from cryo_ledger import CryoLedgerEngine

INCIDENT_RE = re.compile(r"^/api/lab/incident/([A-Za-z0-9_-]+)$")


class QuietWsgiHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class ThreadedWsgiServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


def _decode_json_body(environ: dict[str, Any]) -> dict[str, Any]:
    raw_len = environ.get("CONTENT_LENGTH") or "0"
    size = int(raw_len) if raw_len.isdigit() else 0
    if size <= 0:
        return {}
    raw = environ["wsgi.input"].read(size).decode("utf-8")
    parsed = json.loads(raw) if raw.strip() else {}
    return parsed if isinstance(parsed, dict) else {}


def build_wsgi_app(engine: CryoLedgerEngine) -> Callable[..., list[bytes]]:
    static_get: dict[str, Callable[[], tuple[int, dict[str, Any], str]]] = {
        "/health": lambda: (200, {"ok": True}, ""),
        "/api/lab/batches": engine.query_batches,
        "/api/lab/courier-capacity": engine.query_capacity,
        "/api/lab/temp-limits": engine.query_temp_limits,
        "/api/lab/locks": engine.query_locks,
        "/api/lab/manifest": engine.query_manifest,
    }
    static_post: dict[str, Callable[[dict[str, Any]], tuple[int, dict[str, Any], str]]] = {
        "/api/lab/locks/release": engine.release_lock,
        "/api/lab/pack": engine.pack_batch,
        "/api/lab/rollback": engine.rollback_hold,
        "/api/lab/dispatch": engine.dispatch_batch,
        "/api/lab/lock-manifest": lambda _b: engine.lock_manifest(),
    }

    def application(environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        req_body: dict[str, Any] | None = None

        try:
            if method == "GET":
                if path in static_get:
                    status, payload, note = static_get[path]()
                else:
                    match = INCIDENT_RE.match(path)
                    if match:
                        status, payload, note = engine.query_incident(match.group(1))
                    else:
                        status, payload, note = 404, {"error": "not_found", "path": path}, ""
            elif method == "POST":
                req_body = _decode_json_body(environ)
                handler = static_post.get(path)
                if handler is not None:
                    status, payload, note = handler(req_body)
                else:
                    status, payload, note = 404, {"error": "not_found", "path": path}, ""
            else:
                status, payload, note = 405, {"error": "method_not_allowed", "method": method}, ""
        except json.JSONDecodeError:
            status, payload, note = 400, {"error": "invalid_json"}, ""

        if path != "/health":
            engine.write_audit(method, path, status, req_body, note)

        reason = http.HTTPStatus(status).phrase if status in http.HTTPStatus._value2member_map_ else "Error"
        blob = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(blob))),
        ]
        start_response(f"{status} {reason}", headers)
        return [blob]

    return application


def main() -> None:
    parser = argparse.ArgumentParser(description="Pathology cold-courier 2PC WSGI daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9025)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()

    engine = CryoLedgerEngine(args.db_path, args.log_dir)
    app = build_wsgi_app(engine)
    httpd = make_server(
        args.host,
        args.port,
        app,
        server_class=ThreadedWsgiServer,
        handler_class=QuietWsgiHandler,
    )
    httpd.serve_forever()


if __name__ == "__main__":
    main()
