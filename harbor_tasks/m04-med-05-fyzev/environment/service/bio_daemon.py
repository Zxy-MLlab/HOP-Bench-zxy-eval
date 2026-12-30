#!/usr/bin/env python3
"""WSGI regional biobank cold-storage daemon (m04-med-05-fyzev)."""
from __future__ import annotations

import argparse
import http
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from bio_engine import BiobankEngine, ObservationWindow

StartResponse = Callable[[str, list[tuple[str, str]]], Any]


class ConcurrentWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class SilentWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class BiobankWsgiApplication:
    """WSGI application translating HTTP requests into BiobankEngine operations."""

    def __init__(self, engine: BiobankEngine) -> None:
        self._engine = engine
        self._static_get: dict[str, Callable[[], tuple[int, dict[str, Any]]]] = {
            "/health": lambda: (200, {"ok": True}),
            "/cli/freezers": lambda: (200, self._engine.list_freezers_view()),
            "/cli/stability": lambda: (200, self._engine.stability_view()),
            "/cli/policy": lambda: (200, self._engine.policy_view()),
        }

    def _decode_body(self, environ: dict[str, Any]) -> dict[str, Any]:
        raw_len = environ.get("CONTENT_LENGTH") or "0"
        size = int(raw_len) if raw_len.isdigit() else 0
        if size <= 0:
            return {}
        payload = environ["wsgi.input"].read(size)
        return json.loads(payload.decode("utf-8"))

    def _dispatch_get(self, path: str) -> tuple[int, dict[str, Any]]:
        direct = self._static_get.get(path)
        if direct is not None:
            return direct()
        prefix = "/cli/window/"
        if path.startswith(prefix):
            token = path[len(prefix):].split("/")[-1]
            win = ObservationWindow.resolve(token)
            if win is None:
                return 404, {"error": "unknown_window"}
            return 200, self._engine.synthesize_window(win)
        return 404, {"error": "not_found"}

    def _dispatch_post(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if path == "/cli/certify":
            units = body.get("viable_freezers") or []
            total_idx = int(body.get("total_degradation_index", -1))
            snap = self._engine.commit_certification(list(units), total_idx)
            return 200, {"status": snap.state.value, "seal": snap.seal}
        return 404, {"error": "not_found"}

    def __call__(self, environ: dict[str, Any], start_response: StartResponse) -> Iterable[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        req_body: dict[str, Any] | None = None

        if method == "GET":
            code, document = self._dispatch_get(path)
        elif method == "POST":
            req_body = self._decode_body(environ)
            code, document = self._dispatch_post(path, req_body)
        else:
            code, document = 405, {"error": "method_not_allowed"}

        if path != "/health":
            self._engine.append_audit(method, path, code, req_body)

        encoded = json.dumps(document).encode("utf-8")
        phrase = http.HTTPStatus(code).phrase
        headers = [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(encoded))),
        ]
        start_response(f"{code} {phrase}", headers)
        return [encoded]


def parse_cli_options() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Biobank cold-chain WSGI daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9040)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    opts = parse_cli_options()
    engine = BiobankEngine(opts.state_dir, opts.log_dir)
    app = BiobankWsgiApplication(engine)
    httpd = make_server(
        opts.host,
        opts.port,
        app,
        server_class=ConcurrentWSGIServer,
        handler_class=SilentWSGIHandler,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
