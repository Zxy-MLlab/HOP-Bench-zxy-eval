#!/usr/bin/env python3
"""WSGI Supply-Chain Dependency Patch-Wave Orchestrator for m01-sec-19-ricardoyang210-glitch."""
from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from dep_engine import DepPatchEngine, EngineOutcome

RouteAction = Callable[[DepPatchEngine, object, dict[str, str], dict], EngineOutcome]

ROUTE_TABLE: dict[tuple[str, str], RouteAction] = {
    ("GET", "/api/dep/manifest"): DepPatchEngine.op_manifest,
    ("GET", "/api/dep/repos"): DepPatchEngine.op_repos,
    ("GET", "/api/dep/regressions"): DepPatchEngine.op_regressions,
    ("POST", "/api/dep/pin-patch"): DepPatchEngine.op_pin_patch,
    ("POST", "/api/dep/reallocate-runners"): DepPatchEngine.op_reallocate_runners,
    ("POST", "/api/dep/advance-wave"): DepPatchEngine.op_advance_wave,
    ("GET", "/api/dep/convergence-gate"): DepPatchEngine.op_convergence_gate,
    ("POST", "/api/dep/release-wave"): DepPatchEngine.op_release_wave,
}


class ThreadedDepWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class SilentWSGIRequestHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return


def _decode_wsgi_body(environ: dict) -> dict:
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
    except ValueError:
        length = 0
    if length <= 0:
        return {}
    raw = environ["wsgi.input"].read(length)
    try:
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _unknown_endpoint_action(method: str, path: str) -> RouteAction:
    def _fallback(_engine, _conn, _meta, _body) -> EngineOutcome:
        return EngineOutcome(
            404,
            {"error": "unknown_endpoint", "method": method, "path": path},
            {"error": "unknown_endpoint"},
        )

    return _fallback


class DepPatchWsgiApp:
    def __init__(self, engine: DepPatchEngine) -> None:
        self._engine = engine

    def __call__(self, environ: dict, start_response) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))

        if method == "GET" and path == "/health":
            return self._emit_json(start_response, 200, {"status": "ok"})

        body = _decode_wsgi_body(environ) if method == "POST" else {}
        action = ROUTE_TABLE.get((method, path)) or _unknown_endpoint_action(method, path)
        code, payload = self._engine.execute_metered(method, path, body, action)
        return self._emit_json(start_response, code, payload)

    @staticmethod
    def _emit_json(start_response, code: int, payload: dict) -> list[bytes]:
        wire = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        phrase = HTTPStatus(code).phrase
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(wire))),
        ]
        start_response(f"{code} {phrase}", headers)
        return [wire]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dep Patch-Wave WSGI service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9015)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    opts = parse_args()
    engine = DepPatchEngine(opts.db, opts.log_dir)
    app = DepPatchWsgiApp(engine)
    httpd = make_server(
        opts.host,
        opts.port,
        app,
        server_class=ThreadedDepWSGIServer,
        handler_class=SilentWSGIRequestHandler,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
