#!/usr/bin/env python3
"""WSGI HTTP server entrypoint for m07-med-08-fyzev (Clinical Trial AE Lock & DSMB Gate)."""
from __future__ import annotations

import argparse
import json
import socketserver
import sys
import threading
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dsmb_engine import DsmbReconciliationEngine, ServiceReply  # noqa: E402


class SilentWSGIHandler(WSGIRequestHandler):
    """Suppress per-request stderr access logs."""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class ThreadedWSGIServer(socketserver.ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class DsmbWsgiApplication:
    """Minimal WSGI router delegating clinical trial operations to DsmbReconciliationEngine."""

    def __init__(self, engine: DsmbReconciliationEngine) -> None:
        self._engine = engine
        self._audit_lock = threading.Lock()
        self._get_routes: dict[str, Callable[[], ServiceReply]] = {
            "/health": engine.query_health,
            "/api/trial/sites": engine.query_sites,
            "/api/trial/edc/saes": engine.query_edc_saes,
            "/api/trial/safety/saes": engine.query_safety_saes,
            "/api/trial/dsmb/criteria": engine.query_criteria,
            "/api/trial/dsmb/status": engine.query_queue_status,
            "/api/trial/dsmb/readback": engine.query_readback,
        }
        self._post_routes: dict[str, Callable[[dict[str, Any]], ServiceReply]] = {
            "/api/trial/reconcile/submit": engine.command_submit,
            "/api/trial/reconcile/amend": engine.command_amend,
            "/api/trial/lock": engine.command_lock,
        }

    @staticmethod
    def _decode_request_body(environ: dict[str, Any]) -> dict[str, Any]:
        raw_len = environ.get("CONTENT_LENGTH") or "0"
        length = int(raw_len)
        if length <= 0:
            return {}
        stream = environ["wsgi.input"]
        return json.loads(stream.read(length).decode("utf-8"))

    def _dispatch(self, method: str, path: str, environ: dict[str, Any]) -> ServiceReply:
        if method == "GET":
            handler = self._get_routes.get(path)
            if handler is not None:
                return handler()
            return ServiceReply(status_code=404, payload={"error": "unknown endpoint"})

        if method == "POST":
            try:
                body = self._decode_request_body(environ)
            except Exception:
                return ServiceReply(status_code=400, payload={"error": "invalid json"})
            if not isinstance(body, dict):
                return ServiceReply(400, {"error": "JSON object required"})
            handler = self._post_routes.get(path)
            if handler is not None:
                return handler(body)
            return ServiceReply(
                status_code=404,
                payload={"error": "unknown endpoint"},
                req_body=body,
            )

        return ServiceReply(status_code=405, payload={"error": "method not allowed"})

    def __call__(
        self,
        environ: dict[str, Any],
        start_response: Callable[[str, list[tuple[str, str]]], Any],
    ) -> Iterable[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        # Serialize each state transition with its audit entry, including concurrent lock requests.
        with self._audit_lock:
            reply = self._dispatch(method, path, environ)
            self._engine.append_audit(method, path, reply)
        encoded = json.dumps(reply.payload, sort_keys=True).encode("utf-8")
        phrase = HTTPStatus(reply.status_code).phrase
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(encoded))),
        ]
        start_response(f"{reply.status_code} {phrase}", headers)
        return [encoded]


def parse_cli(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DSMB clinical trial AE lock WSGI service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8991)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/ae_lock"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    return parser.parse_args(argv)


def main() -> None:
    cfg = parse_cli()
    engine = DsmbReconciliationEngine(cfg.state_dir, cfg.log_dir)
    wsgi_app = DsmbWsgiApplication(engine)
    httpd = make_server(
        cfg.host,
        cfg.port,
        wsgi_app,
        server_class=ThreadedWSGIServer,
        handler_class=SilentWSGIHandler,
    )
    httpd.serve_forever()


if __name__ == "__main__":
    main()
