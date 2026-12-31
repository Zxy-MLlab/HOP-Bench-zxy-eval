#!/usr/bin/env python3
"""WSGI middleware pipeline daemon for m06-med-06-kindness-7 (Surgical Implant Sterile-Kit 2PC)."""
from __future__ import annotations

import argparse
from functools import reduce
from http.client import responses as STATUS_TEXT
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import kit_seed as seed_data
import kit_store as ks

WsgiCallable = Callable[[dict[str, Any], Callable[..., Any]], Iterable[bytes]]
Middleware = Callable[[WsgiCallable], WsgiCallable]


def _make_json_middleware() -> Middleware:
    def wrap(next_stage: WsgiCallable) -> WsgiCallable:
        def handle(environ: dict[str, Any], respond: Callable[..., Any]) -> Iterable[bytes]:
            verb = environ.get("REQUEST_METHOD", "GET").upper()
            if verb == "POST":
                cl = int(environ.get("CONTENT_LENGTH") or 0)
                raw_bytes = environ["wsgi.input"].read(cl) if cl > 0 else b""
                environ["x.req_payload"] = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
            else:
                environ["x.req_payload"] = None
            return next_stage(environ, respond)

        return handle

    return wrap


def _make_audit_middleware(env: SimpleNamespace) -> Middleware:
    def wrap(next_stage: WsgiCallable) -> WsgiCallable:
        def handle(environ: dict[str, Any], respond: Callable[..., Any]) -> Iterable[bytes]:
            status_holder = [200]

            def spy_start(status_str: str, hdrs: list[tuple[str, str]], exc: Any = None) -> Any:
                status_holder[0] = int(status_str.partition(" ")[0])
                return respond(status_str, hdrs, exc)

            body_iter = tuple(next_stage(environ, spy_start))
            target = environ.get("PATH_INFO", "/")
            if target != "/health":
                ks.write_audit(
                    env,
                    environ.get("REQUEST_METHOD", "GET").upper(),
                    target,
                    status_holder[0],
                    environ.get("x.req_payload"),
                    environ.get("x.audit_tag", ""),
                )
            return body_iter

        return handle

    return wrap


def _make_route_closures(env: SimpleNamespace) -> WsgiCallable:
    table: list[tuple[str, str, Callable[[dict[str, Any] | None], tuple[int, dict[str, Any], str]]]] = [
        ("GET", "/health", lambda _: (200, {"ok": True}, "")),
        (
            "GET",
            "/api/kits/inventory",
            lambda _: (200, ks.fetch_inventory_payload(env), ""),
        ),
        (
            "GET",
            "/api/kits/autoclave",
            lambda _: (
                200,
                {
                    "release_window": seed_data.RELEASE_WINDOW,
                    "autoclave_batch": seed_data.AUTOCLAVE_BATCH,
                    "bio_indicator_pass": True,
                },
                "",
            ),
        ),
        (
            "GET",
            "/api/kits/released",
            lambda _: (200, {"released": ks.fetch_released_list(env)}, ""),
        ),
        (
            "POST",
            "/api/kits/reserve",
            lambda body: ks.attempt_tray_reserve(env, str((body or {}).get("kit_id", ""))),
        ),
        (
            "POST",
            "/api/kits/release",
            lambda body: ks.attempt_kit_release(
                env,
                str((body or {}).get("kit_id", "")),
                str((body or {}).get("etag")) if (body or {}).get("etag") is not None else None,
            ),
        ),
        (
            "POST",
            "/api/kits/seal",
            lambda _: ks.finalize_manifest_seal(env),
        ),
    ]

    def core_app(environ: dict[str, Any], respond: Callable[..., Any]) -> Iterable[bytes]:
        verb = environ.get("REQUEST_METHOD", "GET").upper()
        route = environ.get("PATH_INFO", "/")
        matched = next((fn for m, p, fn in table if m == verb and p == route), None)
        if matched is None:
            http_code, data_out, tag = 404, {"error": "not_found"}, ""
        else:
            http_code, data_out, tag = matched(environ.get("x.req_payload"))
        environ["x.audit_tag"] = tag
        blob = json.dumps(data_out).encode("utf-8")
        respond(
            f"{http_code} {STATUS_TEXT.get(http_code, 'OK')}",
            [("Content-Type", "application/json"), ("Content-Length", str(len(blob)))],
        )
        return (blob,)

    return core_app


class _SilentKitHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class _KitWsgiServer(WSGIServer):
    allow_reuse_address = True


def serve_forever() -> None:
    cli = argparse.ArgumentParser(description="CSSD Sterile-Kit 2PC WSGI Daemon")
    for flag, kwargs in [
        ("--host", {"default": "127.0.0.1"}),
        ("--port", {"type": int, "default": 9023}),
        ("--db-path", {"type": Path, "required": True}),
        ("--log-dir", {"type": Path, "required": True}),
    ]:
        cli.add_argument(flag, **kwargs)
    opts = cli.parse_args()

    env = ks.init_kit_env(opts.db_path, opts.log_dir)
    middlewares: list[Middleware] = [
        _make_json_middleware(),
        _make_audit_middleware(env),
    ]
    app = reduce(lambda acc, layer: layer(acc), middlewares, _make_route_closures(env))
    httpd = make_server(
        opts.host,
        opts.port,
        app,
        server_class=_KitWsgiServer,
        handler_class=_SilentKitHandler,
    )
    httpd.serve_forever()


if __name__ == "__main__":
    serve_forever()
