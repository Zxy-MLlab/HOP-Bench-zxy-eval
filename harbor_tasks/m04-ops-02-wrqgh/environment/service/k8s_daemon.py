#!/usr/bin/env python3
"""WSGI middleware-pipeline daemon for K8s Node-Autoscale Cost Audit (m04-ops-02-wrqgh)."""
from __future__ import annotations

import argparse
from functools import reduce
from http import HTTPStatus
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import k8s_seed as seed
import k8s_store as store


WsgiApp = Callable[[dict[str, Any], Callable[..., Any]], list[bytes]]


class ThreadedFinopsWsgiServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class SilentWsgiHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _status_line(code: int) -> str:
    try:
        st = HTTPStatus(code)
        return f"{st.value} {st.phrase}"
    except ValueError:
        return f"{code} Unknown"


def make_json_body_middleware(next_app: WsgiApp) -> WsgiApp:
    """Middleware layer 1: parse JSON request body for POST requests into environ."""
    def middleware(environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        verb = environ.get("REQUEST_METHOD", "GET").upper()
        if verb == "POST":
            length_str = environ.get("CONTENT_LENGTH") or "0"
            byte_len = int(length_str) if length_str.isdigit() else 0
            raw = environ["wsgi.input"].read(byte_len) if byte_len > 0 else b""
            environ["finops.req_body"] = json.loads(raw.decode("utf-8")) if raw else {}
        else:
            environ["finops.req_body"] = None
        return next_app(environ, start_response)

    return middleware


def make_audit_middleware(state: dict[str, Any]) -> Callable[[WsgiApp], WsgiApp]:
    """Middleware layer 2: capture status code and append non-health calls to cli_audit.jsonl."""
    def wrap(next_app: WsgiApp) -> WsgiApp:
        def middleware(environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
            captured = {"status": 500}

            def intercept_start(status_str: str, headers: list[tuple[str, str]], exc_info=None):
                captured["status"] = int(status_str.split(" ", 1)[0])
                return start_response(status_str, headers, exc_info)

            result = next_app(environ, intercept_start)
            path = environ.get("PATH_INFO", "/")
            if path != "/health":
                verb = environ.get("REQUEST_METHOD", "GET").upper()
                store.append_audit_line(
                    state,
                    verb,
                    path,
                    captured["status"],
                    environ.get("finops.req_body"),
                )
            return result

        return middleware

    return wrap


def make_json_serializer_middleware(
    endpoint_fn: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]
) -> WsgiApp:
    """Middleware layer 3: turn (status, dict) into UTF-8 JSON WSGI response."""
    def app(environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        code, payload = endpoint_fn(environ)
        raw = json.dumps(payload).encode("utf-8")
        start_response(
            _status_line(code),
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(raw))),
            ],
        )
        return [raw]

    return app


def build_core_router(state: dict[str, Any]) -> Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]:
    static_gets: dict[str, Callable[[], tuple[int, dict[str, Any]]]] = {
        "/health": lambda: (200, {"ok": True}),
        "/cli/pools": lambda: (200, {"windows": list(store.WINDOW_IDS), "pools": store.fetch_pool_records(state)}),
        "/cli/spot-rates": lambda: (200, {"spot_rates_cents": seed.SPOT_RATES_CENTS}),
        "/cli/region-multipliers": lambda: (200, {"region_multipliers_pct": seed.REGION_MULTIPLIERS_PCT}),
    }

    def handle_stage(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        aid = str(body.get("audit_id", ""))
        active = sorted(body.get("active_pools") or [])
        events = int(body.get("total_autoscale_events", -1))
        token = store.record_staged_rollup(state, aid, active, events)
        if not token:
            return (400, {"error": "invalid_audit_id"})
        return (200, {"status": "STAGED", "stage_token": token})

    def handle_sign(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = str(body.get("stage_token", ""))
        cents = int(body.get("total_cost_cents", -1))
        if not store.finalize_signed_audit(state, token, cents):
            return (400, {"error": "invalid_stage_token"})
        return (200, {"status": "SIGNED", "finops_seal": seed.FINOPS_SEAL})

    post_routes: dict[str, Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]] = {
        "/cli/start-audit": lambda _b: (200, {"status": "STARTED", "audit_id": store.begin_audit_session(state)}),
        "/cli/stage-cost": handle_stage,
        "/cli/sign-audit": handle_sign,
    }

    def dispatch(environ: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        verb = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "/")
        if verb == "GET":
            if path in static_gets:
                return static_gets[path]()
            if path.startswith("/cli/window/"):
                win = path.rsplit("/", 1)[-1].upper()
                if win not in store.WINDOW_IDS:
                    return (404, {"error": "unknown_window"})
                return (200, {"window": win, "records": store.synthesize_window_stream(win)})
            return (404, {"error": "not_found"})

        if verb == "POST":
            handler = post_routes.get(path)
            if handler is None:
                return (404, {"error": "not_found"})
            return handler(environ.get("finops.req_body") or {})

        return (404, {"error": "not_found"})

    return dispatch


def compose_wsgi_pipeline(state: dict[str, Any]) -> WsgiApp:
    base_app = make_json_serializer_middleware(build_core_router(state))
    layers = (
        make_audit_middleware(state),
        make_json_body_middleware,
    )
    return reduce(lambda app, layer: layer(app), layers, base_app)


def main() -> None:
    parser = argparse.ArgumentParser(description="K8s FinOps WSGI middleware-pipeline daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9048)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    state = store.create_store_state(args.state_dir, args.log_dir)
    app = compose_wsgi_pipeline(state)
    httpd = make_server(
        args.host,
        args.port,
        app,
        server_class=ThreadedFinopsWsgiServer,
        handler_class=SilentWsgiHandler,
    )
    httpd.serve_forever()


if __name__ == "__main__":
    main()
