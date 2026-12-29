#!/usr/bin/env python3
"""WSGI entrypoint for Interbank Liquidity Corridor Quota Convergence (m01-fin-04-kindness-7)."""
from __future__ import annotations

import argparse
import http
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from corridor_engine import CorridorEngine, ServiceOutcome


class ThreadedCorridorServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class QuietWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def _status_line(code: int) -> str:
    try:
        phrase = http.HTTPStatus(code).phrase
    except ValueError:
        phrase = "OK"
    return f"{code} {phrase}"


def _decode_json_body(environ: dict[str, Any]) -> dict[str, Any]:
    raw_len = environ.get("CONTENT_LENGTH") or "0"
    try:
        length = max(0, int(raw_len))
    except ValueError:
        length = 0
    if length == 0:
        return {}
    stream = environ.get("wsgi.input")
    if stream is None:
        return {}
    chunk = stream.read(length)
    if not chunk.strip():
        return {}
    try:
        parsed = json.loads(chunk.decode("utf-8"))
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


class CorridorWSGIApp:
    def __init__(self, engine: CorridorEngine) -> None:
        self._engine = engine

    def __call__(
        self,
        environ: dict[str, Any],
        start_response: Callable[[str, list[tuple[str, str]]], Any],
    ) -> Iterable[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))

        if method == "GET" and path == "/health":
            outcome = ServiceOutcome(200, {"status": "ok", "service": "corridor_loop"})
        elif method == "GET":
            outcome = self._engine.execute("GET", path, {})
        elif method == "POST":
            payload = _decode_json_body(environ)
            outcome = self._engine.execute("POST", path, payload)
        else:
            outcome = ServiceOutcome(405, {"error": "method_not_allowed", "method": method})

        encoded = json.dumps(outcome.payload).encode("utf-8")
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(encoded))),
        ]
        start_response(_status_line(outcome.status_code), headers)
        return [encoded]


def parse_cli() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Corridor quota convergence WSGI daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9003)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/corridor_loop/corridor.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    return parser.parse_args()


def main() -> None:
    opts = parse_cli()
    engine = CorridorEngine(opts.db, opts.log_dir)
    app = CorridorWSGIApp(engine)
    httpd = make_server(
        opts.host,
        opts.port,
        app,
        server_class=ThreadedCorridorServer,
        handler_class=QuietWSGIHandler,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
