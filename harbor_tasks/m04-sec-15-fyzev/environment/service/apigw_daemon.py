#!/usr/bin/env python3
"""WSGI middleware pipeline API-Gateway rate-anomaly service (m04-sec-15-fyzev)."""
from __future__ import annotations

import getopt
import http
import json
import sys
import threading
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

import apigw_seed
import apigw_store as store

RouteResult = tuple[int, dict[str, Any]]
WsgiApp = Callable[[dict[str, Any], Callable], list[bytes]]


def build_route_closures(db_path: Path, lock: threading.Lock) -> Callable[[dict[str, Any]], RouteResult]:
    """Assemble route-handling closures over shared functional store arguments."""

    def on_health(_body: dict[str, Any] | None) -> RouteResult:
        return 200, {"ok": True}

    def on_gateways(_body: dict[str, Any] | None) -> RouteResult:
        return 200, {"gateways": apigw_seed.GATEWAYS}

    def on_thresholds(_body: dict[str, Any] | None) -> RouteResult:
        return 200, {"bypass_penalty": apigw_seed.BYPASS_PENALTY, "quarters": list(store.QUARTER_LIST)}

    def on_reconcile(body: dict[str, Any] | None) -> RouteResult:
        doc = body or {}
        store.insert_reconciliation(
            db_path,
            lock,
            doc.get("active_gateways") or [],
            doc.get("retired_gateways") or [],
            int(doc.get("total_anomaly_score", -1)),
        )
        return 200, {"status": "RECONCILED"}

    def on_finalize(body: dict[str, Any] | None) -> RouteResult:
        doc = body or {}
        seal = store.insert_ledger_seal(db_path, lock, int(doc.get("total_anomaly_score", -1)))
        return 200, {"status": "FINALIZED", "ledger_seal": seal}

    exact_table: dict[tuple[str, str], Callable[[dict[str, Any] | None], RouteResult]] = {
        ("GET", "/health"): on_health,
        ("GET", "/api/apigw/gateways"): on_gateways,
        ("GET", "/api/apigw/thresholds"): on_thresholds,
        ("POST", "/api/apigw/reconcile"): on_reconcile,
        ("POST", "/api/apigw/finalize"): on_finalize,
    }

    def dispatch(environ: dict[str, Any]) -> RouteResult:
        method = environ["REQUEST_METHOD"].upper()
        path = environ["PATH_INFO"]
        body = environ.get("apigw.parsed_body")

        fn = exact_table.get((method, path))
        if fn is not None:
            return fn(body)

        if method == "GET" and path.startswith("/api/apigw/quarter/"):
            qid = path.rsplit("/", 1)[-1].upper()
            if qid not in store.QUARTER_LIST:
                return 404, {"error": "unknown_quarter"}
            return 200, store.generate_quarter_payload(qid)

        if method == "POST" and path.startswith("/api/apigw/checkpoint/"):
            qid = path.rsplit("/", 1)[-1].upper()
            if qid not in store.QUARTER_LIST:
                return 404, {"error": "unknown_quarter"}
            did = str((body or {}).get("directive_id", ""))
            store.upsert_checkpoint(db_path, lock, qid, did)
            return 200, {"quarter": qid, "checkpointed": True}

        return 404, {"error": "not_found"}

    return dispatch


def json_body_middleware(router_fn: Callable[[dict[str, Any]], RouteResult]) -> WsgiApp:
    """Parse incoming JSON bodies for POST requests and serialize outgoing JSON responses."""

    def wsgi_layer(environ: dict[str, Any], start_response: Callable) -> list[bytes]:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        if method == "POST":
            length_hdr = environ.get("CONTENT_LENGTH") or "0"
            nbytes = int(length_hdr) if length_hdr.isdigit() else 0
            raw = environ["wsgi.input"].read(nbytes) if nbytes > 0 else b""
            environ["apigw.parsed_body"] = json.loads(raw.decode("utf-8")) if raw else {}
        else:
            environ["apigw.parsed_body"] = None

        code, response_obj = router_fn(environ)
        wire = json.dumps(response_obj).encode("utf-8")
        status_text = f"{code} {http.HTTPStatus(code).phrase}"
        start_response(
            status_text,
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(wire))),
            ],
        )
        return [wire]

    return wsgi_layer


def audit_middleware(next_app: WsgiApp, log_file: Path, lock: threading.Lock) -> WsgiApp:
    """Outer middleware recording non-health HTTP transactions into JSONL audit log."""
    seq_box = [0]

    def audited_layer(environ: dict[str, Any], start_response: Callable) -> list[bytes]:
        captured: dict[str, int] = {}

        def intercept_start(status_line: str, headers: list[tuple[str, str]], exc_info=None):
            captured["status"] = int(status_line.split(" ", 1)[0])
            return start_response(status_line, headers, exc_info)

        chunks = next_app(environ, intercept_start)
        path = environ.get("PATH_INFO", "/")
        if path != "/health":
            store.append_audit_line(
                log_file,
                lock,
                seq_box,
                environ.get("REQUEST_METHOD", "GET").upper(),
                path,
                captured.get("status", 500),
                environ.get("apigw.parsed_body"),
            )
        return chunks

    return audited_layer


def _parse_cli(argv: list[str]) -> tuple[str, int, Path, Path]:
    opts, _ = getopt.getopt(argv, "", ["host=", "port=", "state-dir=", "log-dir="])
    mapping = dict(opts)
    if "--state-dir" not in mapping or "--log-dir" not in mapping:
        raise SystemExit("Usage: apigw_daemon.py --state-dir DIR --log-dir DIR [--host H] [--port P]")
    return (
        mapping.get("--host", "127.0.0.1"),
        int(mapping.get("--port", "9055")),
        Path(mapping["--state-dir"]),
        Path(mapping["--log-dir"]),
    )


def _create_server(host: str, port: int, app: WsgiApp) -> WSGIServer:
    class _QuietHandler(WSGIRequestHandler):
        def log_message(self, fmt: str, *args: object) -> None:
            return

    class _ThreadedServer(ThreadingMixIn, WSGIServer):
        daemon_threads = True
        allow_reuse_address = True

    srv = _ThreadedServer((host, port), _QuietHandler)
    srv.set_app(app)
    return srv


def main() -> None:
    host, port, state_dir, log_dir = _parse_cli(sys.argv[1:])
    db_path, log_file = store.init_apigw_db(state_dir, log_dir)
    shared_lock = threading.Lock()
    pipeline = audit_middleware(
        json_body_middleware(build_route_closures(db_path, shared_lock)),
        log_file,
        shared_lock,
    )
    server = _create_server(host, port, pipeline)
    server.serve_forever()


if __name__ == "__main__":
    main()
