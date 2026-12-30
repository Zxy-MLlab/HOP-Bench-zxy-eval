#!/usr/bin/env python3
"""WSGI middleware-pipeline syndicate fee-split service (m04-fin-15-fyzev)."""
from __future__ import annotations

import argparse
import http
import json
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import fee_seed
import fee_store

WsgiApp = Callable[[dict[str, Any], Callable[..., Any]], Iterable[bytes]]


def _emit_json(start_response: Callable[..., Any], code: int, payload: dict[str, Any]) -> list[bytes]:
    encoded = json.dumps(payload).encode("utf-8")
    reason = http.HTTPStatus(code).phrase
    start_response(
        f"{code} {reason}",
        [("Content-Type", "application/json"), ("Content-Length", str(len(encoded)))],
    )
    return [encoded]


def wrap_audit_middleware(inner: WsgiApp, ctx: dict[str, Any]) -> WsgiApp:
    """Outer WSGI middleware recording non-health HTTP requests to JSONL audit log."""
    def audited_app(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        captured_code = [500]

        def observing_start(status_line: str, headers: list[tuple[str, str]], exc_info: Any = None) -> Any:
            captured_code[0] = int(status_line.split(" ", 1)[0])
            return start_response(status_line, headers, exc_info)

        result = inner(environ, observing_start)
        path = environ.get("PATH_INFO", "/")
        if path != "/health":
            method = environ.get("REQUEST_METHOD", "GET").upper()
            req_body = environ.get("fee.json_body")
            fee_store.append_audit_event(ctx, method, path, captured_code[0], req_body)
        return result

    return audited_app


def wrap_json_body_middleware(inner: WsgiApp) -> WsgiApp:
    """Middle WSGI layer decoding POST request JSON bodies onto environ['fee.json_body']."""
    def decoding_app(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        if method == "POST":
            length_str = environ.get("CONTENT_LENGTH") or "0"
            nbytes = int(length_str) if length_str.isdigit() else 0
            raw = environ["wsgi.input"].read(nbytes) if nbytes > 0 else b""
            environ["fee.json_body"] = json.loads(raw.decode("utf-8")) if raw else {}
        else:
            environ["fee.json_body"] = None
        return inner(environ, start_response)

    return decoding_app


def make_route_closures(ctx: dict[str, Any]) -> WsgiApp:
    """Inner WSGI dispatcher backed by per-endpoint route closures."""
    def route_health(_env: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"ok": True}

    def route_tranches(_env: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, {"quarters": list(fee_seed.QUARTERS), "tranches": fee_store.fetch_tranches(ctx)}

    def route_fee_schedule(_env: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, dict(fee_seed.FEE_SCHEDULE)

    def route_clawback_rules(_env: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 200, dict(fee_seed.CLAWBACK_RULES)

    def route_settle(env: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        body = env.get("fee.json_body") or {}
        active = sorted(body.get("active_tranches") or [])
        total = int(body.get("total_lead_fee_usd", -1))
        seal = fee_store.insert_settlement(ctx, active, total)
        return 200, {"status": "SETTLED", "seal": seal}

    def route_stream(quarter_raw: str) -> tuple[int, dict[str, Any]]:
        q = quarter_raw.upper()
        if q not in fee_seed.QUARTERS:
            return 404, {"error": "unknown_quarter"}
        return 200, {"quarter": q, "records": fee_store.synthesize_quarter_records(q)}

    exact_table: dict[tuple[str, str], Callable[[dict[str, Any]], tuple[int, dict[str, Any]]]] = {
        ("GET", "/health"): route_health,
        ("GET", "/api/syndicate/tranches"): route_tranches,
        ("GET", "/api/syndicate/fee-schedule"): route_fee_schedule,
        ("GET", "/api/syndicate/clawback-rules"): route_clawback_rules,
        ("POST", "/api/syndicate/settle"): route_settle,
    }

    def router_app(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "/")
        handler = exact_table.get((method, path))
        if handler is not None:
            status, doc = handler(environ)
        elif method == "GET" and path.startswith("/api/syndicate/stream/"):
            status, doc = route_stream(path.rsplit("/", 1)[-1])
        else:
            status, doc = 404, {"error": "not_found"}
        return _emit_json(start_response, status, doc)

    return router_app


def build_wsgi_pipeline(state_dir: Path, log_dir: Path) -> WsgiApp:
    ctx = fee_store.init_store_context(state_dir, log_dir)
    router = make_route_closures(ctx)
    with_json = wrap_json_body_middleware(router)
    return wrap_audit_middleware(with_json, ctx)


def _make_server_types() -> tuple[type[WSGIServer], type[WSGIRequestHandler]]:
    class _ThreadedServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True
        allow_reuse_address = True

    class _QuietHandler(WSGIRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

    return _ThreadedServer, _QuietHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Syndicate fee-split WSGI middleware service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9037)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    opts = parser.parse_args()
    srv_cls, hdl_cls = _make_server_types()
    pipeline = build_wsgi_pipeline(opts.state_dir, opts.log_dir)
    server = make_server(opts.host, opts.port, pipeline, server_class=srv_cls, handler_class=hdl_cls)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
