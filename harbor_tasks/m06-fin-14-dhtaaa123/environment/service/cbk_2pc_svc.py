#!/usr/bin/env python3
"""WSGI middleware pipeline (audit -> JSON body -> router closures) for m06-fin-14-dhtaaa123."""
from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import cbk_seed as seed
import cbk_store as store

WsgiApp = Callable[[dict[str, Any], Callable[..., Any]], Iterable[bytes]]
FAULT_KEYS = ("fault_pre_commit", "fault_post_commit")


def emit_json(
    start_response: Callable[..., Any],
    code: int,
    payload: dict[str, Any],
) -> list[bytes]:
    raw = json.dumps(payload).encode("utf-8")
    status_line = f"{code} {HTTPStatus(code).phrase}"
    start_response(
        status_line,
        [("Content-Type", "application/json"), ("Content-Length", str(len(raw)))],
    )
    return [raw]


def build_router(rt: dict[str, Any]) -> WsgiApp:
    def on_health(_env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return 200, {"ok": True}, ""

    def on_cases(_env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return 200, {"cases": seed.CASES}, ""

    def on_reserve(_env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return 200, {"acquirer_bin": seed.ACQUIRER_BIN, "reserve_cents": seed.RESERVE_CENTS}, ""

    def on_refunds(_env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return 200, {"refunds": store.query_refunds(rt)}, ""

    def on_hold(env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        body = env["cbk.json"] or {}
        return store.place_hold(rt, str(body.get("case_id", "")))

    def on_refund(env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        body = env["cbk.json"] or {}
        return store.commit_refund(rt, str(body.get("case_id", "")), str(body.get("hold_token", "")))

    def on_seal(_env: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return store.seal_settlement(rt)

    routes: dict[tuple[str, str], Callable[[dict[str, Any]], tuple[int, dict[str, Any], str]]] = {
        ("GET", "/health"): on_health,
        ("GET", "/api/cbk/cases"): on_cases,
        ("GET", "/api/cbk/reserve"): on_reserve,
        ("GET", "/api/cbk/refunds"): on_refunds,
        ("POST", "/api/cbk/hold"): on_hold,
        ("POST", "/api/cbk/refund"): on_refund,
        ("POST", "/api/cbk/seal"): on_seal,
    }

    def router_app(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        key = (environ.get("REQUEST_METHOD", "GET").upper(), environ.get("PATH_INFO", "/"))
        fn = routes.get(key)
        if fn is None:
            environ["cbk.note"] = ""
            return emit_json(start_response, 404, {"error": "not_found"})
        code, payload, note = fn(environ)
        environ["cbk.note"] = note
        return emit_json(start_response, code, payload)

    return router_app


def json_body_middleware(downstream: WsgiApp) -> WsgiApp:
    def wrapper(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        if method == "POST":
            length = int(environ.get("CONTENT_LENGTH") or "0")
            raw = environ["wsgi.input"].read(length) if length > 0 else b""
            environ["cbk.json"] = json.loads(raw.decode("utf-8")) if raw else {}
        else:
            environ["cbk.json"] = None
        return downstream(environ, start_response)

    return wrapper


def audit_middleware(rt: dict[str, Any], downstream: WsgiApp) -> WsgiApp:
    def wrapper(environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        captured = {"code": 500}

        def intercept_start(status_line: str, headers: list[tuple[str, str]], exc_info: Any = None) -> Any:
            captured["code"] = int(status_line.split(" ", 1)[0])
            return start_response(status_line, headers, exc_info)

        result = list(downstream(environ, intercept_start))
        path = environ.get("PATH_INFO", "/")
        if path != "/health":
            method = environ.get("REQUEST_METHOD", "GET").upper()
            store.append_audit_event(
                rt,
                method,
                path,
                captured["code"],
                environ.get("cbk.json"),
                str(environ.get("cbk.note", "")),
            )
        return result

    return wrapper


def compose_pipeline(rt: dict[str, Any]) -> WsgiApp:
    return audit_middleware(rt, json_body_middleware(build_router(rt)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Chargeback 2PC WSGI Middleware Pipeline")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9018)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    opts = parser.parse_args()

    rt = store.create_runtime(opts.state_dir, opts.log_dir)
    app = compose_pipeline(rt)

    server_cls = type(
        "CbkThreadedServer",
        (ThreadingMixIn, WSGIServer),
        {"daemon_threads": True, "allow_reuse_address": True},
    )
    handler_cls = type(
        "CbkQuietHandler",
        (WSGIRequestHandler,),
        {"log_message": lambda self, *args: None},
    )
    with make_server(opts.host, opts.port, app, server_class=server_cls, handler_class=handler_cls) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
