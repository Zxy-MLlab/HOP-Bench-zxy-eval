#!/usr/bin/env python3
"""WSGI HTTP+SQLite endpoint posture-drift streaming daemon (m04-sec-17-kindness-7)."""
from __future__ import annotations

import argparse
import dataclasses
import http
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from edr_engine import EngineReply, PostureEngine


@dataclasses.dataclass(frozen=True, slots=True)
class DaemonOptions:
    host: str
    port: int
    state_dir: Path
    log_dir: Path


class _ConcurrentWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class _SilentWSGIHandler(WSGIRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return


class EdrWsgiApp:
    """WSGI application bridging HTTP requests to PostureEngine."""

    def __init__(self, engine: PostureEngine) -> None:
        self._engine = engine

    @staticmethod
    def _decode_request_body(environ: dict) -> dict:
        raw_len = environ.get("CONTENT_LENGTH") or "0"
        length = int(raw_len) if raw_len.isdigit() else 0
        if length <= 0:
            return {}
        raw_bytes = environ["wsgi.input"].read(length)
        return json.loads(raw_bytes.decode("utf-8"))

    def _route_get(self, path: str) -> EngineReply:
        static_routes: dict[str, Callable[[], EngineReply]] = {
            "/health": self._engine.probe_health,
            "/api/edr/fleets": self._engine.query_fleets,
            "/api/edr/weights": self._engine.query_weights,
        }
        handler = static_routes.get(path)
        if handler is not None:
            return handler()
        prefix = "/api/edr/window/"
        if path.startswith(prefix):
            return self._engine.render_window(path[len(prefix):].split("/")[-1])
        return EngineReply(404, {"error": "not_found"})

    def _route_post(self, path: str, body: dict) -> EngineReply:
        prefix = "/api/edr/record/"
        if path.startswith(prefix):
            return self._engine.persist_window_record(path[len(prefix):].split("/")[-1], body)
        if path == "/api/edr/reconcile":
            return self._engine.persist_reconciliation(body)
        if path == "/api/edr/sign":
            return self._engine.persist_seal(body)
        return EngineReply(404, {"error": "not_found"})

    def __call__(self, environ: dict, start_response: Callable) -> Iterable[bytes]:
        verb = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "/")
        req_body: dict | None = None

        if verb == "GET":
            reply = self._route_get(path)
        elif verb == "POST":
            req_body = self._decode_request_body(environ)
            reply = self._route_post(path, req_body)
        else:
            reply = EngineReply(405, {"error": "method_not_allowed"})

        if not reply.audit_exempt:
            self._engine.emit_audit(verb, path, reply.status_code, req_body)

        encoded = json.dumps(reply.payload).encode("utf-8")
        phrase = http.HTTPStatus(reply.status_code).phrase
        start_response(
            f"{reply.status_code} {phrase}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(encoded))),
            ],
        )
        return [encoded]


def parse_options() -> DaemonOptions:
    cli = argparse.ArgumentParser(description="EDR posture-drift WSGI service")
    cli.add_argument("--host", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=9057)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--log-dir", type=Path, required=True)
    ns = cli.parse_args()
    return DaemonOptions(host=ns.host, port=ns.port, state_dir=ns.state_dir, log_dir=ns.log_dir)


def run_daemon() -> None:
    opts = parse_options()
    engine = PostureEngine(opts.state_dir, opts.log_dir)
    wsgi_app = EdrWsgiApp(engine)
    httpd = make_server(
        opts.host,
        opts.port,
        wsgi_app,
        server_class=_ConcurrentWSGIServer,
        handler_class=_SilentWSGIHandler,
    )
    httpd.serve_forever()


if __name__ == "__main__":
    run_daemon()
